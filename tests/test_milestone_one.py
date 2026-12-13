import hashlib
import hmac
import json
import os
import time
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.bot.handlers as handlers
import app.bot.notifications as notifications
import app.database as database
import app.main as main
from app.api import routes_bind
from app.auth import TelegramIdentity, verify_init_data
from app.config import get_settings
from app.linking import create_bind_token, redeem_bind
from app.matches import add_group, handicap
from app.models import Account, Group, Player, RoundHistory

BOT_TOKEN = "test-token"
ORIGIN = "http://testserver"


def telegram_data(user_id, timestamp=None):
    fields = {"auth_date": str(int(time.time()) if timestamp is None else timestamp),
              "user": json.dumps({"id": user_id, "first_name": f"Player {user_id}"})}
    payload = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", BOT_TOKEN.encode(), "sha256")
    return urlencode({**fields, "hash": hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()})


def headers(id_):
    return {"X-Telegram-Init-Data": telegram_data(id_)}


class Bot:
    def __init__(self):
        self.edits = []

    async def get_chat_member(self, chat_id, user_id):
        status = "left" if user_id == 99 or (chat_id == -200 and user_id != 20) else "member"
        if (chat_id, user_id) in {(-100, 10), (-200, 20)}:
            status = "administrator"
        return SimpleNamespace(status=status)

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)

    async def send_message(self, **kwargs):
        self.edits.append(kwargs)
        return SimpleNamespace(message_id=58)


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    url = os.environ.get("PARFLOW_TEST_DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'parflow.db'}")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DEV_AUTH_BYPASS", "false")
    monkeypatch.setenv("BOT_MODE", "disabled")
    monkeypatch.setenv("BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("BOT_USERNAME", "TestParFlowBot")
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_FROM", "parflow@example.test")
    monkeypatch.setenv("SESSION_SECRET", "test-secret-" * 4)
    monkeypatch.setenv("PUBLIC_URL", ORIGIN)
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")
    engine = database.make_engine(url)
    session = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "Session", session)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "Session", session)
    monkeypatch.setattr(notifications, "Session", session)
    monkeypatch.setattr(handlers, "Session", session)

    async def groups():
        async with session.begin() as db:
            for chat_id, title in [(-100, "Pilot group"), (-200, "Other group")]:
                if not await db.scalar(select(Group.id).where(Group.telegram_chat_id == chat_id)):
                    await add_group(db, chat_id, title)
        async with session() as db:
            return (await db.scalars(select(Group.id).where(Group.telegram_chat_id < 0).order_by(Group.id))).all()

    with TestClient(main.app) as client:
        group_ids = client.portal.call(groups)
        bot = Bot()
        main.app.state.telegram_bot = bot
        yield client, group_ids, session, bot
    get_settings.cache_clear()


def test_round_from_rsvp_to_locked_handicaps(pilot):
    client, (group, other_group), session, bot = pilot
    admin = headers(10)
    match_form = {"title": "Weekend round", "scheduled_date": "2026-11-21", "course_id": 1}
    course = client.get(f"/api/v1/groups/{group}/courses", headers=admin).json()[0]
    assert course["total_par"] == sum(hole["par"] for hole in course["holes"]) == 72
    custom = {**course, "name": "Pilot course"}
    custom_id = client.post(f"/api/v1/groups/{group}/courses", json=custom, headers=admin).json()["id"]
    assert client.post(f"/api/v1/groups/{other_group}/matches", json=match_form, headers=admin).status_code == 403
    assert client.post(f"/api/v1/groups/{other_group}/matches", json={**match_form, "course_id": custom_id},
                       headers=headers(20)).status_code == 404
    match = client.post(f"/api/v1/groups/{group}/matches", json={**match_form, "course_id": custom_id}, headers=admin)
    assert match.status_code == 201, match.text
    match_id = match.json()["id"]
    url = f"/api/v1/matches/{match_id}"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=headers(99)).status_code == 403
    tiers = {"good_max": 9.5, "medium_max": 20}
    thresholds_endpoint = f"/api/v1/groups/{group}/handicap-thresholds"
    assert client.put(thresholds_endpoint, json=tiers, headers=headers(11)).status_code == 403
    assert client.put(thresholds_endpoint, json=tiers, headers=admin).status_code == 200
    assert client.get(url, headers=admin).json()["handicap_thresholds"] == tiers
    assert client.post(url + "/lock-roster", headers=headers(11)).status_code == 403
    client.portal.call(notifications.refresh_card, bot, match_id)  # Card is absent until /register posts it.
    assert not bot.edits
    async def post_card():
        await notifications.refresh_card(bot, match_id, create=True)

    client.portal.call(post_card)
    assert bot.edits[0]["text"].startswith("Weekend round")

    member_lookup = {}
    for user in range(10, 20):
        response = client.post(url + "/rsvp", json={"status": "PLAYING"}, headers=headers(user))
        assert response.status_code == 200, response.text
        member_lookup[user] = response.json()["viewer"]["id"]
    assert bot.edits[-1]["message_id"] == 58
    result = client.post(url + "/guests", json={"display_name": "Guest scorer"}, headers=admin).json()
    guest_id = next(person["id"] for person in result["roster"] if person["guest"])
    assert result["suggested_sizes"] == [6, 5]
    assert client.post(url + "/lock-roster", headers=admin).json()["status"] == "SETUP"
    assert client.post(url + "/rsvp", json={"status": "MAYBE"}, headers=headers(12)).status_code == 409

    result = client.post(url + "/flights/auto", headers=admin).json()
    assert [len(flight["player_ids"]) for flight in result["flights"]] == [6, 5]
    assignments = [{"player_ids": flight["player_ids"], "scorekeeper_id": flight["scorekeeper_id"]}
                   for flight in result["flights"]]
    assignments[0]["player_ids"][-1], assignments[1]["player_ids"][-1] = (
        assignments[1]["player_ids"][-1], assignments[0]["player_ids"][-1])
    for assignment in assignments:
        assignment["scorekeeper_id"] = next(id_ for id_ in assignment["player_ids"] if id_ != guest_id)
    result = client.put(url + "/flights", json={"flights": assignments}, headers=admin)
    assert result.status_code == 200, result.text
    result = client.post(url + "/start", headers=admin).json()
    assert result["status"] == "LIVE"
    flights = result["flights"]
    assert client.post(url + "/finish", headers=admin).status_code == 409

    changed_course = {**custom, "name": "Updated course", "holes": [{"par": 5, **{
        key: hole[key] for key in ("is_give_2", "is_give_4")}} for hole in custom["holes"]]}
    assert client.put(f"/api/v1/groups/{group}/courses/{custom_id}", json=changed_course, headers=admin).status_code == 200
    assert client.get(url, headers=admin).json()["total_par"] == 72

    flight = next(f for f in flights if guest_id in f["player_ids"])
    keeper = headers(next(user for user, id_ in member_lookup.items() if id_ == flight["scorekeeper_id"]))
    member = headers(next(user for user, id_ in member_lookup.items() if user != 10 and id_ != flight["scorekeeper_id"]))
    first = {"operation_id": str(uuid4()), "flight_id": flight["id"], "player_id": guest_id,
             "hole_number": 1, "strokes": 4, "expected_version": 0}
    endpoint = url + "/scores"
    assert client.post(endpoint, json=first, headers=member).status_code == 403
    assert client.post(endpoint, json=first, headers=keeper).json()["version"] == 1
    second = {**first, "operation_id": str(uuid4()), "strokes": 5, "expected_version": 1}
    assert client.post(endpoint, json=second, headers=keeper).json()["version"] == 2
    assert client.post(endpoint, json=first, headers=keeper).json()["version"] == 1
    stale = {**first, "operation_id": str(uuid4()), "strokes": 7}
    assert client.post(endpoint, json=stale, headers=keeper).json()["detail"]["current"]["strokes"] == 5
    assert client.post(endpoint, json={**first, "strokes": 9}, headers=keeper).status_code == 409

    for entry in flights:
        for id_ in entry["player_ids"]:
            for hole in result["holes"]:
                if (id_, hole["hole_number"]) == (guest_id, 1):
                    continue
                response = client.post(endpoint, headers=admin, json={
                    "operation_id": str(uuid4()), "flight_id": entry["id"], "player_id": id_,
                    "hole_number": hole["hole_number"], "strokes": hole["par"], "expected_version": 0,
                })
                assert response.status_code == 200, response.text
    assert client.post(url + "/finish", headers=admin).json()["status"] == "SETTLED"
    assert client.post(url + "/finish", headers=admin).status_code == 200
    assert client.post(endpoint, json={**second, "operation_id": str(uuid4())}, headers=keeper).status_code == 409

    async def history():
        async with session() as db:
            assert await db.scalar(select(func.count()).select_from(RoundHistory)
                                   .where(RoundHistory.match_day_id == match_id)) == 11
            guest = await db.get(RoundHistory, (guest_id, match_id))
            assert (guest.gross_score, guest.course_par, guest.differential) == (73, 72, 1)

    client.portal.call(history)


def test_magic_link_and_bind_preserve_guest_profile(pilot, monkeypatch):
    client, (group, _), session, bot = pilot
    inbox = []
    telegram_id = 1000 + uuid4().int % 10**9
    monkeypatch.setattr(routes_bind, "send_login_email", lambda email, link, _: inbox.append((email, link)))
    origin = {"Origin": ORIGIN}
    assert client.post("/api/v1/auth/magic", headers=origin, json={"email": f"member-{uuid4()}@example.test"}).status_code == 200
    token = inbox[0][1].split("=", 1)[1]
    assert client.post("/api/v1/auth/magic/consume", headers=origin, json={"token": token}).status_code == 200
    assert client.post("/api/v1/auth/magic/consume", headers=origin, json={"token": token}).status_code == 400
    assert client.post("/api/v1/account/bind", headers={"Origin": "http://other.test"}).status_code == 403
    bind_url = client.post("/api/v1/account/bind", headers=origin).json()["url"]

    async def bind_account():
        async with session.begin() as db:
            await redeem_bind(db, bind_url, TelegramIdentity(telegram_id, "Returning player"), bot)
        with pytest.raises(HTTPException, match="already used"):
            async with session.begin() as db:
                await redeem_bind(db, bind_url, TelegramIdentity(44, "Other"), bot)

    client.portal.call(bind_account)
    assert client.get("/api/v1/auth/me").json()["account"]["telegram_linked"] is True
    match_form = {"title": "Guest round", "scheduled_date": "2026-11-22", "course_id": 1}
    match = client.post(f"/api/v1/groups/{group}/matches", json=match_form, headers=headers(10)).json()
    url = f"/api/v1/matches/{match['id']}"
    assert client.get(url).status_code == 200  # Email session can use the verified group identity.
    assert client.post(url + "/rsvp", headers=headers(telegram_id), json={"status": "MAYBE"}).status_code == 200
    result = client.post(url + "/guests", headers=headers(10), json={"display_name": "Guest profile"}).json()
    guest_id = next(player["id"] for player in result["roster"] if player["guest"])
    guest_url = client.post(f"/api/v1/groups/{group}/guests/{guest_id}/bind", headers=headers(10)).json()["url"]

    async def claim():
        async with session.begin() as db:
            await redeem_bind(db, guest_url.rsplit("/", 1)[1], TelegramIdentity(telegram_id, "Returning player"), bot)
        async with session() as db:
            guest = await db.get(Player, guest_id)
            account = await db.scalar(select(Account).where(Account.email == inbox[0][0]))
            assert (guest.telegram_user_id, guest.account_id, guest.is_guest) == (telegram_id, account.id, False)

    client.portal.call(claim)
    assert client.get(url).json()["viewer"]["id"] == guest_id
    assert client.post("/api/v1/account/unlink", headers=origin).status_code == 200
    assert client.get("/api/v1/auth/me").json()["account"]["telegram_linked"] is False


def test_signature_and_five_round_rule():
    assert verify_init_data(telegram_data(5, 1000), BOT_TOKEN, now=1000).id == 5
    with pytest.raises(HTTPException, match="expired"):
        verify_init_data(telegram_data(5, 1000), BOT_TOKEN, now=50000)
    with pytest.raises(HTTPException, match="Invalid"):
        verify_init_data(telegram_data(5, 1000).replace("1000", "1001", 1), BOT_TOKEN, now=1000)
    assert handicap([1, 2, 3, 4]) == {"index": None, "tier": "UNRATED"}
    assert handicap([8, 8, 30, 12, 22, -5]) == {"index": 8.0, "tier": "GOOD"}
    assert handicap([8, 9, 30, 12, 22]) == {"index": 8.5, "tier": "MEDIUM"}
    assert handicap([18, 19, 30, 25, 22]) == {"index": 18.5, "tier": "BEGINNER"}


def test_bot_registration_and_lobby(pilot):
    client, _, _, bot = pilot
    chat = SimpleNamespace(id=-100, type="supergroup", title="Pilot")
    admin = SimpleNamespace(id=10, full_name="Organizer", username=None)
    member = SimpleNamespace(id=11, full_name="Member", username=None)
    replies = []

    async def reply(text, **kwargs):
        replies.append((text, kwargs))

    date = "2026-11-23"
    event = SimpleNamespace(effective_chat=chat, effective_user=admin,
                            effective_message=SimpleNamespace(reply_text=reply))
    ctx = SimpleNamespace(bot=bot, args=[date, "Bot round"])
    client.portal.call(handlers.register, event, ctx)
    assert bot.edits[-1]["text"].startswith("Bot round")
    callback = bot.edits[-1]["reply_markup"].inline_keyboard[0][0].callback_data
    match_id = callback.split(":")[1]
    client.portal.call(handlers.register, event, ctx)
    assert bot.edits[-1]["message_id"] == 58
    event.callback_query = SimpleNamespace(data=callback, from_user=member, answer=reply)
    client.portal.call(handlers.rsvp_callback, event, ctx)
    assert replies[-1][0] == "RSVP saved"
    assert "1 playing" in bot.edits[-1]["text"]
    event.effective_user = member
    ctx.args = [match_id]
    client.portal.call(handlers.golf, event, ctx)
    assert replies[-1][1]["reply_markup"].inline_keyboard[0][0].url.endswith(f"startapp=match_{match_id}")


def test_dynamic_props_and_settlement_delivery(pilot, monkeypatch):
    from datetime import timedelta

    from PIL import Image
    from telegram.error import NetworkError

    from app import bets
    from app.bot import delivery
    from app.models import MatchNotification, Settlement, utcnow

    client, (group, _), session, bot = pilot
    monkeypatch.setattr(delivery, "Session", session)
    admin_id = 10
    admin = headers(admin_id)
    match = client.post(f"/api/v1/groups/{group}/matches", headers=admin, json={
        "title": "Milestone 2 round", "scheduled_date": "2026-11-24", "course_id": 1,
    }).json()
    match_id = match["id"]
    url = f"/api/v1/matches/{match_id}"

    def post(path, player=admin_id, data=None, status=200):
        response = client.post(url + path, headers=headers(player), json=data)
        assert response.status_code == status, response.text
        return response.json()

    def market(player=admin_id):
        response = client.get(url + "/bets", headers=headers(player))
        assert response.status_code == 200, response.text
        return response.json()

    players = {}
    for player in range(10, 17):
        viewer = post("/rsvp", player, {"status": "PLAYING"})["viewer"]
        players[viewer["id"]] = player
    seller = next(id_ for id_, player in players.items() if player == admin_id)
    post("/lock-roster")
    flights = post("/flights/auto")["flights"]
    assert len(flights) == 2
    flight = next(flight for flight in flights if seller in flight["player_ids"])
    flight_id = flight["id"]
    opponent = next(id_ for id_ in flight["player_ids"] if id_ != seller)
    other_flight_id = next(f["id"] for f in flights if f["id"] != flight_id)
    pvp = {"opponent_id": opponent, "stake_per_hole": "75", "give_mode": "GIVE_2", "give_receiver_id": seller}
    post("/bets/pvp", data=pvp, status=201)
    bet_id = market()["pvp"][0]["id"]
    assert market(61)["pvp"] == []
    post(f"/bets/pvp/{bet_id}/decision", 61, {"accept": True}, 404)
    post(f"/bets/pvp/{bet_id}/decision", players[opponent], {"accept": True})

    def team(start, end, status=200):
        response = client.put(url + f"/bets/flights/{flight_id}/team", headers=admin, json={
            "start_hole": start, "end_hole": end, "team_a_player_ids": [seller],
            "team_b_player_ids": [opponent], "base_stake_per_player": "50",
        })
        assert response.status_code == status, response.text

    team(1, 9)
    team(8, 18, 409)
    root = post("/bets/props", data={"tier": "PAR", "target_count": 17, "max_total_stake": "4000"}, status=201)["id"]
    prefix = f"/bets/props/{root}"
    post(prefix + "/entries", 61, {"stake_amount": "1001"}, 201)
    counter = post(prefix + "/entries", 62, {"stake_amount": "1001", "comparison": "STRICTLY_GREATER",
                                           "odds": "1.25", "counter": True}, 201)["id"]
    post(f"{prefix}/entries/{counter}/decision", 62, {"accept": True}, 403)
    post(f"{prefix}/entries/{counter}/decision", data={"accept": True})
    assert market(63)["props"][0]["entries"] == []
    post(prefix + "/entries", 63, {"stake_amount": "2000"}, 409)
    short = post("/bets/props", data={"tier": "BIRDIE", "target_count": 3, "window_minutes": 1}, status=201)["id"]
    # No score or client timestamp is needed for the server to enforce elapsed time.
    with monkeypatch.context() as clock:
        clock.setattr(bets, "utcnow", lambda: utcnow() + timedelta(minutes=2))
        post(f"/bets/props/{short}/entries", 63, {"stake_amount": "200"}, 409)

    client.portal.call(delivery.deliver_pending, bot)
    buy_links = [message["reply_markup"].inline_keyboard[0][0] for message in bot.edits if "reply_markup" in message]
    assert any(link.text == "💰 Buy Action" and link.url.endswith(f"startapp=match_{match_id}_prop_{root}")
               for link in buy_links)
    post("/flights/auto", status=409)
    started = post("/start")
    post(f"/flights/{flight_id}/start-hole", 63, {"hole_number": 1}, 403)
    post(f"/flights/{flight_id}/start-hole", data={"hole_number": 1})
    post(prefix + "/entries", 63, {"stake_amount": "100"}, 409)
    team(1, 9, 409)
    team(10, 18)

    pars = {hole["hole_number"]: hole["par"] for hole in started["holes"]}
    recorded = set()

    def score(flight_, player_id, hole, extra=0):
        recorded.add((player_id, hole))
        post("/scores", data={"operation_id": str(uuid4()), "flight_id": flight_, "player_id": player_id,
                              "hole_number": hole, "strokes": pars[hole] + extra, "expected_version": 0})

    score(flight_id, seller, 1, 1)
    post(prefix + "/amendment", data={"effective_from_hole": 3, "birdie_counts_as_two": True,
                                    "adjusted_odds_multiplier": "1.5"}, status=409)
    score(flight_id, seller, 2, 1)
    post(prefix + "/amendment", data={"effective_from_hole": 3, "birdie_counts_as_two": True,
                                    "adjusted_odds_multiplier": "1.5"}, status=201)
    post(prefix + "/amendment/decision", 61, {"accept": True})
    post(prefix + "/amendment/decision", 62, {"accept": False})
    assert market(61)["props"][0]["entries"][0]["payout"] == "1502"
    assert market(62)["props"][0]["entries"][0]["payout"] == "1251"
    score(flight_id, seller, 4, 1)  # Out-of-order sync closes the hole-3 boundary.
    post(f"/bets/props/{short}/entries", 63, {"stake_amount": "100"}, 409)
    post(prefix + "/amendment/decision", 61, {"accept": False}, 409)
    score(flight_id, seller, 3, 1)
    rescue_data = {"parent_prop_bet_id": root, "tier": "PAR", "target_count": 4,
                   "start_hole": 5, "end_hole": 18, "default_odds_multiplier": "2"}
    post("/bets/props", data=rescue_data, status=409)
    for hole in range(5, 13):
        score(flight_id, seller, hole, 1)
    rescue_data["start_hole"] = 13
    rescue = post("/bets/props", data=rescue_data, status=201)["id"]
    post("/bets/props", data=rescue_data, status=409)
    post(f"/bets/props/{rescue}/entries", 61, {"stake_amount": "1000"}, 201)
    assert market()["settlement"] is None
    assert client.get(url + "/bets", headers=headers(99)).status_code == 403

    for row in flights:
        for player_id in row["player_ids"]:
            for hole in pars:
                if (player_id, hole) not in recorded:
                    score(row["id"], player_id, hole)
    assert other_flight_id != flight_id
    post("/finish")
    post("/finish")
    result = market()["settlement"]
    by_player = {row["player_id"]: row for row in result["players"]}
    assert by_player[seller]["prop_net"] == "-753"
    assert sorted(int(row["prop_net"]) for row in result["players"] if row["player_id"] not in players) == [-498, 1251]
    assert sum(int(row["total_net"]) for row in result["players"]) == 0
    assert market(63)["private_pvp"] == []
    assert len(market(players[opponent])["private_pvp"]) == 1
    assert "stake_per_hole" not in str(result)

    # Restarting delivery after a Telegram failure retries only the failed receipt.
    photos = []
    active_attempts = []

    async def send_photo(chat_id, photo, caption):
        if not caption.startswith("Milestone 2 round · "):
            return
        active_attempts.append(photo.name)
        if photo.name == "parflow-settlement.png" and active_attempts.count(photo.name) == 1:
            raise NetworkError("simulated")
        with Image.open(photo) as receipt:
            assert receipt.format == "PNG"
            assert receipt.width > 1000 and receipt.height > 500
        photos.append(photo.name)

    bot.send_photo = send_photo

    async def verify_delivery():
        async with session() as db:
            rows = (await db.scalars(select(MatchNotification).where(MatchNotification.match_day_id == match_id))).all()
            assert sorted(row.event.split(":")[0] for row in rows) == [
                "prop", "prop", "prop", "scorecard", "settlement", "turn",
            ]
            assert await db.get(Settlement, match_id) is not None
        await delivery.deliver_pending(bot)
        async with session.begin() as db:
            failed = await db.scalar(select(MatchNotification).where(MatchNotification.match_day_id == match_id,
                                                                     MatchNotification.event == "settlement"))
            assert failed.delivered_at is None
            failed.next_attempt_at = utcnow().replace(microsecond=0)
        await delivery.deliver_pending(bot)
        await delivery.deliver_pending(bot)

    client.portal.call(verify_delivery)
    assert photos == ["parflow-scorecard.png", "parflow-settlement.png"]


def test_private_pilot_limits_group_access_and_commands(pilot, monkeypatch):
    client, (group, other), _, bot = pilot
    match = {"title": "Scoped rehearsal", "scheduled_date": "2026-11-25", "course_id": 1}
    allowed = client.post(f"/api/v1/groups/{group}/matches", headers=headers(10), json=match).json()["id"]
    outside = client.post(f"/api/v1/groups/{other}/matches", headers=headers(20), json=match).json()["id"]
    monkeypatch.setenv("PILOT_CHAT_ID", "-100")
    get_settings.cache_clear()
    assert client.get(f"/api/v1/matches/{allowed}", headers=headers(10)).status_code == 200
    assert client.get(f"/api/v1/matches/{outside}", headers=headers(20)).status_code == 404
    assert client.get(f"/api/v1/matches/{outside}/bets", headers=headers(20)).status_code == 404

    async def unexpected_reply(*args, **kwargs):
        pytest.fail("The pilot bot must stay quiet in an unrelated group")

    event = SimpleNamespace(effective_chat=SimpleNamespace(id=-200, type="supergroup"),
                            effective_user=SimpleNamespace(id=20),
                            effective_message=SimpleNamespace(reply_text=unexpected_reply))
    for command in (handlers.register, handlers.golf, handlers.settle_command):
        client.portal.call(command, event, SimpleNamespace(bot=bot, args=[]))
