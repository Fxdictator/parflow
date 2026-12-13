"""User identities and private friend lists independent of Telegram group membership."""
import re
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.matches import fail, handicap
from app.models import Account, ContactRequest, Friendship, Player, RoundHistory, User, UserEntitlement, utcnow


async def provision(db, *, account=None, telegram_id=None, name=None, username=None):
    if account is not None and telegram_id is None:
        telegram_id = account.linked_telegram_id or account.telegram_login_id
    if telegram_id is not None and account is None:
        account = await db.scalar(select(Account).where(
            or_(Account.linked_telegram_id == telegram_id, Account.telegram_login_id == telegram_id)
        ).order_by(Account.id).limit(1))
    if telegram_id is None and account is None:
        raise ValueError("A profile needs a verified identity")
    async def load():
        by_tg = await db.scalar(select(User).where(User.telegram_user_id == telegram_id)) if telegram_id is not None else None
        by_account = await db.scalar(select(User).where(User.account_id == account.id)) if account is not None else None
        if by_tg and by_account and by_tg.id != by_account.id:
            fail(409, "These identities are linked to separate ParFlow profiles")
        return by_tg or by_account

    user = await load()
    if user is None:
        try:
            async with db.begin_nested():
                user = User(account_id=account.id if account else None, telegram_user_id=telegram_id,
                            display_name=name or "ParFlow player", username=username)
                db.add(user)
                await db.flush()
                db.add(UserEntitlement(user_id=user.id))
                await db.flush()
        except IntegrityError:
            user = await load()
            if user is None:
                raise
    if account:
        if user.account_id not in (None, account.id):
            fail(409, "This profile belongs to a different web account")
        user.account_id = account.id
    if telegram_id is not None:
        if user.telegram_user_id not in (None, telegram_id):
            fail(409, "This profile is already linked to another Telegram user")
        user.telegram_user_id = telegram_id
    if name and user.display_name == "ParFlow player":
        user.display_name = name
    if username:
        user.username = username
    await db.flush()
    return user


async def request_user(request, db, *, write=False, optional=False):
    from app.auth import check_origin, session_account, verify_init_data

    config = get_settings()
    raw = request.headers.get("x-telegram-init-data")
    if raw:
        identity = verify_init_data(raw, config.bot_token.get_secret_value())
        return await provision(db, telegram_id=identity.id, name=identity.name, username=identity.username)
    account_id = session_account(request)
    if account_id:
        if write:
            check_origin(request)
        account = await db.get(Account, account_id)
        if account:
            return await provision(db, account=account)
    if config.dev_auth_bypass:
        return await provision(db, telegram_id=1, name="Local organizer")
    if not optional:
        fail(401, "Open ParFlow in Telegram or sign in on the web")
    return None


async def user_stats(db, ids):
    ids = set(ids)
    if not ids:
        return {}
    rows = await db.execute(select(Player.user_id, RoundHistory.match_day_id, RoundHistory.gross_score,
                                   RoundHistory.differential).join(Player, Player.id == RoundHistory.player_id)
                            .where(Player.user_id.in_(ids))
                            .order_by(RoundHistory.locked_at.desc(), RoundHistory.match_day_id.desc(), Player.id))
    rounds = defaultdict(dict)
    for user_id, match_id, gross, differential in rows:
        if len(rounds[user_id]) < 5:
            rounds[user_id].setdefault(match_id, (gross, differential))
    result = {}
    for user_id in ids:
        scores = list(rounds[user_id].values())
        result[user_id] = {**handicap([delta for _, delta in scores]), "rounds_counted": len(scores),
                           "average_stroke": round(sum(gross for gross, _ in scores) / len(scores), 1) if scores else None}
    return result


def user_view(user, stats):
    return {"id": user.id, "name": user.display_name, "username": user.username, "guest": user.is_guest, **stats}


async def friends_for(db, user_id):
    return (await db.scalars(select(User).join(Friendship, Friendship.friend_user_id == User.id)
                             .where(Friendship.user_id == user_id)
                             .order_by(User.display_name, User.id))).all()


async def add_friend(db, user, friend, source):
    if friend.id == user.id:
        fail(422, "You cannot add yourself")
    if friend.is_guest:
        fail(404, "ParFlow user not found")
    existing = await db.get(Friendship, (user.id, friend.id))
    if not existing:
        try:
            async with db.begin_nested():
                db.add(Friendship(user_id=user.id, friend_user_id=friend.id, added_via=source))
                await db.flush()
        except IntegrityError:
            if not await db.get(Friendship, (user.id, friend.id)):
                raise


def normalize_phone(value):
    value = re.sub(r"[\s().-]", "", value or "")
    if value.startswith("00"):
        value = "+" + value[2:]
    if re.fullmatch(r"\+[1-9][0-9]{6,14}", value):
        return value
    return None


async def forget_phone(db, user, *, revoke_requests=True):
    user.phone_discoverable = False
    if revoke_requests:
        await db.execute(update(ContactRequest).where(ContactRequest.user_id == user.id, ContactRequest.kind == "PHONE",
                         ContactRequest.used_at.is_(None)).values(used_at=utcnow()))


async def create_contact_request(db, user, kind):
    from app.auth import random_token, token_digest

    settings = get_settings()
    if not user.telegram_user_id or not settings.bot_username:
        fail(409, "Connect your Telegram account and configure the bot first")
    token = random_token()
    row = ContactRequest(user_id=user.id, token_hash=token_digest(token), kind=kind,
                         expires_at=utcnow() + timedelta(minutes=15))
    db.add(row)
    await db.flush()
    return f"https://t.me/{settings.bot_username}?start=contact_{token}"


async def remove_friend(db, user_id, friend_id):
    await db.execute(delete(Friendship).where(Friendship.user_id == user_id, Friendship.friend_user_id == friend_id))
