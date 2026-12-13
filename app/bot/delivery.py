import asyncio
import logging
from datetime import timedelta

from sqlalchemy import or_, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import RetryAfter

from app.bets import RECEIPT_EVENTS, RoundBets, public_receipt_result
from app.bot.notifications import is_private_group, mini_app_url
from app.config import get_settings
from app.database import Session
from app.models import Group, MatchDay, MatchNotification, Settlement, utcnow
from app.receipt_generator import scorecard_png, settlement_png

logger = logging.getLogger(__name__)


def comparator(value):
    return "≥" if value == "AT_LEAST" else ">"


async def send_record(db, bot, row):
    match = await db.get(MatchDay, row.match_day_id)
    payload = row.payload
    personal = match.organizer_user_id is not None
    settings = get_settings()
    if personal:
        chat_id = settings.pilot_chat_id
        if not chat_id or payload.get("telegram_chat_id") != str(chat_id) or row.event not in RECEIPT_EVENTS:
            raise ValueError("Single-flight notification has no authorized destination")
        if not is_private_group(await bot.get_chat(chat_id)):
            raise ValueError("Single-flight receipts require a private group")
    else:
        group = await db.get(Group, match.group_id)
        chat_id = group.telegram_chat_id
    if row.event.startswith("prop:"):
        state = await RoundBets.load(db, match)
        prop = state.prop(payload["prop_id"])
        if state.closed(prop.flight_id, prop.start_hole, prop.closes_at):
            return
        label = "Remaining-holes prop" if prop.parent_prop_bet_id else "New group prop"
        text = (f"{label} · {payload['seller']}\n"
                f"{payload['tier'].title()} {comparator(payload['comparison'])} {payload['target']} · "
                f"Holes {payload['start']}–{payload['end']} · {payload['odds']}×")
        url = mini_app_url(match.id, prop_id=payload["prop_id"])
        await bot.send_message(chat_id=chat_id, text=text,
                               reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("💰 Buy Action", url=url)]]))
    elif row.event == "turn":
        lines = [f"{match.title} · Through hole 9"]
        lines.extend(f"{i}. {name} · {gross}" for i, (name, gross) in enumerate(payload["scores"][:18], 1))
        if payload["props"]:
            lines.append("\nProp progress · posted scoring rules")
            lines.extend(f"{name} · {tier.title()} {earned} · target {comparator(comparison)} {target}"
                         for name, tier, earned, target, comparison in payload["props"][:12])
        await bot.send_message(chat_id=chat_id, text="\n".join(lines)[:4096])
    else:
        record = await db.get(Settlement, match.id)
        renderer = scorecard_png if row.event == "scorecard" else settlement_png
        result = await public_receipt_result(db, match, record, row.event)
        label = "Official 18-hole stroke scorecard" if row.event == "scorecard" else "Master net settlement · MMK"
        caption = f"{match.title} · {label}"
        with await asyncio.to_thread(renderer, result, settings.receipt_font_path) as image:
            if personal:
                await bot.send_document(chat_id=chat_id, document=image, caption=caption)
            else:
                await bot.send_photo(chat_id=chat_id, photo=image, caption=caption)


async def deliver_pending(bot):
    async with Session() as db:
        group_delivery = MatchDay.organizer_user_id.is_(None) & (Group.telegram_chat_id < 0)
        chat_id = get_settings().pilot_chat_id
        if chat_id:
            group_delivery = or_(group_delivery & (Group.telegram_chat_id == chat_id),
                                 MatchDay.organizer_user_id.is_not(None)
                                 & MatchNotification.event.in_(RECEIPT_EVENTS)
                                 & (MatchNotification.payload["telegram_chat_id"].as_string() == str(chat_id)))
        query = select(MatchNotification.id).join(MatchDay).join(Group).where(
            MatchNotification.delivered_at.is_(None), MatchNotification.next_attempt_at <= utcnow(), group_delivery)
        pending = (await db.scalars(query.order_by(MatchNotification.id).limit(20))).all()
    for id_ in pending:
        async with Session.begin() as db:
            row = await db.get(MatchNotification, id_, with_for_update=True)
            if row is None or row.delivered_at:
                continue
            try:
                await send_record(db, bot, row)
            except Exception as error:
                row.attempts += 1
                delay = min(120, 2 ** min(row.attempts, 7))
                if isinstance(error, RetryAfter):
                    retry_after = error.retry_after
                    delay = max(delay, retry_after.total_seconds() if isinstance(retry_after, timedelta) else retry_after)
                row.next_attempt_at = utcnow() + timedelta(seconds=delay)
                logger.warning("Could not deliver %s for match %s (%s)", row.event, row.match_day_id, type(error).__name__)
            else:
                row.delivered_at = utcnow()


async def run_delivery(bot):
    while True:
        try:
            await deliver_pending(bot)
        except Exception as error:
            logger.error("Match notification processing failed (%s)", type(error).__name__)
        await asyncio.sleep(3)
