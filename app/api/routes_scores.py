from fastapi import APIRouter, Depends, Request

from app.api.routes_match import match_actor
from app.bets import queue_turn_pulse
from app.database import get_db
from app.matches import edit_score
from app.schemas import ScoreInput

router = APIRouter(prefix="/api/v1")


@router.post("/matches/{match_id}/scores")
async def save_score(request: Request, match_id: int, data: ScoreInput, db=Depends(get_db, scope="function")):
    match, _, actor = await match_actor(request, db, match_id, write=True)
    result = await edit_score(db, match, actor, data)
    await queue_turn_pulse(db, match, data.hole_number)
    return result
