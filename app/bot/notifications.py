import asyncio
import logging

from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, TelegramError

from app.config import get_settings
from app.database import Session
from app.matches import flight_sizes, ratings, roster
from app.models import Group, MatchDay

logger = logging.getLogger(__name__)
card_updates = asyncio.Lock()
TIERS = {"GOOD": "Good", "MEDIUM": "Med", "BEGINNER": "Beg", "UNRATED": "<5 Rds"}


def is_private_group(chat):
    return (chat.type in {"group", "supergroup"} and not getattr(chat, "username", None)
            and not getattr(chat, "active_usernames", ()))


def mini_app_url(match_id, *, guest=False, prop_id=None):
    settings = get_settings()
    path = f"/{settings.mini_app_short_name}" if settings.mini_app_short_name else ""
    suffix = "_guest" if guest else f"_prop_{prop_id}" if prop_id is not None else ""
    return f"https://t.me/{settings.bot_username}{path}?startapp=match_{match_id}{suffix}"


def mini_button(match_id):
    return InlineKeyboardButton("🏌️ Open ParFlow", url=mini_app_url(match_id))


async def card_content(db, match, group):
    people = await roster(db, match)
    ranked = await ratings(db, group, [player.id for _, player in people])
    playing = [p for r, p in people if r.status == "PLAYING"]
    maybe = [p for r, p in people if r.status == "MAYBE"]
    out = [p for r, p in people if r.status == "OUT"]
    split = flight_sizes(len(playing))
    lines = [match.title, match.scheduled_date.strftime("%d %b %Y"),
             f"{len(playing)} playing · {len(maybe)} maybe · {len(out)} out"]
    for label, players in (("Playing", playing), ("Maybe", maybe), ("Out", out)):
        if players:
            names = [f"{p.display_name[:45]} [{TIERS[ranked[p.id]['tier']]}]" for p in players[:18]]
            if len(players) > len(names):
                names.append(f"+{len(players) - len(names)} more")
            lines.append(f"{label} · " + ", ".join(names))
    if split:
        lines.append("Suggested split · " + " + ".join(map(str, split)))
    buttons = []
    if match.is_roster_locked:
        lines.append("Roster locked")
    else:
        buttons.extend([
            [InlineKeyboardButton(label, callback_data=f"r:{match.id}:{action}")
             for label, action in (("✅ I'm Playing", "PLAYING"), ("🤔 Maybe", "MAYBE"), ("❌ Out Today", "OUT"))],
            [InlineKeyboardButton("➕ Add Guest", url=mini_app_url(match.id, guest=True)),
             InlineKeyboardButton("🔒 Lock Roster", callback_data=f"r:{match.id}:LOCK")],
        ])
    buttons.append([mini_button(match.id)])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


async def refresh_card(bot, match_id, *, create=False):
    async with card_updates:
        try:
            async with Session.begin() as db:
                match = await db.get(MatchDay, match_id)
                if not match or (not match.registration_message_id and not create):
                    return
                group = await db.scalar(select(Group).where(Group.id == match.group_id))
                text, buttons = await card_content(db, match, group)
                if match.registration_message_id:
                    try:
                        await bot.edit_message_text(text=text, chat_id=group.telegram_chat_id,
                                                    message_id=match.registration_message_id, reply_markup=buttons)
                        return
                    except BadRequest as error:
                        if "message is not modified" in str(error).lower():
                            return
                        if not create or "message to edit not found" not in str(error).lower():
                            raise
                message = await bot.send_message(chat_id=group.telegram_chat_id, text=text, reply_markup=buttons)
                match.registration_message_id = message.message_id
        except TelegramError:
            logger.warning("Could not refresh RSVP card for match %s", match_id)
            if create:
                raise
