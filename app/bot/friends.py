"""Explicit Telegram user selection and opt-in contact verification in private chat."""
import re

from sqlalchemy import select, update
from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, KeyboardButtonRequestUsers,
    ReplyKeyboardMarkup, ReplyKeyboardRemove,
)

from app.auth import telegram_identity, token_digest
from app.config import get_settings
from app.database import Session
from app.linking import TOKEN_PATTERN
from app.models import ContactRequest, User, utcnow
from app.profiles import add_friend, normalize_phone, provision


def mini_home(payload=""):
    config = get_settings()
    path = f"/{config.mini_app_short_name}" if config.mini_app_short_name else ""
    return f"https://t.me/{config.bot_username}{path}?startapp={payload}"


async def start(update_event, context):
    message = update_event.effective_message
    identity = telegram_identity(update_event.effective_user)
    payload = context.args[0] if context.args else ""
    if payload.startswith("contact_"):
        token = payload.removeprefix("contact_")
        action = None
        if TOKEN_PATTERN.fullmatch(token):
            async with Session.begin() as db:
                row = await db.scalar(select(ContactRequest).join(User).where(
                    ContactRequest.token_hash == token_digest(token), User.telegram_user_id == identity.id,
                    ContactRequest.used_at.is_(None), ContactRequest.expires_at > utcnow()))
                if row:
                    action = row.kind
                    request_id = row.id
        if action == "CONTACT":
            button = KeyboardButton("Choose Telegram users", request_users=KeyboardButtonRequestUsers(
                request_id, user_is_bot=False, max_quantity=5))
            await message.reply_text("Choose people to add to your ParFlow Friends list.",
                                     reply_markup=ReplyKeyboardMarkup([[button]], resize_keyboard=True,
                                                                       one_time_keyboard=True))
        elif action == "PHONE":
            button = KeyboardButton("Share and verify my phone number", request_contact=True)
            await message.reply_text("Sharing your own number enables exact phone lookup in ParFlow. You can turn it off in your profile.",
                                     reply_markup=ReplyKeyboardMarkup([[button]], resize_keyboard=True,
                                                                       one_time_keyboard=True))
        else:
            await message.reply_text("This contact request is unavailable. Open Friends to make a new request.")
        return
    async with Session.begin() as db:
        await provision(db, telegram_id=identity.id, name=identity.name, username=identity.username)
    if not re.fullmatch(r"flight_[0-9]+|prop_[0-9a-f]{48}", payload):
        payload = ""
    await message.reply_text("Open ParFlow to set up a flight or see your Friends.",
                             reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open ParFlow", url=mini_home(payload))]]))


async def consume_contact(db, owner, kind, request_id=None):
    now = utcnow()
    query = select(ContactRequest.id).where(ContactRequest.user_id == owner.id, ContactRequest.kind == kind,
                                            ContactRequest.used_at.is_(None), ContactRequest.expires_at > now)
    if request_id is not None:
        query = query.where(ContactRequest.id == request_id)
    else:
        query = query.order_by(ContactRequest.id.desc()).limit(1)
    selected = await db.scalar(query)
    if selected is None:
        return False
    result = await db.execute(update(ContactRequest).where(ContactRequest.id == selected,
                              ContactRequest.used_at.is_(None), ContactRequest.expires_at > now).values(used_at=now))
    return result.rowcount == 1


async def users_shared(update_event, context):
    message = update_event.effective_message
    identity = telegram_identity(update_event.effective_user)
    shared = message.users_shared
    async with Session.begin() as db:
        owner = await db.scalar(select(User).where(User.telegram_user_id == identity.id))
        matched = 0
        if owner and await consume_contact(db, owner, "CONTACT", shared.request_id):
            ids = {user.user_id for user in shared.users} - {identity.id}
            friends = (await db.scalars(select(User).where(User.telegram_user_id.in_(ids), User.is_guest.is_(False)))).all()
            for friend in friends:
                await add_friend(db, owner, friend, "CONTACT_SHARE")
            matched = len(friends)
    await message.reply_text(
        f"{matched} ParFlow profile(s) saved. Reopen Friends to see your list."
        if matched else "No profiles were added. The people selected must open ParFlow first or join as guests.",
        reply_markup=ReplyKeyboardRemove(),
    )


async def own_contact(update_event, context):
    message = update_event.effective_message
    identity = telegram_identity(update_event.effective_user)
    contact = message.contact
    number = normalize_phone(contact.phone_number if contact.phone_number.startswith("+") else "+" + contact.phone_number)
    status = "Use the Verify phone button in ParFlow and share your own Telegram contact."
    if contact.user_id == identity.id and number:
        async with Session.begin() as db:
            owner = await db.scalar(select(User).where(User.telegram_user_id == identity.id))
            if owner and await consume_contact(db, owner, "PHONE"):
                prior = await db.scalar(select(User.id).where(User.phone_number == number, User.id != owner.id))
                if prior is not None:
                    status = "This number is already connected to a ParFlow profile."
                else:
                    from sqlalchemy.exc import IntegrityError
                    try:
                        async with db.begin_nested():
                            owner.phone_number = number
                            owner.phone_verified_at = utcnow()
                            owner.phone_discoverable = True
                            await db.flush()
                        status = "Phone verified. Other ParFlow users can now find you with the exact number."
                    except IntegrityError:
                        status = "This number is already connected to a ParFlow profile."
    await message.reply_text(status, reply_markup=ReplyKeyboardRemove())
