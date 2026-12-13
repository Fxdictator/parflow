from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from app.bot import friends
from app.linking import redeem_bind
from app.models import Flight, MatchDay, RoundHistory
from test_milestone_one import headers, pilot  # noqa: F401


def test_single_flight_setup_and_scoring(pilot):
    client, _, session, bot = pilot
    owner, alex, bea, outsider, guest = (headers(i) for i in range(200, 205))

    def profile(session_headers):
        response = client.get("/api/v1/profile", headers=session_headers)
        assert response.status_code == 200, response.text
        return response.json()

    assert client.get("/api/v1/profile").status_code == 401
    owner_id, alex_id, bea_id = (profile(actor)["id"] for actor in (owner, alex, bea))
    assert profile(owner)["average_stroke"] is None
    for telegram_id in (201, 202):
        reply = client.post("/api/v1/friends", headers=owner, json={"via": "TELEGRAM_ID", "value": str(telegram_id)})
        assert reply.status_code == 201, reply.text
    response = client.post("/api/v1/flights", headers=owner,
                           json={"title": "December golf", "scheduled_date": "2026-12-07", "course_id": 1})
    assert response.status_code == 201, response.text
    flight_id, match_id = response.json()["id"], response.json()["match_id"]
    path = f"/api/v1/flights/{flight_id}"
    match_path = f"/api/v1/matches/{match_id}"
    assert client.get(path, headers=outsider).status_code == 404
    initial = client.get(path, headers=owner).json()
    assert initial["players"][0]["scorekeeper"] and len(initial["players"]) == 1
    assert initial["share_url"].endswith(f"startapp=flight_{flight_id}")
    created_guest = client.post(path + "/guests", headers=owner, json={"display_name": "Visitor"})
    assert created_guest.status_code == 201, created_guest.text
    visitor = next(row for row in created_guest.json()["players"] if row["guest"])
    entries = [
        {"user_id": owner_id, "team": "NONE", "scorekeeper": True},
        {"user_id": alex_id, "team": "A", "captain": True},
        {"user_id": bea_id, "team": "B", "captain": True},
        {"user_id": visitor["user_id"], "team": "A"},
    ]
    assert client.put(path + "/roster", headers=owner, json={"players": entries + [entries[1]]}).status_code == 422
    entries[2]["captain"] = False
    assert client.put(path + "/roster", headers=owner, json={"players": entries}).status_code == 200
    assert client.post(match_path + "/start", headers=owner).status_code == 422
    entries[2]["captain"] = True
    assigned = client.put(path + "/roster", headers=owner, json={"players": entries})
    assert assigned.status_code == 200, assigned.text
    assert [row["team"] for row in assigned.json()["players"]] == ["NONE", "A", "B", "A"]
    assert client.get("/api/v1/flights", headers=alex).json()["flights"][0]["id"] == flight_id
    assert client.put(path + "/roster", headers=alex, json={"players": entries}).status_code == 403

    round_state = client.get(match_path, headers=owner).json()
    assert round_state["single_flight"] and len(round_state["flights"]) == 1
    assert client.post(match_path + "/flights/auto", headers=owner).status_code == 409
    group_id = round_state["group_id"]
    claim = client.post(f"/api/v1/groups/{group_id}/guests/{visitor['player_id']}/bind", headers=owner)
    assert claim.status_code == 200, claim.text

    async def claim_guest():
        from app.auth import TelegramIdentity
        async with session.begin() as db:
            await redeem_bind(db, claim.json()["url"], TelegramIdentity(204, "Visitor on Telegram"), bot)

    client.portal.call(claim_guest)
    assert client.get(path, headers=guest).status_code == 200
    start = client.post(match_path + "/start", headers=owner)
    assert start.status_code == 200, start.text
    assert client.post(path + "/guests", headers=owner, json={"display_name": "Late guest"}).status_code == 409
    assert client.post(path + f"/friends/{bea_id}", headers=alex).status_code == 201

    player = next(row for row in assigned.json()["players"] if row["user_id"] == alex_id)
    first = {"operation_id": str(uuid4()), "flight_id": flight_id, "player_id": visitor["player_id"],
             "hole_number": 1, "strokes": 4, "expected_version": 0}
    assert client.post(match_path + "/scores", headers=alex, json=first).status_code == 403
    assert client.post(match_path + "/scores", headers=owner, json=first).status_code == 200

    async def record_scores_for_average():
        from app.models import HoleScore
        async with session.begin() as db:
            match = await db.get(MatchDay, match_id)
            for row in assigned.json()["players"]:
                for hole in match.course_snapshot:
                    if row["player_id"] == visitor["player_id"] and hole["hole_number"] == 1:
                        continue
                    db.add(HoleScore(flight_id=flight_id, player_id=row["player_id"], hole_number=hole["hole_number"],
                                     strokes=hole["par"], version=1, updated_by_player_id=player["player_id"]))

    client.portal.call(record_scores_for_average)
    settled = client.post(match_path + "/finish", headers=owner)
    assert settled.status_code == 200, settled.text
    assert profile(guest)["average_stroke"] == 72.0
    assert profile(guest)["tier"] == "UNRATED"

    async def stored():
        async with session() as db:
            assert list(await db.scalars(select(Flight.id).where(Flight.match_day_id == match_id))) == [flight_id]
            history = (await db.scalars(select(RoundHistory).where(RoundHistory.match_day_id == match_id))).all()
            assert len(history) == 4

    client.portal.call(stored)


def test_contact_picker_and_verified_phone_privacy(pilot, monkeypatch):
    client, _, session, _ = pilot
    monkeypatch.setattr(friends, "Session", session)
    actor, target, third = (headers(i) for i in range(220, 223))
    for credential in (actor, target, third):
        assert client.get("/api/v1/profile", headers=credential).status_code == 200
    phone = {"via": "PHONE", "value": "+959123456789"}
    assert client.post("/api/v1/friends", headers=actor, json=phone).status_code == 404
    messages = []

    async def reply(text, **kwargs):
        messages.append((text, kwargs))

    event = SimpleNamespace(effective_user=SimpleNamespace(id=221, full_name="Player 221", username=None),
                            effective_message=SimpleNamespace(reply_text=reply))
    phone_request = client.post("/api/v1/friends/contact-request", headers=target, json={"kind": "PHONE"})
    assert phone_request.status_code == 201
    payload = phone_request.json()["url"].split("start=", 1)[1]
    client.portal.call(friends.start, event, SimpleNamespace(args=[payload]))
    assert messages[-1][1]["reply_markup"].keyboard[0][0].request_contact is True
    event.effective_message.contact = SimpleNamespace(user_id=222, phone_number="959123456789")
    client.portal.call(friends.own_contact, event, None)
    assert client.post("/api/v1/friends", headers=actor, json=phone).status_code == 404
    event.effective_message.contact.user_id = 221
    client.portal.call(friends.own_contact, event, None)
    found = client.post("/api/v1/friends", headers=actor, json=phone)
    assert found.status_code == 201, found.text
    assert "959123456789" not in found.text
    assert client.delete("/api/v1/profile/phone-discovery", headers=target).status_code == 200
    assert client.post("/api/v1/friends", headers=third, json=phone).status_code == 404

    request = client.post("/api/v1/friends/contact-request", headers=actor, json={"kind": "CONTACT"}).json()
    event.effective_user.id = 220
    client.portal.call(friends.start, event, SimpleNamespace(args=[request["url"].split("start=", 1)[1]]))
    button = messages[-1][1]["reply_markup"].keyboard[0][0]
    assert button.request_users.user_is_bot is False
    event.effective_message.users_shared = SimpleNamespace(request_id=button.request_users.request_id,
                                                           users=[SimpleNamespace(user_id=222)])
    client.portal.call(friends.users_shared, event, None)
    assert {person["name"] for person in client.get("/api/v1/friends", headers=actor).json()} == {"Player 221", "Player 222"}
