from sqlalchemy import or_, select, update

from app.matches import fail
from app.models import Account, FlightPlayer, Friendship, Group, Player, User, UserEntitlement
from app.profiles import forget_phone, provision


async def retained_profile(db, profile):
    if await db.scalar(select(Player.id).where(Player.user_id == profile.id).limit(1)):
        return True
    if await db.scalar(select(Friendship.user_id).where(
        or_(Friendship.user_id == profile.id, Friendship.friend_user_id == profile.id)).limit(1)):
        return True
    entitlement = await db.get(UserEntitlement, profile.id)
    return bool(entitlement and (entitlement.round_credits_remaining or entitlement.plan_tier != "FREE"))


async def link_account_profile(db, account, identity):
    web = await db.scalar(select(User).where(User.account_id == account.id))
    telegram = await db.scalar(select(User).where(User.telegram_user_id == identity.id))
    if web and telegram and web.id != telegram.id:
        for id_ in sorted([web.id, telegram.id]):
            await db.execute(update(User).where(User.id == id_).values(id=User.id))
        if telegram.account_id not in (None, account.id):
            fail(409, "This Telegram profile belongs to another web account")
        web_in_use, telegram_in_use = await retained_profile(db, web), await retained_profile(db, telegram)
        if web_in_use and telegram_in_use:
            fail(409, "Both profiles have flight or friend activity. Contact the organizer to reconcile them.")
        if web_in_use:
            number, verified, discoverable = telegram.phone_number, telegram.phone_verified_at, telegram.phone_discoverable
            await clear_phone(db, telegram)
            telegram.telegram_user_id = None
            await db.flush()
            web.telegram_user_id = identity.id
            web.phone_number, web.phone_verified_at, web.phone_discoverable = number, verified, discoverable
        else:
            web.account_id = None
            await db.flush()
            telegram.account_id = account.id
    return await provision(db, account=account, telegram_id=identity.id, name=identity.name, username=identity.username)


async def claim_flight_guest(db, group, player, identity):
    await db.execute(update(Group).where(Group.id == group.id).values(id=Group.id))
    await db.refresh(player)
    if not player.is_guest:
        fail(409, "This guest is already claimed")
    guest = await db.get(User, player.user_id)
    if guest is None or not guest.is_guest:
        fail(409, "This guest is already claimed")
    user = await provision(db, telegram_id=identity.id, name=identity.name, username=identity.username)
    existing = await db.scalar(select(Player.id).where(Player.group_id == group.id, Player.user_id == user.id,
                                                       Player.id != player.id).limit(1))
    if existing:
        overlap = select(FlightPlayer.flight_id).where(FlightPlayer.player_id == existing)
        if await db.scalar(select(FlightPlayer.flight_id).where(FlightPlayer.player_id == player.id,
                                                                  FlightPlayer.flight_id.in_(overlap)).limit(1)):
            fail(409, "You already occupy another slot in this flight")
    player.user_id = user.id
    player.display_name = user.display_name
    player.is_guest = False
    await db.flush()


async def clear_phone(db, profile):
    await forget_phone(db, profile)
    profile.phone_number = None
    profile.phone_verified_at = None


async def unlink_profile(db, *, account=None, telegram_id=None):
    profile = await db.scalar(select(User).where(User.account_id == account.id if account
                                                else User.telegram_user_id == telegram_id))
    if profile is None:
        return
    account = account or (await db.get(Account, profile.account_id) if profile.account_id else None)
    personal = await db.scalar(select(Player.id).join(Group).where(
        Player.user_id == profile.id, Group.telegram_chat_id > 0).limit(1))
    if personal and not (account and account.email):
        fail(409, "Keep an email sign-in on the profile before unlinking Telegram")
    await clear_phone(db, profile)
    profile.telegram_user_id = None
