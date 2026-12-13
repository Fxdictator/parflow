"""Read-only setup checks for the private Telegram pilot."""
import argparse
import asyncio
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import select
from telegram import Bot
from telegram.error import TelegramError

from app.bot.notifications import is_private_group
from app.config import Settings
from app.models import Group

ROOT = Path(__file__).resolve().parent.parent
PREVIEW_FILES = ("index.html", "sw.js", "assets/app.js", "assets/betting-ui.js",
                 "assets/flight-ui.js", "assets/scorecard-ui.js", "assets/alpine.min.js", "assets/parflow.css")


class PilotError(Exception):
    pass


def validate_configuration(settings):
    if settings.app_env != "production" or settings.dev_auth_bypass:
        raise PilotError("Set APP_ENV=production and DEV_AUTH_BYPASS=false.")
    if settings.pilot_chat_id >= -1:
        raise PilotError("Set PILOT_CHAT_ID to the intended private Telegram group’s numeric ID.")
    parsed = urlsplit(settings.public_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.hostname.endswith(".invalid")
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise PilotError("Set PUBLIC_URL to the real HTTPS origin at the root of the site.")
    if settings.bot_mode == "disabled":
        raise PilotError("Set BOT_MODE=polling or BOT_MODE=webhook.")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", settings.bot_username):
        raise PilotError("Set BOT_USERNAME to the BotFather username without @.")
    missing = [path for path in PREVIEW_FILES if not (ROOT / "static" / path).is_file()]
    if missing or not (ROOT / "ParFlow Logo.png").is_file():
        raise PilotError("The frontend assets or ParFlow logo are missing from this release.")
    if settings.receipt_font_path:
        from PIL import ImageFont
        try:
            ImageFont.truetype(settings.receipt_font_path, 22)
        except OSError:
            raise PilotError("Pillow cannot open RECEIPT_FONT_PATH on this host.") from None


async def verify_database(engine, chat_id):
    if chat_id >= -1:
        raise PilotError("Replace the pilot chat placeholder with the private group’s numeric ID.")
    migration = Config(str(ROOT / "alembic.ini"))
    expected = set(ScriptDirectory.from_config(migration).get_heads())
    async with engine.connect() as connection:
        current = await connection.run_sync(lambda conn: set(MigrationContext.configure(conn).get_current_heads()))
        if current != expected:
            raise PilotError("Apply the database migrations with uv run alembic upgrade head.")
        outside_group = await connection.scalar(select(Group.id).where(Group.telegram_chat_id < 0, Group.telegram_chat_id != chat_id).limit(1))
        if outside_group is not None:
            raise PilotError("Use a dedicated pilot database that contains only the configured Telegram group.")


async def verify_telegram(bot, settings):
    info = await bot.get_me()
    if str(info.username).casefold() != settings.bot_username.casefold():
        raise PilotError("The configured bot token belongs to a different BOT_USERNAME.")
    chat = await bot.get_chat(settings.pilot_chat_id)
    if not is_private_group(chat):
        raise PilotError("The configured chat must be a private Telegram group.")
    member = await bot.get_chat_member(chat.id, info.id)
    if member.status not in {"administrator", "creator"}:
        raise PilotError("Add the bot as an administrator in the private group.")
    webhook = await bot.get_webhook_info()
    expected = f"{settings.public_url}/api/v1/telegram/webhook" if settings.bot_mode == "webhook" else ""
    if webhook.url != expected:
        raise PilotError("Telegram’s webhook does not match BOT_MODE and PUBLIC_URL. Verify the running service.")


async def verify_public_url(settings):
    async with httpx.AsyncClient(base_url=settings.public_url, timeout=10) as client:
        health, app, demo = await asyncio.gather(
            client.get("/health"), client.get("/"), client.get("/api/v1/demo"),
        )
        if health.status_code != 200 or health.json() != {"status": "ok"}:
            raise PilotError("The public /health endpoint did not return the ParFlow health response.")
        if app.status_code != 200 or "/assets/betting-ui.js" not in app.text:
            raise PilotError("The public homepage did not serve the ParFlow Mini App.")
        if demo.status_code != 404:
            raise PilotError("The public development demo endpoint should return HTTP 404.")


async def discover_groups(settings):
    token = settings.bot_token.get_secret_value()
    if not token or not settings.bot_username:
        raise PilotError("Set BOT_TOKEN and BOT_USERNAME before discovering the chat ID.")
    async with Bot(token) as bot:
        if (await bot.get_webhook_info()).url:
            raise PilotError("Discovery requires the bot process stopped and Telegram polling mode.")
        expected = f"/pilot_id@{settings.bot_username}".casefold()
        chats = {chat.id for event in await bot.get_updates(limit=100, timeout=0)
                 if (chat := event.effective_chat) and chat.type in {"group", "supergroup"}
                 and event.message and (event.message.text or "").strip().casefold() == expected}
    if not chats:
        raise PilotError(f"With the bot process stopped, send {expected} in the private group and run this command again.")
    for chat_id in sorted(chats):
        print(f"PILOT_CHAT_ID={chat_id}")


async def check_pilot(settings, remote):
    validate_configuration(settings)
    from app.database import engine
    try:
        await verify_database(engine, settings.pilot_chat_id)
    finally:
        await engine.dispose()
    print("Local pilot configuration, assets, database scope and migrations passed.")
    if remote:
        await verify_public_url(settings)
        async with Bot(settings.bot_token.get_secret_value()) as bot:
            await verify_telegram(bot, settings)
        print("HTTPS endpoint, bot identity, private group membership and update mode passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    check = subcommands.add_parser("check", help="Verify pilot settings and the migrated database")
    check.add_argument("--remote", action="store_true", help="Also verify the HTTPS deployment and Telegram via read-only calls")
    subcommands.add_parser("discover", help="Find the ID of the chat where you sent the addressed /pilot_id command")
    args = parser.parse_args()
    try:
        settings = Settings()
        if args.command == "discover":
            asyncio.run(discover_groups(settings))
        else:
            asyncio.run(check_pilot(settings, args.remote))
    except ValidationError as error:
        parser.exit(1, f"Invalid environment settings:\n{error}\n")
    except PilotError as error:
        parser.exit(1, f"Pilot check failed. {error}\n")
    except TelegramError as error:
        parser.exit(1, f"Telegram check failed ({type(error).__name__}). Verify the bot token, group ID and bot access.\n")
    except (httpx.HTTPError, ValueError):
        parser.exit(1, "Could not verify the public HTTPS endpoint or parse its response.\n")
    except Exception as error:
        parser.exit(1, f"Could not verify the pilot ({type(error).__name__}). Check the database connection and reachability.\n")


if __name__ == "__main__":
    main()
