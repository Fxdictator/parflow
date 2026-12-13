from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.routes_flight import flight_context
from app.database import get_db
from app.flight_setup import mutual_candidates, roster_rows
from app.matches import fail
from app.models import User
from app.profiles import (
    add_friend, create_contact_request, forget_phone, friends_for, normalize_phone, remove_friend,
    request_user, user_stats, user_view,
)
from app.schemas import Name

router = APIRouter(prefix="/api/v1")
DB = Depends(get_db, scope="function")


class ProfileInput(BaseModel):
    display_name: Name


class FriendInput(BaseModel):
    via: Literal["PHONE", "TELEGRAM_ID"]
    value: str = Field(min_length=1, max_length=48)


class ContactInput(BaseModel):
    kind: Literal["PHONE", "CONTACT"]


@router.get("/profile")
async def profile(request: Request, db=DB):
    user = await request_user(request, db)
    stats = await user_stats(db, [user.id])
    return {**user_view(user, stats[user.id]), "telegram_id": str(user.telegram_user_id) if user.telegram_user_id else None,
            "phone_discoverable": user.phone_discoverable, "phone_verified": user.phone_verified_at is not None}


@router.patch("/profile")
async def edit_profile(request: Request, data: ProfileInput, db=DB):
    user = await request_user(request, db, write=True)
    user.display_name = data.display_name
    return {"name": user.display_name}


@router.delete("/profile/phone-discovery")
async def disable_phone_lookup(request: Request, db=DB):
    user = await request_user(request, db, write=True)
    await forget_phone(db, user)
    return {"phone_discoverable": False}


@router.get("/friends")
async def list_friends(request: Request, db=DB):
    actor = await request_user(request, db)
    friends = await friends_for(db, actor.id)
    stats = await user_stats(db, [friend.id for friend in friends])
    return [user_view(friend, stats[friend.id]) for friend in friends]


@router.post("/friends", status_code=201)
async def find_friend(request: Request, data: FriendInput, db=DB):
    actor = await request_user(request, db, write=True)
    if data.via == "PHONE":
        number = normalize_phone(data.value)
        if not number:
            fail(422, "Enter a number with its international country code")
        conditions = (User.phone_number == number, User.phone_verified_at.is_not(None), User.phone_discoverable.is_(True))
    else:
        value = data.value.strip()
        if not value.isascii() or not value.isdecimal() or not 0 < int(value) < 2**52:
            fail(422, "Enter a valid Telegram user ID")
        conditions = (User.telegram_user_id == int(value),)
    friend = await db.scalar(select(User).where(User.is_guest.is_(False), *conditions))
    if not friend:
        fail(404, "ParFlow user not found")
    await add_friend(db, actor, friend, data.via)
    return user_view(friend, (await user_stats(db, [friend.id]))[friend.id])


@router.delete("/friends/{friend_id}")
async def delete_friend(request: Request, friend_id: int, db=DB):
    actor = await request_user(request, db, write=True)
    await remove_friend(db, actor.id, friend_id)
    return {"ok": True}


@router.post("/friends/contact-request", status_code=201)
async def contact_link(request: Request, data: ContactInput, db=DB):
    actor = await request_user(request, db, write=True)
    return {"url": await create_contact_request(db, actor, data.kind)}


@router.post("/flights/{flight_id}/friends/{friend_id}", status_code=201)
async def connect_playing_partner(request: Request, flight_id: int, friend_id: int, db=DB):
    match, flight, actor = await flight_context(request, db, flight_id, write=True)
    roster = {user.id: user for _, _, user in await roster_rows(db, flight)}
    if friend_id not in await mutual_candidates(db, match, set(roster), actor.id):
        fail(404, "This player cannot be added through this flight")
    await add_friend(db, actor, roster[friend_id], "MUTUAL_FLIGHT")
    return {"ok": True}
