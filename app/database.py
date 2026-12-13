from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import get_settings


def make_engine(dsn):
    options = {"isolation_level": "READ COMMITTED"} if dsn.startswith("mysql") else {}
    engine = create_async_engine(dsn, pool_pre_ping=True, **options)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def enable_foreign_keys(connection, _):
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.close()
    return engine


engine = make_engine(get_settings().database_dsn)
Session = async_sessionmaker(engine, expire_on_commit=False)


async def get_db():
    async with Session.begin() as db:
        yield db
