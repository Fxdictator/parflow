import asyncio
import base64
import hashlib
import re
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update

from app.api.routes_match import group_actor
from app.auth import (COOKIE, check_origin, issue_cookie_token, random_token, read_cookie_token,
                      session_account, set_session, token_digest)
from app.config import get_settings
from app.database import get_db
from app.linking import TOKEN_PATTERN, create_bind_token, unlink_account
from app.matches import fail
from app.models import Account, Group, MagicToken, MatchDay, Player, utcnow

router = APIRouter(prefix="/api/v1")
OIDC = "https://oauth.telegram.org"
OIDC_COOKIE = "parflow_oauth"
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


class EmailInput(BaseModel):
    email: str


class TokenInput(BaseModel):
    token: str


def require_account(request):
    account_id = session_account(request)
    if account_id is None:
        fail(401, "Sign in on the web first")
    return account_id


@router.get("/auth/options")
async def options():
    settings = get_settings()
    return {"telegram": bool(settings.telegram_client_id and settings.telegram_client_secret),
            "email": bool(settings.smtp_host and settings.smtp_from)}


@router.get("/auth/me")
async def me(request: Request, db=Depends(get_db, scope="function")):
    account_id = session_account(request)
    account = await db.get(Account, account_id) if account_id else None
    if not account:
        return {"account": None, "matches": []}
    filters = [Player.account_id == account.id]
    if account.telegram_login_id:
        filters.append(Player.telegram_user_id == account.telegram_login_id)
    matches = (select(MatchDay.id, MatchDay.title, Group.title).join(Group)
               .join(Player, Player.group_id == Group.id).where(or_(*filters), Group.telegram_chat_id < 0))
    pilot_chat_id = get_settings().pilot_chat_id
    if pilot_chat_id:
        matches = matches.where(Group.telegram_chat_id == pilot_chat_id)
    rows = (await db.execute(matches.distinct().order_by(MatchDay.id.desc()).limit(30))).all()
    linked_player = await db.scalar(select(Player.id).where(Player.account_id == account.id,
                                    Player.telegram_user_id.is_not(None)).limit(1))
    return {"account": {"email": account.email, "telegram_linked": bool(account.linked_telegram_id or linked_player)},
            "matches": [{"id": id_, "title": title, "group": group} for id_, title, group in rows]}


@router.post("/auth/logout")
async def logout(request: Request):
    check_origin(request)
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


@router.get("/auth/telegram")
async def telegram_login():
    settings = get_settings()
    if not settings.telegram_client_id or not settings.telegram_client_secret:
        fail(503, "Telegram web sign-in is unavailable")
    state, verifier = random_token(), random_token()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    response = RedirectResponse(f"{OIDC}/auth?" + urlencode({
        "client_id": settings.telegram_client_id, "redirect_uri": f"{settings.public_url}/api/v1/auth/telegram/callback",
        "response_type": "code", "scope": "openid profile", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    }))
    response.set_cookie(OIDC_COOKIE, issue_cookie_token("oauth", {"state": state, "verifier": verifier}, 600),
                        httponly=True, secure=settings.public_url.startswith("https://"), samesite="lax", max_age=600)
    return response


@router.get("/auth/telegram/callback")
async def telegram_callback(request: Request, code: str, state: str, db=Depends(get_db, scope="function")):
    settings = get_settings()
    flow = read_cookie_token(request.cookies.get(OIDC_COOKIE, ""), "oauth")
    if not flow or flow["state"] != state:
        fail(401, "Telegram web sign-in expired. Start again.")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            tokens = await client.post(f"{OIDC}/token", auth=(settings.telegram_client_id, settings.telegram_client_secret),
                                       data={"grant_type": "authorization_code", "code": code,
                                             "redirect_uri": f"{settings.public_url}/api/v1/auth/telegram/callback",
                                             "code_verifier": flow["verifier"]})
            tokens.raise_for_status()
            token = tokens.json()["id_token"]
            keys = await client.get(f"{OIDC}/.well-known/jwks.json")
            keys.raise_for_status()
        kid = jwt.get_unverified_header(token)["kid"]
        key = next(k for k in jwt.PyJWKSet.from_dict(keys.json()).keys if k.key_id == kid)
        claims = jwt.decode(token, key.key, algorithms=["RS256", "ES256", "EdDSA"],
                            audience=settings.telegram_client_id, issuer=OIDC,
                            options={"require": ["exp", "iat", "sub", "id"]})
        user_id = int(claims["id"])
        subject = str(claims["sub"])
    except (httpx.HTTPError, jwt.PyJWTError, ValueError, TypeError, KeyError, StopIteration):
        fail(401, "Telegram web sign-in could not be verified")
    account = await db.scalar(select(Account).where(Account.telegram_subject == subject))
    if account is None:
        account = await db.scalar(select(Account).where(Account.linked_telegram_id == user_id))
        if account is None:
            account = Account()
            db.add(account)
        account.telegram_subject = subject
        account.telegram_login_id = user_id
        await db.flush()
    response = set_session(RedirectResponse("/", status_code=303), account.id)
    response.delete_cookie(OIDC_COOKIE)
    return response


def send_login_email(email, link, settings):
    message = EmailMessage()
    message["From"], message["To"] = settings.smtp_from, email
    message["Subject"] = "Your ParFlow sign-in link"
    message.set_content(f"Open this link to sign in to ParFlow. It expires in 15 minutes.\n\n{link}\n")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
        server.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        server.send_message(message)


@router.post("/auth/magic")
async def request_magic(request: Request, data: EmailInput, db=Depends(get_db, scope="function")):
    check_origin(request)
    settings = get_settings()
    if not settings.smtp_host or not settings.smtp_from:
        fail(503, "Email sign-in is unavailable")
    email = data.email.strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        fail(422, "Enter a valid email address")
    now = utcnow()
    recent = await db.scalar(select(func.count()).select_from(MagicToken).where(
        MagicToken.email == email, MagicToken.expires_at > now + timedelta(minutes=14)))
    if recent:
        fail(429, "Wait a minute before requesting another email")
    token = random_token()
    db.add(MagicToken(digest=token_digest(token), email=email, expires_at=now + timedelta(minutes=15)))
    try:
        await asyncio.to_thread(send_login_email, email, f"{settings.public_url}/#sign-in={token}", settings)
    except (OSError, smtplib.SMTPException):
        fail(503, "Sign-in email could not be delivered")
    return {"ok": True}


@router.post("/auth/magic/consume")
async def consume_magic(request: Request, data: TokenInput, db=Depends(get_db, scope="function")):
    check_origin(request)
    if not TOKEN_PATTERN.fullmatch(data.token):
        fail(400, "This sign-in link is invalid or expired")
    digest, now = token_digest(data.token), utcnow()
    result = await db.execute(update(MagicToken).where(MagicToken.digest == digest, MagicToken.used_at.is_(None),
                              MagicToken.expires_at > now).values(used_at=now))
    if result.rowcount != 1:
        fail(400, "This sign-in link is invalid or expired")
    entry = await db.get(MagicToken, digest)
    account = await db.scalar(select(Account).where(Account.email == entry.email))
    if account is None:
        account = Account(email=entry.email)
        db.add(account)
        await db.flush()
    return set_session(JSONResponse({"ok": True}), account.id)


@router.post("/account/bind")
async def bind_account(request: Request, db=Depends(get_db, scope="function")):
    check_origin(request)
    account_id = require_account(request)
    return JSONResponse({"url": await create_bind_token(db, account_id=account_id)},
                        headers={"Cache-Control": "no-store"})


@router.post("/account/unlink")
async def unlink(request: Request, db=Depends(get_db, scope="function")):
    check_origin(request)
    account = await db.get(Account, require_account(request))
    if not account:
        fail(401, "Sign in again")
    await unlink_account(db, account)
    return {"ok": True}


@router.post("/groups/{group_id}/guests/{player_id}/bind")
async def bind_guest(request: Request, group_id: int, player_id: int, db=Depends(get_db, scope="function")):
    await group_actor(request, db, group_id, organizer=True, write=True)
    guest = await db.get(Player, player_id)
    if not guest or guest.group_id != group_id or not guest.is_guest:
        fail(404, "Unclaimed guest not found")
    return JSONResponse({"url": await create_bind_token(db, player_id=guest.id)},
                        headers={"Cache-Control": "no-store"})


@router.get("/client/{bind_token}", response_class=HTMLResponse)
async def bind_instructions(bind_token: str):
    if not TOKEN_PATTERN.fullmatch(bind_token):
        fail(404, "Bind link not found")
    return HTMLResponse(
        '<meta charset="utf-8"><title>Link ParFlow</title><h1>Link ParFlow</h1>'
        '<p>Copy this URL and send it after <code>/bind</code> in your private chat with the ParFlow bot.</p>',
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
