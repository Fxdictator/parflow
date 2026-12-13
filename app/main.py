import asyncio
import hmac
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from telegram import Update
from telegram.ext import Application

from app.api import routes_bets, routes_bind, routes_flight, routes_friends, routes_match, routes_scores, routes_shared_props
from app.bot.delivery import run_delivery
from app.bot.handlers import add_handlers
from app.config import get_settings
from app.database import Session, engine
from app.pilot import validate_configuration, verify_database

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


@asynccontextmanager
async def lifespan(app):
    settings = get_settings()
    telegram = delivery = None
    app.state.telegram_app = None
    app.state.telegram_bot = None
    try:
        if settings.pilot_chat_id:
            validate_configuration(settings)
            await verify_database(engine, settings.pilot_chat_id)
        if settings.bot_mode != "disabled":
            telegram = Application.builder().token(settings.bot_token.get_secret_value()).build()
            add_handlers(telegram)
            await telegram.initialize()
            app.state.telegram_app = telegram
            app.state.telegram_bot = telegram.bot
            await telegram.start()
            if settings.bot_mode == "polling":
                await telegram.updater.start_polling(allowed_updates=["message", "callback_query"])
            else:
                await telegram.bot.set_webhook(
                    f"{settings.public_url}/api/v1/telegram/webhook",
                    secret_token=settings.webhook_secret.get_secret_value(),
                    allowed_updates=["message", "callback_query"],
                )
            delivery = asyncio.create_task(run_delivery(telegram.bot))
        yield
    finally:
        if delivery:
            delivery.cancel()
            with suppress(asyncio.CancelledError):
                await delivery
        if telegram and telegram.updater and telegram.updater.running:
            await telegram.updater.stop()
        if telegram and telegram.running:
            await telegram.stop()
        if telegram:
            await telegram.shutdown()
        await engine.dispose()


app = FastAPI(title="ParFlow", lifespan=lifespan)
app.state.telegram_bot = None
app.state.telegram_app = None
app.include_router(routes_match.router)
app.include_router(routes_scores.router)
app.include_router(routes_bind.router)
app.include_router(routes_bets.router)
app.include_router(routes_flight.router)
app.include_router(routes_friends.router)
app.include_router(routes_shared_props.router)
app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@app.middleware("http")
async def private_api(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/logo.png", include_in_schema=False)
async def logo():
    return FileResponse(ROOT / "ParFlow Logo.png")


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@app.post("/api/v1/telegram/webhook", include_in_schema=False)
async def webhook(request: Request):
    settings = get_settings()
    telegram = request.app.state.telegram_app
    if telegram is None or settings.bot_mode != "webhook":
        return Response(status_code=404)
    supplied = request.headers.get("x-telegram-bot-api-secret-token", "").encode()
    if not hmac.compare_digest(supplied, settings.webhook_secret.get_secret_value().encode()):
        return Response(status_code=403)
    update = Update.de_json(await request.json(), telegram.bot)
    await telegram.update_queue.put(update)
    return Response(status_code=204)
