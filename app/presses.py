"""Approval and eligibility for presses on a single-flight base wager."""
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, timedelta

from sqlalchemy import select

from app import betting_engine as engine
from app.matches import fail
from app.models import PvPPress, TeamPress, utcnow

PRESS_WINDOW = timedelta(minutes=2)
APPROVED = "APPROVED"


def team_rules(row):
    return engine.TeamBet(row.start_hole, row.end_hole, tuple(row.team_a_player_ids),
                          tuple(row.team_b_player_ids), row.base_stake_per_player)


def pvp_rules(row):
    return engine.PvPBet(row.player_a_id, row.player_b_id, row.stake_per_hole, row.give_mode, row.give_receiver_id)


def pressed_team(rule, press):
    return replace(rule, start=press.start_hole, end=press.end_hole, stake=press.stake_per_player)


def pressed_pvp(rule, press):
    return replace(rule, start=press.start_hole, end=press.end_hole, stake=press.stake_per_hole)


class PressBook:
    def __init__(self, state):
        self.state = state
        self.team = defaultdict(list)
        self.pvp = defaultdict(list)
        self.teams = {row.id: row for row in state.teams}
        self.pairs = {row.id: row for row in state.pvps}

    @classmethod
    async def load(cls, state):
        book = cls(state)
        if state.match.organizer_user_id is not None:
            for row in await state.db.scalars(select(TeamPress).where(TeamPress.team_bet_id.in_(book.teams))
                                              .order_by(TeamPress.id)):
                book.team[row.team_bet_id].append(row)
            for row in await state.db.scalars(select(PvPPress).where(PvPPress.pvp_bet_id.in_(book.pairs))
                                              .order_by(PvPPress.id)):
                book.pvp[row.pvp_bet_id].append(row)
        return book

    def base(self, kind, bet_id, actor_id):
        if self.state.match.organizer_user_id is None:
            fail(404, "Presses are available on single-flight bets")
        if kind == "team":
            base = self.teams.get(bet_id)
        else:
            base = self.pairs.get(bet_id)
            if base and actor_id not in {base.player_a_id, base.player_b_id}:
                base = None
        if not base:
            fail(404, "Bet not found")
        return base

    def terms(self, kind, base):
        if kind == "team":
            return team_rules(base), self.team[base.id]
        return pvp_rules(base), self.pvp[base.id]

    def opponents(self, kind, base):
        if kind == "pvp":
            return base.player_a_id, base.player_b_id
        captains = self.state.captains[base.flight_id]
        return captains.get("A"), captains.get("B")

    def margin(self, kind, rule, boundary):
        """Count only a complete sequence before the prospective start hole."""
        margin = 0
        for hole in range(rule.start, boundary):
            outcome = (engine.team_outcome(rule, self.state.scores, hole) if kind == "team"
                       else engine.pvp_outcome(rule, self.state.holes[hole], self.state.scores, hole))
            if outcome is None:
                return None
            margin += outcome
        return margin

    def active(self, base, row):
        return row.status == APPROVED or (
            row.status == "PENDING" and not self.state.closed(base.flight_id, row.start_hole, row.closes_at))

    def available(self, base, records, start, end):
        return all(not self.active(base, row) or end < row.start_hole or start > row.end_hole for row in records)

    def offer(self, kind, base, actor_id):
        if (self.state.match.organizer_user_id is None or self.state.match.status != "LIVE"
                or (kind == "pvp" and base.status != "ACCEPTED")):
            return None
        a, b = self.opponents(kind, base)
        if a is None or b is None or actor_id not in (a, b):
            return None
        rule, records = self.terms(kind, base)
        start = max(rule.start, self.state.started(base.flight_id) + 1)
        margin = self.margin(kind, rule, start) if start <= rule.end else None
        down = (margin if actor_id == b else -margin) if margin is not None else 0
        if down < 2 or not self.available(base, records, start, start):
            return None
        return {"start": start, "end": rule.end, "holes_down": down, "stake": str(rule.stake),
                "remaining_available": self.available(base, records, start, rule.end)}

    async def request(self, kind, bet_id, actor, data):
        base = self.base(kind, bet_id, actor.id)
        a, b = self.opponents(kind, base)
        if actor.id not in (a, b):
            fail(403, "Only a team captain can request a team press")
        offer = self.offer(kind, base, actor.id)
        if not offer:
            fail(409, "A press requires synced scores, at least two holes down, and an open future hole")
        if data.start_hole != offer["start"]:
            fail(409, "The next available hole changed. Refresh the press terms.")
        if data.scope == "REMAINING_HOLES" and not offer["remaining_available"]:
            fail(409, "Another press overlaps these holes")
        rule, _ = self.terms(kind, base)
        end = offer["end"] if data.scope == "REMAINING_HOLES" else offer["start"]
        other = b if actor.id == a else a
        values = {"requesting_player_id": actor.id, "approving_player_id": other,
                  "scope": data.scope, "start_hole": offer["start"], "end_hole": end,
                  "closes_at": (utcnow() + PRESS_WINDOW).replace(microsecond=0)}
        stake = data.stake if data.stake is not None else rule.stake
        if kind == "team":
            row = TeamPress(team_bet_id=base.id, stake_per_player=stake, requesting_side="A" if actor.id == a else "B",
                            approving_side="B" if actor.id == a else "A", **values)
        else:
            row = PvPPress(pvp_bet_id=base.id, stake_per_hole=stake, **values)
        self.state.db.add(row)
        await self.state.db.flush()
        return row.id

    async def decide(self, kind, bet_id, press_id, actor, accept):
        base = self.base(kind, bet_id, actor.id)
        rule, records = self.terms(kind, base)
        row = next((press for press in records if press.id == press_id), None)
        if row is None:
            fail(404, "Press not found")
        if row.approving_player_id != actor.id:
            fail(403, "Only the leading side’s designated approver can decide this press")
        if row.status != "PENDING" or self.state.closed(base.flight_id, row.start_hole, row.closes_at):
            fail(409, "This press approval window has closed")
        if accept:
            a, _ = self.opponents(kind, base)
            margin = self.margin(kind, rule, row.start_hole)
            if margin is None or (margin if actor.id == a else -margin) < 2:
                fail(409, "Current scores no longer show a two-hole lead")
        row.status = APPROVED if accept else "DECLINED"
        row.decided_at = utcnow()

    def view(self, kind, base, actor_id):
        _, records = self.terms(kind, base)
        rows = []
        for row in records:
            pending = row.status == "PENDING"
            expired = pending and self.state.closed(base.flight_id, row.start_hole, row.closes_at)
            info = {"id": row.id, "scope": row.scope, "start": row.start_hole, "end": row.end_hole,
                    "stake": str(row.stake_per_player if kind == "team" else row.stake_per_hole),
                    "status": "EXPIRED" if expired else row.status,
                    "closes_at": row.closes_at.replace(tzinfo=UTC).isoformat(),
                    "can_decide": pending and not expired and row.approving_player_id == actor_id}
            if kind == "team":
                info["requesting_side"] = row.requesting_side
            else:
                info["requested_by_you"] = row.requesting_player_id == actor_id
            rows.append(info)
        return {"press_offer": self.offer(kind, base, actor_id), "presses": rows}
