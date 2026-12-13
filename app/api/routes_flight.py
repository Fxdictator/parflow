from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator

from app import flight_setup as setup
from app.database import get_db
from app.matches import courses_for_group, fail, get_match
from app.models import Flight
from app.profiles import request_user
from app.schemas import GuestInput, MatchInput

router = APIRouter(prefix="/api/v1")
DB = Depends(get_db, scope="function")


class RosterPlayer(BaseModel):
    user_id: int
    team: Literal["A", "B", "NONE"] = "NONE"
    captain: bool = False
    scorekeeper: bool = False


class RosterInput(BaseModel):
    players: Annotated[list[RosterPlayer], Field(min_length=1, max_length=6)]

    @model_validator(mode="after")
    def valid_roles(self):
        if len({row.user_id for row in self.players}) != len(self.players):
            raise ValueError("Each player can only occupy one slot")
        if sum(row.scorekeeper for row in self.players) != 1:
            raise ValueError("Choose one scorekeeper")
        if any(row.captain and row.team == "NONE" for row in self.players):
            raise ValueError("Captains need a team")
        if any(sum(row.captain and row.team == team for row in self.players) > 1 for team in ("A", "B")):
            raise ValueError("Choose one captain per team")
        return self


async def flight_context(request, db, flight_id, *, write=False, organizer=False):
    user = await request_user(request, db, write=write)
    flight = await db.get(Flight, flight_id)
    if flight is None:
        fail(404, "Flight not found")
    match = await get_match(db, flight.match_day_id, write=write)
    if match.organizer_user_id is None:
        fail(404, "Flight not found")
    await setup.match_player(db, match, user)
    if organizer and match.organizer_user_id != user.id:
        fail(403, "Only the organizer can set up the flight")
    return match, flight, user


@router.get("/flights")
async def flight_home(request: Request, db=DB):
    user = await request_user(request, db)
    group = await setup.workspace(db, user)
    courses = await courses_for_group(db, group.id if group else None)
    return {"flights": await setup.list_flights(db, user),
            "courses": [{"id": row.id, "name": row.name, "total_par": row.total_par}
                        for row in courses if row.is_active]}


@router.post("/flights", status_code=201)
async def new_flight(request: Request, data: MatchInput, db=DB):
    user = await request_user(request, db, write=True)
    flight = await setup.create_flight(db, user, data)
    return {"id": flight.id, "match_id": flight.match_day_id}


@router.get("/flights/{flight_id}")
async def read_flight(request: Request, flight_id: int, db=DB):
    return await setup.setup_view(db, *(await flight_context(request, db, flight_id)))


@router.put("/flights/{flight_id}/roster")
async def save_roster(request: Request, flight_id: int, data: RosterInput, db=DB):
    match, flight, user = await flight_context(request, db, flight_id, write=True, organizer=True)
    await setup.replace_roster(db, match, flight, user, data)
    return await setup.setup_view(db, match, flight, user)


@router.post("/flights/{flight_id}/guests", status_code=201)
async def save_guest(request: Request, flight_id: int, data: GuestInput, db=DB):
    match, flight, user = await flight_context(request, db, flight_id, write=True, organizer=True)
    await setup.add_flight_guest(db, match, flight, data.display_name)
    return await setup.setup_view(db, match, flight, user)
