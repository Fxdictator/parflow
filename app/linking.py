import re
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import delete, or_, select, update

from app.auth import random_token, telegram_role, token_digest
from app.config import get_settings
from app.matches import fail
from app.profile_linking import claim_flight_guest, link_account_profile, unlink_profile
from app.models import Account, BindToken, FlightPlayer, Group, MatchDay, Player, Registration, RoundHistory, utcnow

TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def parse_bind_token(value):
    candidate = value.strip()
    if candidate.startswith(("https://", "http://")):
        parsed = urlsplit(candidate)
        configured = urlsplit(get_settings().public_url)
        if (parsed.scheme, parsed.netloc) != (configured.scheme, configured.netloc) or parsed.query or parsed.fragment:
            fail(400, "Use a ParFlow bind URL or its raw token")
        candidate = parsed.path.removeprefix("/api/v1/client/")
        if candidate == parsed.path:
            fail(400, "Use a ParFlow bind URL or its raw token")
    if not TOKEN_PATTERN.fullmatch(candidate):
        fail(400, "Use a ParFlow bind URL or its raw token")
    return candidate


async def create_bind_token(db, *, account_id=None, player_id=None):
    token = random_token()
    db.add(BindToken(digest=token_digest(token), account_id=account_id, player_id=player_id,
                     expires_at=utcnow() + timedelta(minutes=15)))
    await db.flush()
    return f"{get_settings().public_url}/api/v1/client/{token}"


async def revoke_tokens(db, *, account_id=None, player_ids=()):
    conditions = []
    if account_id is not None:
        conditions.append(BindToken.account_id == account_id)
    if player_ids:
        conditions.append(BindToken.player_id.in_(player_ids))
    if conditions:
        await db.execute(update(BindToken).where(BindToken.used_at.is_(None), or_(*conditions)).values(used_at=utcnow()))


async def merge_placeholder(db, existing, target):
    if target.account_id is not None and existing.account_id not in (None, target.account_id):
        fail(409, "This Telegram identity already belongs to another web account in the group")
    activity = await db.scalar(select(FlightPlayer.player_id).where(FlightPlayer.player_id == existing.id).limit(1))
    history = await db.scalar(select(RoundHistory.player_id).where(RoundHistory.player_id == existing.id).limit(1))
    if activity or history:
        fail(409, "Both profiles have flight or round activity. Ask the organizer to resolve the duplicate.")
    registrations = (await db.scalars(select(Registration).where(Registration.player_id == existing.id))).all()
    for row in registrations:
        other = await db.get(Registration, (row.match_day_id, target.id))
        match = await db.get(MatchDay, row.match_day_id)
        if not other and match.is_roster_locked:
            fail(409, "The duplicate has a locked RSVP. Ask the organizer to resolve the duplicate.")
        if not other:
            db.add(Registration(match_day_id=row.match_day_id, player_id=target.id, status=row.status,
                                added_by_player_id=row.added_by_player_id, updated_at=row.updated_at))
    await db.execute(delete(Registration).where(Registration.player_id == existing.id))
    target.is_organizer = target.is_organizer or existing.is_organizer
    account_id = existing.account_id
    existing.telegram_user_id = None
    existing.account_id = None
    existing.username = None
    existing.is_organizer = False
    await db.flush()
    if target.account_id is None:
        target.account_id = account_id


async def redeem_bind(db, value, identity, bot):
    token = parse_bind_token(value)
    now = utcnow()
    digest = token_digest(token)
    candidate = await db.get(BindToken, digest)
    if candidate is None or candidate.used_at or candidate.expires_at <= now:
        fail(400, "This bind token has expired or was already used")
    account = None
    if candidate.account_id:
        await db.execute(update(Account).where(Account.id == candidate.account_id).values(id=Account.id))
        account = await db.get(Account, candidate.account_id, populate_existing=True)
    if account:
        if account.telegram_login_id not in (None, identity.id) or account.linked_telegram_id not in (None, identity.id):
            fail(409, "This web account already belongs to another Telegram user")
        other = await db.scalar(select(Account.id).where(Account.id != account.id,
                                or_(Account.telegram_login_id == identity.id, Account.linked_telegram_id == identity.id)))
        if other:
            fail(409, "This Telegram user already belongs to another web account")
    if candidate.account_id and not account:
        fail(400, "The account no longer exists")
    if candidate.player_id:
        target = await db.get(Player, candidate.player_id)
        players = [target] if target else []
        if target is None or (candidate.account_id is None and not target.is_guest):
            fail(409, "This guest is already claimed")
    else:
        candidates = (await db.scalars(select(Player).where(or_(
            Player.account_id == account.id, Player.telegram_user_id == identity.id
        )).order_by(Player.group_id, Player.id))).all()
        by_group = {}
        for player in candidates:
            if player.group_id not in by_group or player.account_id == account.id:
                by_group[player.group_id] = player
        players = list(by_group.values())
    for target in players:
        group = await db.get(Group, target.group_id)
        if group.telegram_chat_id > 0:
            await claim_flight_guest(db, group, target, identity)
            continue
        await telegram_role(bot, group, identity)
        await db.execute(update(Group).where(Group.id == group.id).values(id=Group.id))
        await db.refresh(target)
        if not account and not target.is_guest:
            fail(409, "This guest is already claimed")
        if account and target.account_id not in (None, account.id):
            fail(409, "This player is linked to another web account")
        if target.telegram_user_id not in (None, identity.id):
            fail(409, "This player is already linked to a different Telegram account")
        existing = await db.scalar(select(Player).where(Player.group_id == group.id,
                                   Player.telegram_user_id == identity.id, Player.id != target.id))
        if existing:
            await merge_placeholder(db, existing, target)
        if account:
            target.account_id = account.id
        target.telegram_user_id = identity.id
        target.display_name = identity.name
        target.username = identity.username
        target.is_guest = False
    result = await db.execute(update(BindToken).where(BindToken.digest == digest, BindToken.used_at.is_(None),
                              BindToken.expires_at > now).values(used_at=now))
    if result.rowcount != 1:
        fail(400, "This bind token has expired or was already used")
    if account:
        account.linked_telegram_id = identity.id
        await link_account_profile(db, account, identity)
    elif target.user_id and group.telegram_chat_id < 0:
        from app.profiles import provision
        user = await provision(db, telegram_id=identity.id, name=identity.name, username=identity.username)
        target.user_id = user.id
    await db.flush()


async def unlink_account(db, account):
    await unlink_profile(db, account=account)
    players = (await db.scalars(select(Player).where(Player.account_id == account.id))).all()
    await revoke_tokens(db, account_id=account.id, player_ids=[p.id for p in players])
    account.linked_telegram_id = None
    for player in players:
        player.telegram_user_id = None
        player.username = None
    await db.flush()


async def unlink_telegram(db, telegram_user_id):
    accounts = (await db.scalars(select(Account).where(Account.linked_telegram_id == telegram_user_id))).all()
    for account in accounts:
        await unlink_account(db, account)
    if not accounts:
        await unlink_profile(db, telegram_id=telegram_user_id)
    remaining = (await db.scalars(select(Player).where(Player.telegram_user_id == telegram_user_id))).all()
    await revoke_tokens(db, player_ids=[p.id for p in remaining])
    for player in remaining:
        player.telegram_user_id = None
        player.username = None
        player.is_guest = player.account_id is None
    await db.flush()
