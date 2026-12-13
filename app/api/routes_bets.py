from asyncio import to_thread
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response

from app.api.routes_match import match_actor
from app.bet_schemas import AmendmentInput, DecisionInput, EntryInput, PressInput, PropInput, PvPInput, StartHoleInput, TeamInput
from app.bets import RoundBets, public_receipt_result
from app.config import get_settings
from app.database import get_db
from app.matches import fail
from app.models import Settlement
from app.receipt_generator import scorecard_png, settlement_png
from app.settlement_audit import build_audit

router = APIRouter(prefix="/api/v1/matches/{match_id}")
DB = Depends(get_db, scope="function")


async def market(request, db, match_id, *, write=False):
    match, group, actor = await match_actor(request, db, match_id, write=write)
    return await RoundBets.load(db, match), group, actor


@router.get("/bets")
async def read_bets(request: Request, match_id: int, db=DB):
    state, group, actor = await market(request, db, match_id)
    return await state.view(group, actor)


@router.post("/bets/props", status_code=201)
async def create_prop(request: Request, match_id: int, data: PropInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    return {"id": await state.create_prop(actor, data)}


@router.post("/bets/props/{prop_id}/close")
async def close_prop(request: Request, match_id: int, prop_id: int, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    state.close_prop(prop_id, actor)
    return {"ok": True}


@router.post("/bets/props/{prop_id}/entries", status_code=201)
async def create_entry(request: Request, match_id: int, prop_id: int, data: EntryInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    return {"id": await state.buy(prop_id, actor, data)}


@router.post("/bets/props/{prop_id}/entries/{entry_id}/decision")
async def decide_entry(request: Request, match_id: int, prop_id: int, entry_id: int, data: DecisionInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.decide_counter(prop_id, entry_id, actor, data.accept)
    return {"ok": True}


@router.post("/bets/props/{prop_id}/amendment", status_code=201)
async def create_amendment(request: Request, match_id: int, prop_id: int, data: AmendmentInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.amend(prop_id, actor, data)
    return {"ok": True}


@router.post("/bets/props/{prop_id}/amendment/decision")
async def decide_amendment(request: Request, match_id: int, prop_id: int, data: DecisionInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.decide_amendment(prop_id, actor, data.accept)
    return {"ok": True}


@router.put("/bets/flights/{flight_id}/team")
async def save_team(request: Request, match_id: int, flight_id: int, data: TeamInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.save_team(flight_id, actor, data)
    return {"ok": True}


@router.post("/bets/pvp", status_code=201)
async def propose_pvp(request: Request, match_id: int, data: PvPInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.propose_pvp(actor, data)
    return {"ok": True}


@router.post("/bets/pvp/{bet_id}/decision")
async def decide_pvp(request: Request, match_id: int, bet_id: int, data: DecisionInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.decide_pvp(bet_id, actor, data.accept)
    return {"ok": True}


@router.post("/flights/{flight_id}/start-hole")
async def start_hole(request: Request, match_id: int, flight_id: int, data: StartHoleInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    return {"started_hole": await state.start_hole(flight_id, data.hole_number, actor)}


@router.post("/bets/{kind}/{bet_id}/presses", status_code=201)
async def request_press(request: Request, match_id: int, kind: Literal["team", "pvp"], bet_id: int,
                        data: PressInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    return {"id": await state.press_book.request(kind, bet_id, actor, data)}


@router.post("/bets/{kind}/{bet_id}/presses/{press_id}/decision")
async def decide_press(request: Request, match_id: int, kind: Literal["team", "pvp"], bet_id: int,
                       press_id: int, data: DecisionInput, db=DB):
    state, _, actor = await market(request, db, match_id, write=True)
    await state.press_book.decide(kind, bet_id, press_id, actor, data.accept)
    return {"ok": True}


@router.get("/settlement/audit")
async def settlement_audit(request: Request, match_id: int, db=DB):
    state, _, actor = await market(request, db, match_id)
    if state.match.organizer_user_id is None:
        fail(404, "Single-flight settlement audit not found")
    record = await db.get(Settlement, match_id)
    if record is None:
        fail(409, "The audit is available after settlement")
    return await build_audit(state, actor, record.group_result)


@router.get("/settlement/receipts/{kind}")
async def settlement_receipt(request: Request, match_id: int, kind: Literal["scorecard", "settlement"], db=DB):
    state, _, _ = await market(request, db, match_id)
    if state.match.organizer_user_id is None:
        fail(404, "Single-flight receipt not found")
    record = await db.get(Settlement, match_id)
    if record is None:
        fail(409, "Receipts are available after settlement")
    result = await public_receipt_result(db, state.match, record, kind, state=state)
    renderer = scorecard_png if kind == "scorecard" else settlement_png
    with await to_thread(renderer, result, get_settings().receipt_font_path) as image:
        return Response(image.getvalue(), media_type="image/png",
                        headers={"Content-Disposition": f'attachment; filename="{image.name}"'})
