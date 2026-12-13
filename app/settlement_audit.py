"""Derive an audit from locked scores and the same pure rules used by settlement."""
from app import betting_engine as engine
from app.bets import entry_rules, prop_rules
from app.presses import APPROVED, pressed_pvp, pressed_team, pvp_rules, team_rules

OUTCOME = {1: "A", -1: "B", 0: "PUSH", None: "PENDING"}


def audit_scorecard(state, names):
    roster = [{"id": id_, "name": names[id_], "team": state.team_codes[id_]} for id_ in state.flight_of]
    roster.sort(key=lambda row: ({"A": 0, "B": 1, "NONE": 2}[row["team"]],
                                 state.members[state.flight_of[row["id"]]][row["id"]]))
    a = [r["id"] for r in roster if r["team"] == "A"]
    b = [r["id"] for r in roster if r["team"] == "B"]
    holes = []
    for number, hole in sorted(state.holes.items()):
        best_a = engine.best_stroke(a, state.scores, number)
        best_b = engine.best_stroke(b, state.scores, number)
        holes.append({"hole": number, "par": hole.par, "best_a": best_a, "best_b": best_b,
                      "outcome": OUTCOME[engine.compare_strokes(best_a, best_b)] if a and b else None,
                      "strokes": [state.scores.get((row["id"], number)) for row in roster]})
    return {"roster": roster, "holes": holes}


def team_segment(state, rule, id_, kind):
    hole_rows = []
    for number in range(rule.start, rule.end + 1):
        best_a = engine.best_stroke(rule.team_a, state.scores, number)
        best_b = engine.best_stroke(rule.team_b, state.scores, number)
        amounts = engine.team_hole_net(rule, state.scores, number)
        hole_rows.append({"hole": number, "best_a": best_a, "best_b": best_b,
                          "outcome": OUTCOME[engine.compare_strokes(best_a, best_b)],
                          "pot": str(sum(value for value in amounts.values() if value > 0)),
                          "allocations": [{"player_id": player, "net": str(value)}
                                          for player, value in amounts.items() if value]})
    return {"id": id_, "kind": kind, "start": rule.start, "end": rule.end,
            "stake": str(rule.stake), "holes": hole_rows,
            "totals": [{"player_id": player, "net": str(amount)}
                       for player, amount in engine.team_net(rule, state.scores).items()]}


def private_segment(state, rule, actor_id, id_, kind):
    as_a = actor_id == rule.a
    direction = 1 if as_a else -1
    other = rule.b if as_a else rule.a
    rows = []
    for number in range(rule.start, rule.end + 1):
        net_a, net_b = engine.pvp_strokes(rule, state.holes[number], state.scores, number)
        mine, theirs = (net_a, net_b) if as_a else (net_b, net_a)
        result = engine.compare_strokes(mine, theirs)
        rows.append({"hole": number, "your_strokes": state.scores[actor_id, number],
                     "opponent_strokes": state.scores[other, number], "your_adjusted": mine,
                     "opponent_adjusted": theirs, "outcome": {1: "WIN", -1: "LOSS", 0: "PUSH"}[result],
                     "net": str((result or 0) * rule.stake)})
    return {"id": id_, "kind": kind, "start": rule.start, "end": rule.end, "stake": str(rule.stake),
            "net": str(direction * engine.pvp_net(rule, state.holes, state.scores)), "holes": rows}


def prop_entry_audit(state, prop, entry, *, viewer_is_seller, names):
    terms = entry_rules(entry, state.amendments.get(prop.id))
    rule = prop_rules(prop)
    points = list(engine.prop_holes(rule, terms, state.holes, state.scores))
    earned = sum(row["points"] for row in points)
    odds = terms.amendment.odds if terms.amendment else terms.odds
    amount = engine.prop_net(rule, terms, state.holes, state.scores)
    net = amount if viewer_is_seller else -amount
    return {"id": entry.id, "other_party": names[entry.buyer_player_id if viewer_is_seller else prop.seller_player_id],
            "comparison": terms.comparison, "stake": str(terms.stake), "odds": str(odds),
            "payout": str(engine.payout(terms.stake, odds)), "net": str(net), "earned": earned,
            "amendment_from": terms.amendment.effective_from if terms.amendment else None, "holes": points}


async def build_audit(state, actor, result):
    names = {id_: player.display_name for id_, player in (await state.people()).items()}
    names.update({row["player_id"]: row["name"] for row in result["players"]})
    aliases = await state.player_aliases(actor)
    teams = []
    for team in state.teams:
        rule = team_rules(team)
        teams.append(team_segment(state, rule, team.id, "BASE"))
        teams.extend(team_segment(state, pressed_team(rule, press), press.id, "PRESS")
                     for press in state.press_book.team[team.id] if press.status == APPROVED)
    pairs = []
    for pair in state.pvps:
        if pair.status != "ACCEPTED" or actor.id not in {pair.player_a_id, pair.player_b_id}:
            continue
        rule = pvp_rules(pair)
        other = rule.b if actor.id == rule.a else rule.a
        segments = [private_segment(state, rule, actor.id, pair.id, "BASE")]
        segments.extend(private_segment(state, pressed_pvp(rule, press), actor.id, press.id, "PRESS")
                        for press in state.press_book.pvp[pair.id] if press.status == APPROVED)
        pairs.append({"id": pair.id, "opponent": names[other], "give_mode": rule.give_mode,
                      "give_receiver": names.get(rule.receiver), "segments": segments,
                      "net": str(sum(int(segment["net"]) for segment in segments))})
    props = []
    for prop in state.props.values():
        seller = prop.seller_player_id in aliases
        entries = [prop_entry_audit(state, prop, entry, viewer_is_seller=seller, names=names)
                   for entry in state.accepted(prop) if seller or entry.buyer_player_id in aliases]
        posted = prop_rules(prop)
        default_terms = engine.PropEntry(0, 0, prop.default_comparison, prop.default_odds_multiplier)
        earned, _, _ = engine.prop_progress(posted, default_terms, state.holes, state.scores)
        props.append({"id": prop.id, "seller": names[prop.seller_player_id], "tier": prop.tier,
                      "target": prop.target_count, "comparison": prop.default_comparison, "start": prop.start_hole,
                      "end": prop.end_hole, "earned": earned, "rescue": prop.parent_prop_bet_id is not None, "entries": entries})
    return {"scores": audit_scorecard(state, names), "team_segments": teams, "props": props,
            "private_pvp": pairs}
