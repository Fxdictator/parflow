"""Token-scoped access for a buyer who does not belong to a flight roster."""
import re

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.bet_schemas import DecisionInput, EntryInput
from app import betting_engine as engine
from app.bets import RoundBets, entry_rules, prop_rules, timestamp
from app.database import get_db
from app.flight_setup import workspace_player
from app.matches import fail, get_match
from app.models import Group, Player, PropBet, PropShare, utcnow
from app.profiles import request_user

router = APIRouter(prefix="/api/v1/shared-props")
DB = Depends(get_db, scope="function")


async def shared_context(request, db, token, *, write=False):
    if not re.fullmatch(r"[0-9a-f]{48}", token):
        fail(404, "Shared prop not found")
    viewer = await request_user(request, db, write=write)
    if viewer.telegram_user_id is None:
        fail(403, "Connect your Telegram account to open this prop")
    ids = (await db.execute(select(PropBet.id, PropBet.match_day_id).join(PropShare)
                             .where(PropShare.token == token))).one_or_none()
    if ids is None:
        fail(404, "Shared prop not found")
    match = await get_match(db, ids.match_day_id, write=write)
    if match.organizer_user_id is None:
        fail(404, "Shared prop not found")
    state = await RoundBets.load(db, match)
    return state, state.prop(ids.id), viewer


async def buyer_actor(state, viewer, prop, *, create=False):
    db = state.db
    profiles = {row.id: row for row in await db.scalars(select(Player).where(
        Player.user_id == viewer.id, Player.group_id == state.match.group_id))}
    for entry in state.entries[prop.id]:
        if entry.buyer_player_id in profiles:
            return profiles[entry.buyer_player_id]
    if profiles:
        return next((player for player in profiles.values() if player.id in state.members[prop.flight_id]),
                    profiles[min(profiles)])
    if create:
        group = await db.get(Group, state.match.group_id)
        return await workspace_player(db, group, viewer)
    return None


@router.get("/{token}")
async def read_shared(request: Request, token: str, db=DB):
    state, prop, viewer = await shared_context(request, db, token)
    actor = await buyer_actor(state, viewer, prop)
    seller = await db.get(Player, prop.seller_player_id)
    actor_id = actor.id if actor else 0
    people = {seller.id: seller}
    if actor:
        people[actor.id] = actor
    view = state.prop_view(prop, actor_id, people, seller_access=False)
    fields = ("seller", "tier", "target", "comparison", "start", "end", "birdie_twice", "odds", "closes_at",
              "open", "earned", "ceiling", "remaining_cap", "amendment")
    result = {key: view[key] for key in fields}
    if view["entries"]:
        result["entry"] = {key: value for key, value in view["entries"][0].items()
                           if key not in {"id", "buyer_id", "buyer"}}
    else:
        result["entry"] = None
        result["amendment"] = None
    result["can_counter"] = prop.parent_prop_bet_id is None
    result["is_seller"] = seller.user_id == viewer.id
    result["server_time"] = timestamp(utcnow())
    result["settled"] = state.match.status == "SETTLED"
    if result["settled"] and result["entry"] and result["entry"]["status"] == "ACCEPTED":
        own_entry = next(row for row in state.entries[prop.id] if row.buyer_player_id == actor_id)
        rule = entry_rules(own_entry, state.amendments.get(prop.id))
        result["entry"]["net"] = str(-engine.prop_net(prop_rules(prop), rule, state.holes, state.scores))
    return result


@router.post("/{token}/entries", status_code=201)
async def buy_shared(request: Request, token: str, data: EntryInput, db=DB):
    state, prop, viewer = await shared_context(request, db, token, write=True)
    state.check_prop_window(prop)
    actor = await buyer_actor(state, viewer, prop, create=True)
    await state.buy(prop.id, actor, data)
    return {"ok": True}


@router.post("/{token}/amendment/decision")
async def decide_shared(request: Request, token: str, data: DecisionInput, db=DB):
    state, prop, viewer = await shared_context(request, db, token, write=True)
    actor = await buyer_actor(state, viewer, prop)
    if actor is None:
        fail(403, "Only an accepted buyer can decide their amendment")
    await state.decide_amendment(prop.id, actor, data.accept)
    return {"ok": True}
