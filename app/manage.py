"""Operator commands for the private pilot."""
import argparse
import asyncio

from sqlalchemy import select

from app.database import Session, engine
from app.models import Account, Group, Player


async def grant_web_organizer(chat_id, email, name):
    async with Session.begin() as db:
        group = await db.scalar(select(Group).where(Group.telegram_chat_id == chat_id))
        account = await db.scalar(select(Account).where(Account.email == email.strip().lower()))
        if not group or not account:
            raise SystemExit("The group must run /register and the web organizer must sign in first.")
        player = await db.scalar(select(Player).where(Player.group_id == group.id, Player.account_id == account.id))
        if player is None:
            player = Player(group_id=group.id, account_id=account.id, display_name=name[:128])
            db.add(player)
        player.is_organizer = True
    print("Web organizer access granted.")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant-web-organizer")
    grant.add_argument("chat_id", type=int)
    grant.add_argument("email")
    grant.add_argument("name")
    args = parser.parse_args()

    async def run():
        try:
            await grant_web_organizer(args.chat_id, args.email, args.name)
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
