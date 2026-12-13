import logging
from datetime import date

from fastapi import HTTPException
from sqlalchemy import select
from telegram import InlineKeyboardMarkup
from telegram.error import TelegramError
from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, filters

from app import matches
from app.auth import telegram_identity, telegram_player, telegram_role
from app.bets import queue_flight_receipts, settle
from app.bot import friends
from app.bot.notifications import is_private_group, mini_button, refresh_card
from app.config import get_settings
from app.database import Session
from app.linking import redeem_bind, unlink_telegram
from app.models import Course, Flight, Group, MatchDay, User
from app.schemas import MatchInput

logger = logging.getLogger(__name__)


def require_registered_group(chat):
    if not chat or chat.type not in {"group", "supergroup"}:
        matches.fail(400, "Run this command in your golf group")
    if matches.DEMO_CHAT == chat.id:
        matches.fail(400, "Use a Telegram golf group")
    if not get_settings().allows_chat(chat.id):
        matches.fail(404, "ParFlow is configured for a different private group")


async def register(update_event, context):
    chat, user = update_event.effective_chat, update_event.effective_user
    if chat and not get_settings().allows_chat(chat.id):
        return
    try:
        require_registered_group(chat)
        identity = telegram_identity(user)
        args = context.args
        try:
            scheduled = date.fromisoformat(args[0]) if args else matches.today()
        except ValueError:
            matches.fail(400, "Use /register or /register YYYY-MM-DD Match title")
        async with Session.begin() as db:
            group = await db.scalar(select(Group).where(Group.telegram_chat_id == chat.id))
            if not group:
                pending = Group(telegram_chat_id=chat.id, title=chat.title)
                role = await telegram_role(context.bot, pending, identity)
                if role not in {"creator", "administrator"}:
                    matches.fail(403, "Ask a group administrator to set up ParFlow")
                group = await matches.add_group(db, chat.id, chat.title or "Golf group")
            else:
                role = await telegram_role(context.bot, group, identity)
            actor = await telegram_player(db, group, identity, role)
            if not actor.can_organize:
                matches.fail(403, "Only organizers can post a registration card")
            query = select(MatchDay).where(MatchDay.group_id == group.id)
            if args:
                query = query.where(MatchDay.scheduled_date == scheduled)
            else:
                query = query.where(MatchDay.status != "SETTLED")
            match = await db.scalar(query.order_by(MatchDay.id.desc()).limit(1))
            if match is not None and match.status == "SETTLED":
                matches.fail(409, "That date's match is already closed")
            if match is None:
                course = await db.scalar(select(Course).where(Course.group_id.is_(None), Course.name == matches.DEFAULT_COURSE))
                title = (" ".join(args[1:]).strip() or f"{group.title} Golf Day")[:120]
                match = await matches.create_match(db, group.id, MatchInput(title=title, scheduled_date=scheduled,
                                                                             course_id=course.id))
        await refresh_card(context.bot, match.id, create=True)
    except HTTPException as error:
        await update_event.effective_message.reply_text(str(error.detail))


async def rsvp_callback(update_event, context):
    query = update_event.callback_query
    _, match_id, action = query.data.split(":")
    chat = update_event.effective_chat
    try:
        require_registered_group(chat)
        async with Session.begin() as db:
            match = await matches.get_match(db, int(match_id))
            group = await db.get(Group, match.group_id)
            if group.telegram_chat_id != chat.id:
                matches.fail(403, "This card belongs to another group")
            identity = telegram_identity(query.from_user)
            role = await telegram_role(context.bot, group, identity)
            actor = await telegram_player(db, group, identity, role)
            match = await matches.get_match(db, match.id, write=True)
            if action == "LOCK":
                if not actor.can_organize:
                    matches.fail(403, "Only organizers can lock the roster")
                await matches.lock_roster(db, match)
            else:
                await matches.rsvp(db, match, actor, action)
        await query.answer("Roster locked" if action == "LOCK" else "RSVP saved")
        await refresh_card(context.bot, match.id)
    except HTTPException as error:
        await query.answer(str(error.detail), show_alert=True)


async def golf(update_event, context):
    chat = update_event.effective_chat
    if chat and not get_settings().allows_chat(chat.id):
        return
    try:
        require_registered_group(chat)
        async with Session.begin() as db:
            query = select(MatchDay).join(Group).where(Group.telegram_chat_id == chat.id)
            if context.args:
                if not context.args[0].isdigit():
                    matches.fail(400, "Use /golf or /golf MATCH_ID")
                query = query.where(MatchDay.id == int(context.args[0]))
            match = await db.scalar(query.order_by(MatchDay.id.desc()).limit(1))
            if match is None:
                matches.fail(404, "An organizer can open registration with /register")
            markup = InlineKeyboardMarkup([[mini_button(match.id)]])
            text = f"{match.title}\n{match.scheduled_date:%d %b %Y}\n{match.status.title()}"
        await update_event.effective_message.reply_text(text, reply_markup=markup)
    except HTTPException as error:
        await update_event.effective_message.reply_text(str(error.detail))


async def settle_single_flight(bot, chat_id, telegram_user, flight_id):
    if get_settings().pilot_chat_id != chat_id:
        matches.fail(403, "Single-flight receipts require the configured private pilot group")
    try:
        chat = await bot.get_chat(chat_id)
    except TelegramError:
        matches.fail(503, "Telegram group verification is unavailable. Try /settle again shortly.")
    if not is_private_group(chat):
        matches.fail(403, "Single-flight receipts can only be posted to a private group")
    if telegram_user is None:
        matches.fail(403, "Run this command from the organizer’s Telegram account")
    async with Session.begin() as db:
        owned_match = await db.scalar(select(MatchDay.id).join(Flight, Flight.match_day_id == MatchDay.id)
                                      .join(User, User.id == MatchDay.organizer_user_id)
                                      .where(Flight.id == flight_id, User.telegram_user_id == telegram_user.id))
        if owned_match is None:
            matches.fail(404, "Flight not found for this Telegram organizer")
        match = await matches.get_match(db, owned_match, write=True)
        await settle(db, match)
        posted = await queue_flight_receipts(db, match, chat_id)
    status = "Both PNG receipts have already been posted here." if posted == 2 else "PNG receipts are queued for this group."
    return f"{match.title} is settled. {status}"


async def settle_command(update_event, context):
    chat, user = update_event.effective_chat, update_event.effective_user
    if chat and not get_settings().allows_chat(chat.id):
        return
    try:
        require_registered_group(chat)
        if context.args:
            arg = context.args[0]
            identifier = arg.removeprefix("flight_")
            if (len(context.args) != 1 or not identifier.isascii() or not identifier.isdecimal()
                    or len(identifier) > 10 or not 0 < int(identifier) <= 2_147_483_647):
                matches.fail(400, "Use /settle flight_ID for a single flight or /settle [MATCH_ID] for a group match")
            if arg.startswith("flight_"):
                text = await settle_single_flight(context.bot, chat.id, user, int(identifier))
                await update_event.effective_message.reply_text(text)
                return
        async with Session.begin() as db:
            group = await db.scalar(select(Group).where(Group.telegram_chat_id == chat.id))
            if group is None:
                matches.fail(404, "No matches are registered for this group")
            identity = telegram_identity(user)
            role = await telegram_role(context.bot, group, identity)
            actor = await telegram_player(db, group, identity, role)
            if not actor.can_organize:
                matches.fail(403, "Only organizers can settle a match")
            query = select(MatchDay.id).where(MatchDay.group_id == group.id)
            if context.args:
                query = query.where(MatchDay.id == int(identifier))
            else:
                live = await db.scalar(query.where(MatchDay.status == "LIVE").order_by(MatchDay.id.desc()).limit(1))
                query = query.where(MatchDay.id == live) if live else query.where(MatchDay.status == "SETTLED")
            match_id = await db.scalar(query.order_by(MatchDay.id.desc()).limit(1))
            if match_id is None:
                matches.fail(404, "There is no live or settled match to process")
            match = await matches.get_match(db, match_id, write=True)
            await settle(db, match)
        await update_event.effective_message.reply_text(f"{match.title} is settled. Receipts are posted here after delivery.")
    except HTTPException as error:
        await update_event.effective_message.reply_text(str(error.detail))


async def bind(update_event, context):
    message = update_event.effective_message
    if len(context.args) != 1:
        await message.reply_text("Send /bind followed by your ParFlow URL or raw token.")
        return
    try:
        async with Session.begin() as db:
            await redeem_bind(db, context.args[0], telegram_identity(update_event.effective_user), context.bot)
        await message.reply_text("Your ParFlow profile is linked.")
    except HTTPException as error:
        await message.reply_text(str(error.detail))


async def unbind(update_event, context):
    async with Session.begin() as db:
        await unlink_telegram(db, update_event.effective_user.id)
    await update_event.effective_message.reply_text("Your ParFlow profile link has been removed.")


async def report_error(update_event, context):
    logger.error("Telegram handler failed (%s)", type(context.error).__name__)


def add_handlers(bot_app):
    bot_app.add_handler(CommandHandler("start", friends.start, filters=filters.ChatType.PRIVATE))
    bot_app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.StatusUpdate.USERS_SHARED, friends.users_shared))
    bot_app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.CONTACT, friends.own_contact))
    bot_app.add_handler(CommandHandler("register", register))
    bot_app.add_handler(CommandHandler("golf", golf))
    bot_app.add_handler(CommandHandler("settle", settle_command))
    bot_app.add_handler(CommandHandler("bind", bind, filters=filters.ChatType.PRIVATE))
    bot_app.add_handler(CommandHandler("unbind", unbind, filters=filters.ChatType.PRIVATE))
    bot_app.add_handler(CallbackQueryHandler(rsvp_callback, pattern=r"^r:[0-9]+:(PLAYING|MAYBE|OUT|LOCK)$"))
    bot_app.add_error_handler(report_error)
