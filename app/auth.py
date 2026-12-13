import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

import jwt
from fastapi import Request
from sqlalchemy import or_, select, update
from telegram.error import TelegramError

from app.config import get_settings
from app.matches import DEMO_CHAT, fail
from app.models import Account, Group, Player

COOKIE = "parflow_session"


@dataclass(frozen=True)
class TelegramIdentity:
    id: int
    name: str
    username: str | None = None


def verify_init_data(raw, bot_token, *, now=None):
    if not bot_token or len(raw) > 8192:
        fail(401, "Telegram sign-in is unavailable")
    try:
        fields = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        values = dict(fields)
        if len(fields) != len(values):
            raise ValueError
        supplied = values.pop("hash")
        check = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
        secret = hmac.digest(b"WebAppData", bot_token.encode(), "sha256")
        calculated = hmac.new(secret, check.encode(), "sha256").hexdigest()
        if not hmac.compare_digest(calculated, supplied):
            raise ValueError
        age = (time.time() if now is None else now) - int(values["auth_date"])
        if age < -60 or age > 12 * 3600:
            fail(401, "Telegram sign-in expired. Reopen ParFlow to sync your edits.")
        user = json.loads(values["user"])
        if type(user["id"]) is not int or user["id"] <= 0:
            raise ValueError
        name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")]))
        username = user.get("username")
        return TelegramIdentity(user["id"], (name or "Telegram player")[:128], username[:64] if username else None)
    except (ValueError, KeyError, TypeError, AttributeError):
        fail(401, "Invalid Telegram sign-in")


def telegram_identity(user):
    return TelegramIdentity(user.id, (user.full_name or "Telegram player")[:128],
                            user.username[:64] if user.username else None)


def secret_value():
    secret = get_settings().session_secret.get_secret_value()
    if len(secret) < 32:
        fail(503, "Web sign-in needs a configured session secret")
    return secret


def issue_cookie_token(purpose, data, lifetime):
    return jwt.encode({"purpose": purpose, **data, "exp": int(time.time()) + lifetime}, secret_value(), algorithm="HS256")


def read_cookie_token(token, purpose):
    try:
        data = jwt.decode(token, secret_value(), algorithms=["HS256"], options={"require": ["exp"]})
        return data if data.get("purpose") == purpose else None
    except jwt.InvalidTokenError:
        return None


def session_account(request: Request):
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    data = read_cookie_token(token, "session")
    if data:
        return int(data["sub"])
    return None


def set_session(response, account_id):
    response.set_cookie(COOKIE, issue_cookie_token("session", {"sub": str(account_id)}, 8 * 3600),
                        httponly=True, secure=get_settings().public_url.startswith("https://"),
                        samesite="lax", max_age=8 * 3600)
    return response


def check_origin(request):
    origin = request.headers.get("origin")
    if origin != get_settings().public_url:
        fail(403, "The browser origin does not match ParFlow's configured URL")


def random_token():
    return secrets.token_urlsafe(32)


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


async def telegram_role(bot, group, identity):
    if not get_settings().allows_chat(group.telegram_chat_id):
        fail(404, "Group not found")
    if get_settings().dev_auth_bypass and group.telegram_chat_id == DEMO_CHAT and identity.id == 1:
        return "administrator"
    if bot is None:
        fail(503, "Telegram group verification is unavailable")
    try:
        member = await bot.get_chat_member(group.telegram_chat_id, identity.id)
    except TelegramError:
        fail(503, "Telegram group verification is unavailable")
    if member.status in {"left", "kicked"} or (member.status == "restricted" and not member.is_member):
        fail(403, "Join this Telegram group to open its match")
    return member.status


async def telegram_player(db, group, identity, role):
    # Serialize first-login profile creation within the group.
    await db.execute(update(Group).where(Group.id == group.id).values(id=Group.id))
    player = await db.scalar(select(Player).where(Player.group_id == group.id, Player.telegram_user_id == identity.id))
    if player is None:
        account = await db.scalar(select(Account).where(or_(Account.linked_telegram_id == identity.id,
                                                            Account.telegram_login_id == identity.id)))
        existing = await db.scalar(select(Player).where(Player.group_id == group.id, Player.account_id == account.id)) if account else None
        player = Player(group_id=group.id, telegram_user_id=identity.id, display_name=identity.name,
                        username=identity.username, account_id=account.id if account and not existing else None)
        db.add(player)
    if player.user_id is None:
        from app.profiles import provision
        user = await provision(db, telegram_id=identity.id, name=identity.name, username=identity.username)
        player.user_id = user.id
    player._telegram_admin = role in {"creator", "administrator"}
    await db.flush()
    return player


async def actor_for_group(request, db, group, *, write=False):
    settings = get_settings()
    raw = request.headers.get("x-telegram-init-data")
    if raw or (settings.dev_auth_bypass and group.telegram_chat_id == DEMO_CHAT):
        if raw:
            identity = verify_init_data(raw, settings.bot_token.get_secret_value())
        else:
            identity = TelegramIdentity(1, "Ko Min")
        role = await telegram_role(request.app.state.telegram_bot, group, identity)
        return await telegram_player(db, group, identity, role)
    account_id = session_account(request)
    if account_id is None:
        fail(401, "Open from Telegram or sign in on the web")
    if write:
        check_origin(request)
    account = await db.get(Account, account_id)
    if account is None:
        fail(401, "Sign in again")
    player = await db.scalar(select(Player).where(Player.group_id == group.id, Player.account_id == account.id))
    telegram_id = account.linked_telegram_id or account.telegram_login_id
    if player is None and telegram_id:
        identity = TelegramIdentity(telegram_id, "Telegram player")
        role = await telegram_role(request.app.state.telegram_bot, group, identity)
        player = await telegram_player(db, group, identity, role)
        if player.account_id not in (None, account.id):
            fail(409, "This player profile belongs to another web account")
        player.account_id = account.id
    if player is None:
        fail(403, "This web account has no profile in the group")
    if player.telegram_user_id:
        role = await telegram_role(request.app.state.telegram_bot, group, TelegramIdentity(player.telegram_user_id, player.display_name))
        player._telegram_admin = role in {"creator", "administrator"}
    return player
