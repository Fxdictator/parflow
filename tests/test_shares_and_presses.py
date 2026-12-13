from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from telegram.error import NetworkError

from app import bets
from app.bot import delivery, handlers
from app.config import get_settings
from app.models import MatchNotification, RoundHistory, Settlement, utcnow
from test_milestone_one import headers, pilot  # noqa: F401


@pytest.mark.parametrize("settlement_source", ["mini_app", "telegram"])
def test_single_flight_shared_prop_and_approved_presses(pilot, monkeypatch, settlement_source):
    client, _, session, bot = pilot
    seller, teammate, leader, opponent, spectator, other_viewer = range(400, 406)
    monkeypatch.setenv("PILOT_CHAT_ID", "-100")
    get_settings.cache_clear()
    monkeypatch.setattr(delivery, "Session", session)

    def call(method, path, actor=seller, data=None, status=200):
        response = client.request(method, "/api/v1" + path, headers=headers(actor), json=data)
        assert response.status_code == status, response.text
        return response.json()

    users = {actor: call("GET", "/profile", actor)["id"] for actor in range(seller, other_viewer + 1)}
    for actor in (teammate, leader, opponent):
        call("POST", "/friends", data={"via": "TELEGRAM_ID", "value": str(actor)}, status=201)
    created = call("POST", "/flights", data={"title": "Shared market and presses", "scheduled_date": "2027-01-01",
                                            "course_id": 1}, status=201)
    flight_path, match = f"/flights/{created['id']}", f"/matches/{created['match_id']}"
    chat = SimpleNamespace(id=-100, type="supergroup", username=None, active_usernames=[])

    async def get_chat(chat_id):
        assert chat_id == -100
        return chat

    bot.get_chat = get_chat

    def command(actor=seller, destination=chat):
        replies = []

        async def reply_text(text):
            replies.append(text)

        event = SimpleNamespace(effective_chat=destination, effective_user=SimpleNamespace(id=actor),
                                effective_message=SimpleNamespace(reply_text=reply_text))
        client.portal.call(handlers.settle_command, event, SimpleNamespace(bot=bot, args=[f"flight_{created['id']}"]))
        return "".join(replies)

    async def receipt_rows(db):
        return list(await db.scalars(select(MatchNotification).where(
            MatchNotification.match_day_id == created["match_id"]).order_by(MatchNotification.id)))

    async def assert_unqueued():
        async with session() as db:
            assert await receipt_rows(db) == []

    roster = call("PUT", flight_path + "/roster", data={"players": [
        {"user_id": users[seller], "team": "A", "scorekeeper": True, "captain": True},
        {"user_id": users[teammate], "team": "A"},
        {"user_id": users[leader], "team": "B", "captain": True},
        {"user_id": users[opponent], "team": "B"},
    ]})
    players = {actor: next(row["player_id"] for row in roster["players"] if row["user_id"] == users[actor])
               for actor in (seller, teammate, leader, opponent)}

    def market(actor=seller):
        return call("GET", match + "/bets", actor)

    call("PUT", f"{match}/bets/flights/{created['id']}/team", data={
        "team_a_player_ids": [players[seller], players[teammate]],
        "team_b_player_ids": [players[leader], players[opponent]], "base_stake_per_player": "100",
    })
    team_id = market()["team"][0]["id"]
    call("POST", match + "/bets/pvp", data={"opponent_id": players[leader], "stake_per_hole": "100",
                                           "give_mode": "GIVE_2", "give_receiver_id": players[seller]}, status=201)
    pair_id = market()["pvp"][0]["id"]
    call("POST", f"{match}/bets/pvp/{pair_id}/decision", leader, {"accept": True})
    prop_id = call("POST", match + "/bets/props", data={"tier": "PAR", "target_count": 17,
                                                       "max_total_stake": "2000"}, status=201)["id"]
    prop = market()["props"][0]
    assert len(prop["share_token"]) == 48 and market(leader)["props"][0]["share_token"] is None
    shared = f"/shared-props/{prop['share_token']}"
    assert client.get("/api/v1" + shared).status_code == 401
    call("GET", "/shared-props/" + "0" * 48, spectator, status=404)
    call("GET", match + "/bets", spectator, status=404)
    call("POST", shared + "/entries", seller, {"stake_amount": "1000"}, status=422)
    read = call("GET", shared, spectator)
    assert {"flight_id", "match_id", "seller_id", "pvp", "entries"}.isdisjoint(read)
    call("POST", shared + "/entries", spectator, {"stake_amount": "1001", "counter": True,
                                                  "odds": "1.25", "comparison": "STRICTLY_GREATER"}, status=201)
    assert call("GET", shared, other_viewer)["entry"] is None
    call("POST", shared + "/entries", spectator, {"stake_amount": "1001"}, status=409)
    counter = market()["props"][0]["entries"][0]
    call("POST", f"{match}/bets/props/{prop_id}/entries/{counter['id']}/decision", data={"accept": True})
    call("POST", shared + "/entries", other_viewer, {"stake_amount": "800"}, status=409)

    started = call("POST", match + "/start")
    pars = {row["hole_number"]: row["par"] for row in started["holes"]}
    written = set()

    def score(actor, hole):
        extra = int(actor in {seller, teammate} and hole <= 3)
        call("POST", match + "/scores", data={"operation_id": str(uuid4()), "flight_id": created["id"],
             "player_id": players[actor], "hole_number": hole, "strokes": pars[hole] + extra,
             "expected_version": 0})
        written.add((actor, hole))

    score(leader, 1)
    assert call("GET", shared, spectator)["open"] is True
    call("POST", f"{match}/flights/{created['id']}/start-hole", data={"hole_number": 1})
    call("POST", shared + "/entries", other_viewer, {"stake_amount": "100"}, status=409)

    team_presses = f"{match}/bets/team/{team_id}/presses"
    pair_presses = f"{match}/bets/pvp/{pair_id}/presses"
    single = {"scope": "SINGLE_HOLE", "start_hole": 3}
    call("POST", team_presses, data=single, status=409)
    for hole in (1, 2):
        for actor in players:
            if (actor, hole) not in written:
                score(actor, hole)
    amendment = f"{match}/bets/props/{prop_id}/amendment"
    call("POST", amendment, data={"effective_from_hole": 3, "birdie_counts_as_two": True,
                                   "adjusted_odds_multiplier": "1.5"}, status=201)
    call("POST", shared + "/amendment/decision", other_viewer, {"accept": True}, status=403)
    call("POST", shared + "/amendment/decision", spectator, {"accept": True})
    assert call("GET", shared, spectator)["entry"]["payout"] == "1502"

    call("POST", team_presses, teammate, single, status=403)
    call("POST", team_presses, leader, single, status=409)
    team_press = call("POST", team_presses, data=single, status=201)["id"]
    pair_press = call("POST", pair_presses, data={"scope": "REMAINING_HOLES", "start_hole": 3, "stake": "75"},
                      status=201)["id"]
    assert market(leader)["team"][0]["presses"][0]["stake"] == "100"
    assert market(leader)["pvp"][0]["presses"][0]["stake"] == "75"
    assert market(teammate)["pvp"] == []
    call("POST", f"{pair_presses}/{pair_press}/decision", opponent, {"accept": True}, status=404)
    call("POST", f"{team_presses}/{team_press}/decision", opponent, {"accept": True}, status=403)
    correction = {"flight_id": created["id"], "player_id": players[teammate], "hole_number": 2}
    call("POST", match + "/scores", data={**correction, "operation_id": str(uuid4()),
                                          "strokes": pars[2] - 1, "expected_version": 1})
    call("POST", f"{team_presses}/{team_press}/decision", leader, {"accept": True}, status=409)
    call("POST", match + "/scores", data={**correction, "operation_id": str(uuid4()),
                                          "strokes": pars[2] + 1, "expected_version": 2})
    call("POST", f"{team_presses}/{team_press}/decision", leader, {"accept": True})
    call("POST", f"{pair_presses}/{pair_press}/decision", leader, {"accept": True})
    call("POST", team_presses, data=single, status=409)
    for actor in players:
        score(actor, 3)
    fourth = {**single, "start_hole": 4}
    decline = call("POST", team_presses, data=fourth, status=201)["id"]
    call("POST", f"{team_presses}/{decline}/decision", leader, {"accept": False})
    stale = call("POST", team_presses, data=fourth, status=201)["id"]
    with monkeypatch.context() as clock:
        clock.setattr(bets, "utcnow", lambda: utcnow() + timedelta(minutes=3))
        call("POST", f"{team_presses}/{stale}/decision", leader, {"accept": True}, status=409)
        assert market(leader)["team"][0]["presses"][-1]["status"] == "EXPIRED"
    call("POST", f"{match}/flights/{created['id']}/start-hole", data={"hole_number": 4})
    call("POST", f"{team_presses}/{stale}/decision", leader, {"accept": True}, status=409)
    for actor in players:
        score(actor, 4)
    fifth = call("POST", team_presses, data={**single, "start_hole": 5}, status=201)["id"]
    score(opponent, 6)  # A later score can arrive first from the offline queue.
    call("POST", f"{team_presses}/{fifth}/decision", leader, {"accept": True}, status=409)
    assert call("GET", flight_path)["settle_command"] == f"/settle flight_{created['id']}"
    assert call("GET", flight_path, leader)["settle_command"] is None
    if settlement_source == "telegram":
        assert "remaining" in command()
        client.portal.call(assert_unqueued)
    for actor in players:
        for hole in pars:
            if (actor, hole) not in written:
                score(actor, hole)
    audit_path = match + "/settlement/audit"
    call("GET", audit_path, status=409)
    if settlement_source == "mini_app":
        call("POST", match + "/finish")
        call("POST", match + "/finish")
        client.portal.call(assert_unqueued)
    assert command(destination=SimpleNamespace(id=-200, type="supergroup")) == ""
    assert "not found" in command(actor=10)  # Even a group administrator does not own this flight.
    chat.active_usernames = ["public_golf"]
    assert "only be posted to a private group" in command()
    client.portal.call(assert_unqueued)
    chat.active_usernames = []
    assert "receipts are queued" in command()
    assert "receipts are queued" in command()
    result = market()["settlement"]
    by_id = {row["player_id"]: row for row in result["players"]}
    assert by_id[players[seller]]["team_net"] == "-400"
    assert by_id[players[seller]]["prop_net"] == "-1502"
    assert by_id[players[seller]]["pvp_net"] == "-25"
    assert sum(int(row["total_net"]) for row in result["players"]) == 0
    assert len(result["players"]) == 5
    detail = market()["private_pvp"][0]
    assert detail["base_net"] == "-100" and detail["presses"][0]["net"] == "75"
    assert "presses" not in str(result) and market(teammate)["private_pvp"] == []
    assert call("GET", shared, spectator)["entry"]["net"] == "1502"

    audit = call("GET", audit_path)
    assert [row["outcome"] for row in audit["scores"]["holes"][:4]] == ["B", "B", "B", "PUSH"]
    assert [row["team"] for row in audit["scores"]["roster"]] == ["A", "A", "B", "B"]
    segments = audit["team_segments"]
    assert [(row["kind"], row["start"], row["end"]) for row in segments] == [("BASE", 1, 18), ("PRESS", 3, 3)]
    assert segments[1]["holes"][0]["pot"] == "200"
    assert sum(int(item["net"]) for item in segments[1]["holes"][0]["allocations"]) == 0
    assert {item["player_id"]: item["net"] for item in segments[1]["totals"]}[players[seller]] == "-100"
    prop_detail = audit["props"][0]["entries"][0]
    assert (prop_detail["earned"], prop_detail["payout"], prop_detail["net"], prop_detail["amendment_from"]) == (
        15, "1502", "-1502", 3)
    assert [row["birdie_twice"] for row in prop_detail["holes"][:4]] == [False, False, True, True]
    pvp = audit["private_pvp"][0]
    assert [row["net"] for row in pvp["segments"]] == ["-100", "75"]
    given = pvp["segments"][1]["holes"][1]
    assert (given["hole"], given["your_strokes"], given["your_adjusted"], given["opponent_adjusted"],
            given["net"]) == (4, pars[4], pars[4] - 1, pars[4], "75")
    assert call("GET", audit_path, leader)["private_pvp"][0]["net"] == "25"
    unrelated = call("GET", audit_path, teammate)
    assert unrelated["private_pvp"] == [] and unrelated["props"][0]["entries"] == []
    call("GET", audit_path, spectator, status=404)
    receipts = {}
    for kind in bets.RECEIPT_EVENTS:
        path = "/api/v1" + match + f"/settlement/receipts/{kind}"
        response = client.get(path, headers=headers(leader))
        assert response.status_code == 200 and response.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert response.headers["cache-control"] == "no-store"
        assert client.get(path, headers=headers(spectator)).status_code == 404
        receipts[f"parflow-{kind}.png"] = response.content

    attempts = []
    posted = []

    async def send_document(chat_id, document, caption):
        assert chat_id == -100
        assert caption in ("Shared market and presses · Official 18-hole stroke scorecard",
                           "Shared market and presses · Master net settlement · MMK")
        assert document.read() == receipts[document.name]
        attempts.append(document.name)
        if document.name == "parflow-settlement.png" and attempts.count(document.name) == 1:
            raise NetworkError("simulated")
        posted.append(document.name)

    bot.send_document = send_document

    async def send_photo(chat_id, photo, caption):
        # The MySQL suite shares a database with legacy group tests.
        assert not caption.startswith("Shared market and presses · ")

    bot.send_photo = send_photo

    async def verify_delivery():
        async with session() as db:
            rows = await receipt_rows(db)
            assert [row.event for row in rows] == list(bets.RECEIPT_EVENTS)
            assert all(row.payload == {"telegram_chat_id": "-100"} for row in rows)
            record = await db.get(Settlement, created["match_id"])
            assert record.private_pvp[str(players[seller])][0]["presses"]
            assert set(record.group_result) == {"players", "transfers", "scorecard", "pars", "title", "date", "course"}
            assert len(list(await db.scalars(select(RoundHistory).where(
                RoundHistory.match_day_id == created["match_id"])))) == len(players)

        chat.username = "now_public"
        await delivery.deliver_pending(bot)
        assert not attempts
        chat.username = None
        async with session.begin() as db:
            for row in await receipt_rows(db):
                row.next_attempt_at = utcnow().replace(microsecond=0)

        await delivery.deliver_pending(bot)
        async with session.begin() as db:
            first, second = await receipt_rows(db)
            assert first.delivered_at and not second.delivered_at
            second.next_attempt_at = utcnow().replace(microsecond=0)
        await delivery.deliver_pending(bot)
        await delivery.deliver_pending(bot)

    client.portal.call(verify_delivery)
    assert posted == ["parflow-scorecard.png", "parflow-settlement.png"]
    assert attempts == ["parflow-scorecard.png", "parflow-settlement.png", "parflow-settlement.png"]
    assert "already been posted" in command()


def test_guest_claim_and_spectator_identity_share_one_settlement_row():
    from types import SimpleNamespace
    from app.bets import RoundBets

    state = RoundBets()
    state.flight_of = {5: 1}
    people = {4: SimpleNamespace(user_id=20), 5: SimpleNamespace(user_id=20), 6: SimpleNamespace(user_id=21)}
    totals = {4: {"prop_net": 201, "team_net": 0, "pvp_net": 0},
              5: {"prop_net": 0, "team_net": -150, "pvp_net": 0},
              6: {"prop_net": -201, "team_net": 150, "pvp_net": 0}}
    state.consolidate_payout_aliases(totals, people)
    assert totals == {5: {"prop_net": 201, "team_net": -150, "pvp_net": 0},
                      6: {"prop_net": -201, "team_net": 150, "pvp_net": 0}}
