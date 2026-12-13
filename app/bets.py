"""Transactional bet markets. Call mutation functions after locking the match row."""
from asyncio import to_thread
from collections import defaultdict
from datetime import UTC, timedelta
from secrets import token_hex

from sqlalchemy import func, select

from app import betting_engine as engine
from app.presses import APPROVED, PressBook, pressed_pvp, pressed_team, pvp_rules, team_rules
from app.matches import course_holes, fail, finish_round, get_flights, ratings
from app.models import (
    Flight, FlightPlayer, FlightProgress, HoleScore, MatchNotification, Player, PropAmendment, PropBet,
    PropEntry, PropShare, PvPBet, Settlement, TeamBet, utcnow,
)

LIVE_WINDOW = timedelta(minutes=2)
ACCEPTED = "ACCEPTED"
RECEIPT_EVENTS = ("scorecard", "settlement")


def timestamp(value):
    return value.replace(tzinfo=UTC).isoformat()


def prop_rules(prop):
    return engine.Prop(prop.seller_player_id, prop.start_hole, prop.end_hole, prop.tier,
                       prop.target_count, prop.birdie_counts_as_two)


def entry_rules(entry, amendment=None):
    revised = None
    if amendment and entry.accepted_amendment_id == amendment.id:
        revised = engine.Amendment(amendment.effective_from_hole, amendment.birdie_counts_as_two,
                                   amendment.adjusted_odds_multiplier)
    return engine.PropEntry(entry.buyer_player_id, entry.stake_amount, entry.agreed_comparison,
                            entry.agreed_odds_multiplier, revised)


def liability(entry, amendment=None):
    rule = entry_rules(entry, amendment)
    return engine.payout(rule.stake, rule.amendment.odds if rule.amendment else rule.odds)


class RoundBets:
    @classmethod
    async def load(cls, db, match):
        state = cls()
        state.db, state.match = db, match
        state.flights = {flight.id: flight for flight in await get_flights(db, match)}
        flight_ids = list(state.flights)
        state.members = defaultdict(dict)
        state.flight_of = {}
        state.captains = defaultdict(dict)
        state.team_codes = {}
        for row in await db.scalars(select(FlightPlayer).where(FlightPlayer.flight_id.in_(flight_ids))
                                    .order_by(FlightPlayer.slot_order)):
            state.members[row.flight_id][row.player_id] = row.slot_order
            state.flight_of[row.player_id] = row.flight_id
            state.team_codes[row.player_id] = row.team_code
            if row.is_captain:
                state.captains[row.flight_id][row.team_code] = row.player_id
        state.scores = {(row.player_id, row.hole_number): row.strokes for row in await db.scalars(
            select(HoleScore).where(HoleScore.flight_id.in_(flight_ids)))}
        state.manual_progress = {row.flight_id: row for row in await db.scalars(
            select(FlightProgress).where(FlightProgress.flight_id.in_(flight_ids)))}
        state.highest_score = defaultdict(int)
        state.player_highest = defaultdict(int)
        for player, hole in state.scores:
            flight_id = state.flight_of[player]
            state.highest_score[flight_id] = max(hole, state.highest_score[flight_id])
            state.player_highest[player] = max(hole, state.player_highest[player])
        state.props = {row.id: row for row in await db.scalars(
            select(PropBet).where(PropBet.match_day_id == match.id).order_by(PropBet.id))}
        state.shares = {row.prop_bet_id: row.token for row in await db.scalars(
            select(PropShare).where(PropShare.prop_bet_id.in_(state.props)))}
        state.amendments = {row.prop_bet_id: row for row in await db.scalars(
            select(PropAmendment).where(PropAmendment.prop_bet_id.in_(state.props)))}
        state.entries = defaultdict(list)
        for row in await db.scalars(select(PropEntry).where(PropEntry.prop_bet_id.in_(state.props)).order_by(PropEntry.id)):
            state.entries[row.prop_bet_id].append(row)
        state.teams = (await db.scalars(select(TeamBet).where(TeamBet.flight_id.in_(flight_ids))
                                        .order_by(TeamBet.flight_id, TeamBet.start_hole))).all()
        state.pvps = (await db.scalars(select(PvPBet).where(PvPBet.flight_id.in_(flight_ids)).order_by(PvPBet.id))).all()
        hole_rows = match.course_snapshot or await course_holes(db, match.course_id)
        state.holes = {row["hole_number"]: engine.Hole(row["par"], row["is_give_2"], row["is_give_4"])
                       for row in hole_rows}
        state.press_book = await PressBook.load(state)
        return state

    def check_active(self):
        if self.match.status not in {"SETUP", "LIVE"}:
            fail(409, "Bet terms can change during flight setup or a live round")

    def flight(self, flight_id):
        flight = self.flights.get(flight_id)
        if not flight:
            fail(404, "Flight not found")
        return flight

    def flight_manager(self, flight_id, actor):
        flight = self.flight(flight_id)
        if not (actor.can_organize or flight.scorekeeper_id == actor.id):
            fail(403, "Only the organizer or flight scorekeeper can do this")
        return flight

    def started(self, flight_id):
        progress = self.manual_progress.get(flight_id)
        return max(progress.last_started_hole if progress else 0, self.highest_score[flight_id])

    def closed(self, flight_id, start, cutoff=None, *, score_player=None):
        high = self.started(flight_id)
        if score_player is not None:
            progress = self.manual_progress.get(flight_id)
            high = max(progress.last_started_hole if progress else 0, self.player_highest[score_player])
        return (self.match.status not in {"SETUP", "LIVE"} or high >= start
                or (cutoff is not None and utcnow() >= cutoff))

    def check_window(self, flight_id, start, cutoff=None, *, score_player=None):
        if self.closed(flight_id, start, cutoff, score_player=score_player):
            fail(409, "This market window has closed")

    def prop_closed(self, prop):
        seller = prop.seller_player_id if self.match.organizer_user_id is not None and not prop.parent_prop_bet_id else None
        return self.closed(prop.flight_id, prop.start_hole, prop.closes_at, score_player=seller)

    def check_prop_window(self, prop):
        if self.prop_closed(prop):
            fail(409, "This market window has closed")

    def prop(self, prop_id):
        prop = self.props.get(prop_id)
        if prop is None:
            fail(404, "Prop not found")
        return prop

    def entry(self, prop_id, entry_id):
        for entry in self.entries[prop_id]:
            if entry.id == entry_id:
                return entry
        fail(404, "Entry not found")

    def accepted(self, prop):
        return [entry for entry in self.entries[prop.id] if entry.status == ACCEPTED]

    def exposure(self, prop, *, exclude=None):
        amendment = self.amendments.get(prop.id)
        return sum(liability(entry, amendment) for entry in self.accepted(prop) if entry.id != exclude)

    def check_capacity(self, prop, amount, *, exclude=None):
        if amount < 1:
            fail(422, "The rounded payout must be at least 1 MMK")
        if prop.max_total_stake is not None and self.exposure(prop, exclude=exclude) + amount > prop.max_total_stake:
            fail(409, "This payout exceeds the prop’s remaining exposure cap")

    def dead(self, prop):
        accepted = self.accepted(prop)
        amendment = self.amendments.get(prop.id)
        rule = prop_rules(prop)
        return bool(accepted) and all(
            not engine.beats_target(engine.prop_progress(rule, entry_rules(entry, amendment), self.holes, self.scores)[1],
                                    prop.target_count, entry.agreed_comparison)
            for entry in accepted
        )

    def check_live_boundary(self, prop, start):
        if self.match.status != "LIVE" or start < 2:
            fail(409, "Live offers start at a future hole after hole 1")
        self.check_window(prop.flight_id, start)
        if any((prop.seller_player_id, hole) not in self.scores for hole in range(1, start)):
            fail(409, "Sync the seller’s scores through the previous hole before opening this offer")

    async def start_hole(self, flight_id, hole, actor):
        self.flight_manager(flight_id, actor)
        if self.match.status != "LIVE":
            fail(409, "Start the round before starting a hole")
        progress = self.manual_progress.get(flight_id)
        if progress is None:
            progress = FlightProgress(flight_id=flight_id, last_started_hole=hole)
            self.db.add(progress)
        else:
            progress.last_started_hole = max(progress.last_started_hole, hole)
        return max(self.started(flight_id), hole)

    async def create_prop(self, actor, data):
        self.check_active()
        await self.validate_personal_setup()
        flight_id = self.flight_of.get(actor.id)
        if flight_id is None:
            fail(403, "Only a player assigned to a flight can sell a prop")
        if data.parent_prop_bet_id is None:
            seller = actor.id if self.match.organizer_user_id is not None else None
            self.check_window(flight_id, 1, score_player=seller)
            duration = timedelta(minutes=data.window_minutes)
        else:
            parent = self.prop(data.parent_prop_bet_id)
            if parent.seller_player_id != actor.id:
                fail(403, "Only the seller can open a rescue for their prop")
            if parent.parent_prop_bet_id or any(row.parent_prop_bet_id == parent.id for row in self.props.values()):
                fail(409, "An original prop can have one rescue")
            if data.end_hole > parent.end_hole:
                fail(422, "The rescue must fit within the original prop’s hole range")
            self.check_live_boundary(parent, data.start_hole)
            amendment = self.amendments.get(parent.id)
            if amendment and not self.closed(flight_id, amendment.effective_from_hole, amendment.closes_at):
                fail(409, "Close the original prop’s amendment window before opening a rescue")
            if not self.dead(parent):
                fail(409, "At least one accepted entry can still reach its target, or the original has no buyers")
            duration = LIVE_WINDOW
        row = PropBet(match_day_id=self.match.id, flight_id=flight_id, seller_player_id=actor.id,
                      closes_at=utcnow() + duration, **data.model_dump(exclude={"window_minutes"}))
        self.db.add(row)
        await self.db.flush()
        if self.match.organizer_user_id is not None:
            self.db.add(PropShare(prop_bet_id=row.id, token=token_hex(24)))
        else:
            await enqueue(self.db, self.match.id, f"prop:{row.id}", {
                "prop_id": row.id, "seller": actor.display_name, "tier": row.tier,
                "comparison": row.default_comparison, "target": row.target_count,
                "start": row.start_hole, "end": row.end_hole, "odds": str(row.default_odds_multiplier),
                "closes_at": timestamp(row.closes_at),
            })
        return row.id

    def close_prop(self, prop_id, actor):
        prop = self.prop(prop_id)
        flight = self.flight(prop.flight_id)
        if actor.id not in {prop.seller_player_id, flight.scorekeeper_id} and not actor.can_organize:
            fail(403, "Only the seller, organizer, or scorekeeper can close this window")
        prop.closes_at = min(prop.closes_at, utcnow())

    async def player_aliases(self, actor):
        identities = {actor.id}
        if self.match.organizer_user_id is not None and actor.user_id is not None:
            identities.update(await self.db.scalars(select(Player.id).where(
                Player.group_id == self.match.group_id, Player.user_id == actor.user_id)))
        return identities

    async def buy(self, prop_id, actor, data):
        prop = self.prop(prop_id)
        self.check_prop_window(prop)
        identities = await self.player_aliases(actor)
        if prop.seller_player_id in identities:
            fail(422, "A seller cannot buy their own prop")
        if any(entry.buyer_player_id in identities for entry in self.entries[prop.id]):
            fail(409, "You already submitted an entry for this prop")
        if data.counter and prop.parent_prop_bet_id is not None:
            fail(409, "A rescue accepts purchases on its posted terms")
        if not data.counter and (data.odds is not None or data.comparison is not None):
            fail(422, "Use a counter-offer to propose different terms")
        comparison = data.comparison or prop.default_comparison
        odds = data.odds if data.odds is not None else prop.default_odds_multiplier
        amount = engine.payout(data.stake_amount, odds)
        self.check_capacity(prop, amount)
        self.check_prop_window(prop)
        row = PropEntry(prop_bet_id=prop.id, buyer_player_id=actor.id, stake_amount=data.stake_amount,
                        agreed_comparison=comparison, agreed_odds_multiplier=odds,
                        status="PENDING" if data.counter else ACCEPTED)
        self.db.add(row)
        await self.db.flush()
        return row.id

    async def decide_counter(self, prop_id, entry_id, actor, accept):
        prop = self.prop(prop_id)
        if prop.seller_player_id != actor.id:
            fail(403, "Only the seller can decide this counter-offer")
        self.check_prop_window(prop)
        entry = self.entry(prop.id, entry_id)
        if entry.status != "PENDING":
            fail(409, "This counter-offer already has a decision")
        if accept:
            self.check_capacity(prop, liability(entry))
        entry.status = ACCEPTED if accept else "DECLINED"

    async def amend(self, prop_id, actor, data):
        prop = self.prop(prop_id)
        if prop.seller_player_id != actor.id:
            fail(403, "Only the seller can amend this prop")
        if prop.parent_prop_bet_id is not None or prop.id in self.amendments:
            fail(409, "The pilot allows one amendment per original prop")
        if not self.accepted(prop):
            fail(409, "The original needs an accepted buyer before it can be amended")
        if not self.prop_closed(prop):
            fail(409, "Close the original buy window before amending terms")
        if data.effective_from_hole > prop.end_hole:
            fail(422, "Select a hole inside the original prop")
        if data.birdie_counts_as_two and prop.tier != "PAR":
            fail(422, "Birdie = 2 is only available for Par props")
        self.check_live_boundary(prop, data.effective_from_hole)
        self.db.add(PropAmendment(prop_bet_id=prop.id, proposed_by_player_id=actor.id,
                                  closes_at=utcnow() + LIVE_WINDOW, **data.model_dump()))

    async def decide_amendment(self, prop_id, actor, accept):
        prop = self.prop(prop_id)
        amendment = self.amendments.get(prop.id)
        if amendment is None:
            fail(404, "Amendment not found")
        identities = await self.player_aliases(actor)
        entry = next((row for row in self.accepted(prop) if row.buyer_player_id in identities), None)
        if entry is None:
            fail(403, "Only an accepted buyer can decide their amendment")
        self.check_window(prop.flight_id, amendment.effective_from_hole, amendment.closes_at)
        if entry.accepted_amendment_id or entry.declined_amendment:
            fail(409, "You already decided this amendment")
        if accept:
            self.check_capacity(prop, engine.payout(entry.stake_amount, amendment.adjusted_odds_multiplier), exclude=entry.id)
            entry.accepted_amendment_id = amendment.id
        else:
            entry.declined_amendment = True

    async def validate_personal_setup(self):
        if self.match.organizer_user_id is not None and self.match.status == "SETUP":
            from app.flight_setup import validate_start
            await validate_start(self.db, self.match)

    async def save_team(self, flight_id, actor, data):
        self.flight_manager(flight_id, actor)
        self.check_window(flight_id, data.start_hole)
        await self.validate_personal_setup()
        if self.match.organizer_user_id is not None:
            rows = await self.db.scalars(select(FlightPlayer).where(FlightPlayer.flight_id == flight_id))
            assigned = {"A": set(), "B": set(), "NONE": set()}
            for member in rows:
                assigned[member.team_code].add(member.player_id)
            if assigned["A"] != set(data.team_a_player_ids) or assigned["B"] != set(data.team_b_player_ids):
                fail(422, "Use the teams assigned in Flight & Friends")
        members = self.members[flight_id]
        if not set(data.team_a_player_ids + data.team_b_player_ids).issubset(members):
            fail(422, "Select players assigned to this flight")
        existing = None
        for bet in self.teams:
            if bet.flight_id != flight_id:
                continue
            if bet.start_hole == data.start_hole:
                existing = bet
            elif max(bet.start_hole, data.start_hole) <= min(bet.end_hole, data.end_hole):
                fail(409, "Team segments within a flight must not overlap")
        values = data.model_dump()
        for field in ("team_a_player_ids", "team_b_player_ids"):
            values[field] = sorted(values[field], key=members.get)
        if existing:
            for key, value in values.items():
                setattr(existing, key, value)
        else:
            self.db.add(TeamBet(flight_id=flight_id, **values))

    def pvp_locked(self, flight_id, a, b):
        progress = self.manual_progress.get(flight_id)
        return (self.match.status not in {"SETUP", "LIVE"} or bool(progress and progress.last_started_hole)
                or bool(self.player_highest[a] or self.player_highest[b]))

    async def propose_pvp(self, actor, data):
        await self.validate_personal_setup()
        flight_id = self.flight_of.get(actor.id)
        b = data.opponent_id
        if not flight_id or self.flight_of.get(b) != flight_id or b == actor.id:
            fail(422, "Choose a different player in your flight")
        opponent = await self.db.get(Player, b)
        if opponent.is_guest:
            fail(422, "PvP requires an opponent who can sign in and accept")
        if self.pvp_locked(flight_id, actor.id, b):
            fail(409, "PvP locks when either player has started scoring or the scorekeeper starts hole 1")
        if (data.give_mode == "NONE" and data.give_receiver_id is not None) or (
            data.give_mode != "NONE" and data.give_receiver_id not in {actor.id, b}
        ):
            fail(422, "Choose which player receives the strokes")
        low, high = sorted([actor.id, b])
        if any((row.pair_low_id, row.pair_high_id) == (low, high) for row in self.pvps):
            fail(409, "This pair already has an offer")
        self.db.add(PvPBet(flight_id=flight_id, player_a_id=actor.id, player_b_id=b, pair_low_id=low,
                           pair_high_id=high, stake_per_hole=data.stake_per_hole, give_mode=data.give_mode,
                           give_receiver_id=data.give_receiver_id, status="PENDING"))

    async def decide_pvp(self, bet_id, actor, accept):
        row = next((bet for bet in self.pvps if bet.id == bet_id and bet.player_b_id == actor.id), None)
        if row is None:
            fail(404, "PvP offer not found")
        if row.status != "PENDING" or self.pvp_locked(row.flight_id, row.player_a_id, row.player_b_id):
            fail(409, "This PvP offer can no longer be accepted or declined")
        row.status = ACCEPTED if accept else "DECLINED"

    async def people(self):
        ids = set(self.flight_of)
        ids.update(row.seller_player_id for row in self.props.values())
        ids.update(entry.buyer_player_id for entries in self.entries.values() for entry in entries)
        return {row.id: row for row in await self.db.scalars(select(Player).where(Player.id.in_(ids)))}

    def ledgers(self):
        totals = defaultdict(lambda: {"prop_net": 0, "team_net": 0, "pvp_net": 0})
        detailed = defaultdict(list)
        for player in self.flight_of:
            totals[player]
        for prop in self.props.values():
            for entry in self.accepted(prop):
                net = engine.prop_net(prop_rules(prop), entry_rules(entry, self.amendments.get(prop.id)),
                                      self.holes, self.scores)
                totals[prop.seller_player_id]["prop_net"] += net
                totals[entry.buyer_player_id]["prop_net"] -= net
        for row in self.teams:
            bet = team_rules(row)
            wagers = [bet, *(pressed_team(bet, press) for press in self.press_book.team[row.id]
                             if press.status == APPROVED)]
            for wager in wagers:
                for player, net in engine.team_net(wager, self.scores).items():
                    totals[player]["team_net"] += net
        for row in self.pvps:
            if row.status != ACCEPTED:
                continue
            a, b = row.player_a_id, row.player_b_id
            bet = pvp_rules(row)
            base_net = engine.pvp_net(bet, self.holes, self.scores)
            presses = [(press, engine.pvp_net(pressed_pvp(bet, press), self.holes, self.scores))
                       for press in self.press_book.pvp[row.id] if press.status == APPROVED]
            net = base_net + sum(amount for _, amount in presses)
            totals[a]["pvp_net"] += net
            totals[b]["pvp_net"] -= net
            for player, other, balance in [(a, b, net), (b, a, -net)]:
                detailed[str(player)].append({"bet_id": row.id, "opponent_id": other, "net": str(balance),
                                              "stake_per_hole": str(row.stake_per_hole), "give_mode": row.give_mode,
                                              "give_receiver_id": row.give_receiver_id,
                                              "base_net": str(base_net if player == a else -base_net),
                                              "presses": [{"id": press.id, "start": press.start_hole, "end": press.end_hole,
                                                           "stake": str(press.stake_per_hole),
                                                           "net": str(value if player == a else -value)}
                                                          for press, value in presses]})
        return totals, detailed

    def consolidate_payout_aliases(self, totals, people):
        # An outside buyer can later claim a guest slot. Prefer their roster
        # record so a single person appears once in the final payment ledger.
        primary = {}
        for player in sorted(totals, key=lambda id_: (id_ not in self.flight_of, id_)):
            user_id = people[player].user_id
            if user_id is None:
                continue
            recipient = primary.setdefault(user_id, player)
            if recipient != player:
                for category, value in totals.pop(player).items():
                    totals[recipient][category] += value

    async def result(self, final):
        people = await self.people()
        totals, detailed = self.ledgers()
        if self.match.organizer_user_id is not None:
            self.consolidate_payout_aliases(totals, people)
        balances = {player: sum(parts.values()) for player, parts in totals.items()}
        if sum(balances.values()):
            raise AssertionError("Settlement totals must balance to zero")
        rows = [{"player_id": player, "name": people[player].display_name,
                 **{key: str(amount) for key, amount in totals[player].items()}, "total_net": str(balances[player])}
                for player in sorted(totals, key=lambda player: (people[player].display_name.casefold(), player))]
        transfers = await to_thread(engine.minimum_transfers, balances) if final else []
        for transfer in transfers:
            transfer["amount_mmk"] = str(transfer["amount_mmk"])
        scorecard = self.official_card({id_: person.display_name for id_, person in people.items()}) if final else []
        return {"players": rows, "transfers": transfers, "scorecard": scorecard,
                "pars": [hole.par for hole in self.holes.values()], "title": self.match.title,
                "date": str(self.match.scheduled_date), "course": self.match.course_name_snapshot}, dict(detailed)

    def official_card(self, names):
        course_par = sum(hole.par for hole in self.holes.values())
        rows = []
        for player, flight_id in self.flight_of.items():
            strokes = [self.scores[player, hole] for hole in sorted(self.holes)]
            gross = sum(strokes)
            rows.append({"player_id": player, "name": names[player], "flight": self.flights[flight_id].flight_number,
                         "team": self.team_codes[player] if self.match.organizer_user_id is not None else "NONE",
                         "strokes": strokes, "gross": gross, "relative": gross - course_par})
        return sorted(rows, key=lambda row: (row["gross"], row["name"].casefold()))

    def prop_view(self, prop, actor_id, people, *, seller_access=True, actor_ids=None):
        amendment = self.amendments.get(prop.id)
        base = prop_rules(prop)
        progress = engine.prop_progress(base, engine.PropEntry(actor_id, 1, prop.default_comparison,
                                                               prop.default_odds_multiplier), self.holes, self.scores)
        actor_ids = actor_ids or {actor_id}
        can_manage = seller_access and prop.seller_player_id in actor_ids
        own_entries = self.entries[prop.id] if can_manage else (
            row for row in self.entries[prop.id] if row.buyer_player_id in actor_ids)
        entries = []
        for row in own_entries:
            rule = entry_rules(row, amendment)
            earned, ceiling, _ = engine.prop_progress(base, rule, self.holes, self.scores)
            entries.append({"id": row.id, "buyer_id": row.buyer_player_id,
                            "buyer": people[row.buyer_player_id].display_name, "status": row.status,
                            "stake": str(row.stake_amount), "payout": str(liability(row, amendment)),
                            "comparison": row.agreed_comparison, "odds": str(row.agreed_odds_multiplier),
                            "earned": earned, "ceiling": ceiling,
                            "amendment_decision": "ACCEPTED" if row.accepted_amendment_id else
                            "DECLINED" if row.declined_amendment else None,
                            "amendment_payout": str(engine.payout(row.stake_amount, amendment.adjusted_odds_multiplier))
                            if amendment else None})
        cap = prop.max_total_stake
        is_open = not self.prop_closed(prop)
        return {"share_token": self.shares.get(prop.id) if can_manage else None,
                      "id": prop.id, "flight_id": prop.flight_id, "seller_id": prop.seller_player_id,
                      "seller": people[prop.seller_player_id].display_name, "tier": prop.tier,
                      "target": prop.target_count, "comparison": prop.default_comparison,
                      "start": prop.start_hole, "end": prop.end_hole, "parent": prop.parent_prop_bet_id,
                      "birdie_twice": prop.birdie_counts_as_two, "odds": str(prop.default_odds_multiplier),
                      "closes_at": timestamp(prop.closes_at), "open": is_open, "dead": not is_open and self.dead(prop),
                      "has_rescue": any(row.parent_prop_bet_id == prop.id for row in self.props.values()),
                      "earned": progress[0], "ceiling": progress[1], "entries": entries,
                      "remaining_cap": str(cap - self.exposure(prop)) if cap is not None else None,
                      "amendment": {"hole": amendment.effective_from_hole, "birdie_twice": amendment.birdie_counts_as_two,
                                    "odds": str(amendment.adjusted_odds_multiplier),
                                    "closes_at": timestamp(amendment.closes_at),
                                    "open": not self.closed(prop.flight_id, amendment.effective_from_hole, amendment.closes_at)}
                      if amendment else None}

    async def view(self, group, actor):
        people = await self.people()
        actor_ids = await self.player_aliases(actor) if self.props else None
        props = [self.prop_view(prop, actor.id, people, actor_ids=actor_ids) for prop in self.props.values()]
        record = await self.db.get(Settlement, self.match.id)
        result, private = (record.group_result, record.private_pvp) if record else await self.result(False)
        by_id = {row["player_id"]: row for row in result["players"]}
        pvp = [{"id": row.id, "player_a_id": row.player_a_id, "player_b_id": row.player_b_id,
                "opponent": people[row.player_b_id if actor.id == row.player_a_id else row.player_a_id].display_name,
                "stake_per_hole": str(row.stake_per_hole), "give_mode": row.give_mode, "give_receiver_id": row.give_receiver_id,
                "status": row.status, "locked": self.pvp_locked(row.flight_id, row.player_a_id, row.player_b_id),
                **self.press_book.view("pvp", row, actor.id)}
               for row in self.pvps if actor.id in {row.player_a_id, row.player_b_id}]
        peers = [p for id_, p in people.items() if id_ != actor.id and not p.is_guest
                 and self.flight_of.get(id_) is not None and self.flight_of.get(id_) == self.flight_of.get(actor.id)]
        ranked = await ratings(self.db, group, [actor.id, *(p.id for p in peers)])
        seller_flight = self.flight_of.get(actor.id)
        seller_score = actor.id if self.match.organizer_user_id is not None else None
        return {"server_time": timestamp(utcnow()), "props": props, "pvp": pvp,
                "can_post_initial_prop": seller_flight is not None and not self.closed(
                    seller_flight, 1, score_player=seller_score),
                "team": [{"id": row.id, "flight_id": row.flight_id, "start": row.start_hole, "end": row.end_hole,
                          "a": row.team_a_player_ids, "b": row.team_b_player_ids, "stake": str(row.base_stake_per_player),
                          "locked": self.closed(row.flight_id, row.start_hole),
                          **self.press_book.view("team", row, actor.id)} for row in self.teams],
                "pvp_peers": [{"id": p.id, "name": p.display_name, "tier": ranked[p.id]["tier"]} for p in peers],
                "wallet": by_id.get(actor.id, {key: "0" for key in ("prop_net", "team_net", "pvp_net", "total_net")}),
                "started_holes": {id_: self.started(id_) for id_ in self.flights},
                "private_pvp": private.get(str(actor.id), []),
                "settlement": {"players": result["players"], "transfers": result["transfers"]} if record else None}


async def enqueue(db, match_id, event, payload=None):
    db.add(MatchNotification(match_day_id=match_id, event=event, payload=payload or {},
                             next_attempt_at=utcnow().replace(microsecond=0)))


async def queue_flight_receipts(db, match, chat_id):
    # The caller holds the match lock through settlement and both outbox inserts.
    target = str(chat_id)
    previous = {row.event: row for row in await db.scalars(select(MatchNotification).where(
        MatchNotification.match_day_id == match.id, MatchNotification.event.in_(RECEIPT_EVENTS)))}
    if any(row.payload.get("telegram_chat_id") != target for row in previous.values()):
        fail(409, "These receipts are already assigned to another group")
    for event in RECEIPT_EVENTS:
        if event not in previous:
            await enqueue(db, match.id, event, {"telegram_chat_id": target})
    return sum(row.delivered_at is not None for row in previous.values())


async def public_receipt_result(db, match, record, kind, *, state=None):
    result = record.group_result
    if (kind == "scorecard" and match.organizer_user_id is not None
            and any("team" not in row for row in result["scorecard"])):
        state = state or await RoundBets.load(db, match)
        names = {row["player_id"]: row["name"] for row in result["players"]}
        return {**result, "scorecard": state.official_card(names)}
    return result


async def settle(db, match):
    existing = await db.get(Settlement, match.id)
    if existing:
        return existing
    await finish_round(db, match)
    state = await RoundBets.load(db, match)
    result, private = await state.result(True)
    record = Settlement(match_day_id=match.id, group_result=result, private_pvp=private)
    db.add(record)
    if match.organizer_user_id is None:
        for event in RECEIPT_EVENTS:
            await enqueue(db, match.id, event)
    await db.flush()
    return record


async def queue_turn_pulse(db, match, hole_number):
    if match.organizer_user_id is not None or hole_number > 9 or match.status != "LIVE":
        return
    present = await db.scalar(select(MatchNotification.id).where(MatchNotification.match_day_id == match.id,
                                                                MatchNotification.event == "turn"))
    if present:
        return
    flight_ids = select(Flight.id).where(Flight.match_day_id == match.id)
    player_count = await db.scalar(select(func.count()).select_from(FlightPlayer)
                                   .where(FlightPlayer.flight_id.in_(flight_ids)))
    scored = await db.scalar(select(func.count()).select_from(HoleScore)
                             .where(HoleScore.flight_id.in_(flight_ids), HoleScore.hole_number <= 9))
    if not player_count or scored != player_count * 9:
        return
    state = await RoundBets.load(db, match)
    people = await state.people()
    scores = [[people[player].display_name, sum(state.scores[player, hole] for hole in range(1, 10))]
              for player in state.flight_of]
    prop_progress = []
    for prop in state.props.values():
        if prop.start_hole > 9:
            continue
        entry = engine.PropEntry(0, 1, prop.default_comparison, prop.default_odds_multiplier)
        earned, _, _ = engine.prop_progress(prop_rules(prop), entry, state.holes,
                                             {key: value for key, value in state.scores.items() if key[1] <= 9})
        prop_progress.append([people[prop.seller_player_id].display_name, prop.tier, earned, prop.target_count,
                              prop.default_comparison])
    await enqueue(db, match.id, "turn", {"scores": sorted(scores, key=lambda row: (row[1], row[0])),
                                        "props": prop_progress})
