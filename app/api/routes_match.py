from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, select, update

from app import matches
from app import flight_setup
from app.auth import actor_for_group
from app.bets import settle
from app.config import get_settings
from app.database import get_db
from app.models import Course, CourseHole, Group, MatchDay
from app.profiles import request_user
from app.schemas import CourseInput, FlightAssignments, GuestInput, HandicapThresholds, MatchInput, RSVPInput

router = APIRouter(prefix="/api/v1")


async def group_actor(request, db, group_id, *, organizer=False, write=False):
    group = await db.get(Group, group_id)
    if not group:
        matches.fail(404, "Group not found")
    if group.telegram_chat_id > 0:
        user = await request_user(request, db, write=write)
        if user.id != group.telegram_chat_id:
            matches.fail(404, "Group not found")
        actor = await flight_setup.workspace_player(db, group, user)
        actor._telegram_admin = True
        return group, actor
    if not get_settings().allows_chat(group.telegram_chat_id):
        matches.fail(404, "Group not found")
    if group.telegram_chat_id == matches.DEMO_CHAT and not get_settings().dev_auth_bypass:
        matches.fail(404, "Group not found")
    actor = await actor_for_group(request, db, group, write=write)
    if organizer and not actor.can_organize:
        matches.fail(403, "Only an organizer can do this")
    return group, actor


async def match_actor(request, db, match_id, *, organizer=False, write=False):
    match = await matches.get_match(db, match_id)
    if match.organizer_user_id is not None:
        user = await request_user(request, db, write=write)
        if write:
            match = await matches.get_match(db, match_id, write=True)
        actor = await flight_setup.match_player(db, match, user)
        if organizer and not actor.can_organize:
            matches.fail(403, "Only the organizer can do this")
        group = await db.get(Group, match.group_id)
    else:
        group, actor = await group_actor(request, db, match.group_id, organizer=organizer, write=write)
        if write:
            match = await matches.get_match(db, match_id, write=True)
    return match, group, actor


@router.get("/demo")
async def demo(db=Depends(get_db, scope="function")):
    if not get_settings().dev_auth_bypass:
        matches.fail(404, "Demo is unavailable")
    await matches.seed_demo(db)
    match = await db.scalar(select(MatchDay.id).join(Group).where(Group.telegram_chat_id == matches.DEMO_CHAT)
                            .order_by(MatchDay.id.desc()).limit(1))
    return {"id": match}


@router.put("/groups/{group_id}/handicap-thresholds")
async def set_thresholds(request: Request, group_id: int, data: HandicapThresholds,
                         db=Depends(get_db, scope="function")):
    group, _ = await group_actor(request, db, group_id, organizer=True, write=True)
    group.good_max, group.medium_max = data.good_max, data.medium_max
    await db.flush()
    return data


@router.get("/groups/{group_id}/courses")
async def list_courses(request: Request, group_id: int, db=Depends(get_db, scope="function")):
    await group_actor(request, db, group_id)
    return [{"id": course.id, "name": course.name, "total_par": course.total_par, "is_active": course.is_active,
             "editable": course.group_id is not None, "holes": await matches.course_holes(db, course.id)}
            for course in await matches.courses_for_group(db, group_id)]


async def store_course(db, course, data):
    course.name, course.is_active = data.name, data.is_active
    course.total_par = sum(hole.par for hole in data.holes)
    await db.flush()
    await db.execute(delete(CourseHole).where(CourseHole.course_id == course.id))
    db.add_all([CourseHole(course_id=course.id, hole_number=index, **hole.model_dump())
                for index, hole in enumerate(data.holes, 1)])
    await db.flush()
    return {"id": course.id, "name": course.name}


@router.post("/groups/{group_id}/courses", status_code=201)
async def add_course(request: Request, group_id: int, data: CourseInput, db=Depends(get_db, scope="function")):
    await group_actor(request, db, group_id, organizer=True, write=True)
    course = Course(group_id=group_id)
    db.add(course)
    return await store_course(db, course, data)


@router.put("/groups/{group_id}/courses/{course_id}")
async def update_course(request: Request, group_id: int, course_id: int, data: CourseInput, db=Depends(get_db, scope="function")):
    await group_actor(request, db, group_id, organizer=True, write=True)
    course = await matches.course_for_group(db, course_id, group_id)
    if course.group_id != group_id:
        matches.fail(403, "Save a group copy to edit this shared course template")
    await db.execute(update(Course).where(Course.id == course.id).values(id=Course.id))
    return await store_course(db, course, data)


@router.post("/groups/{group_id}/matches", status_code=201)
async def add_match(request: Request, group_id: int, data: MatchInput, db=Depends(get_db, scope="function")):
    group, _ = await group_actor(request, db, group_id, organizer=True, write=True)
    if group.telegram_chat_id > 0:
        matches.fail(409, "Create a single flight from Flight & Friends")
    match = await matches.create_match(db, group.id, data)
    return {"id": match.id}


@router.get("/matches/{match_id}")
async def read_match(request: Request, match_id: int, db=Depends(get_db, scope="function")):
    return await matches.match_view(db, *(await match_actor(request, db, match_id)))


@router.post("/matches/{match_id}/rsvp")
async def save_rsvp(request: Request, match_id: int, data: RSVPInput, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, write=True)
    await matches.rsvp(db, match, actor, data.status)
    return await view_with_card(request, db, match, group, actor)


async def view_with_card(request, db, match, group, actor):
    result = await matches.match_view(db, match, group, actor)
    if request.app.state.telegram_bot and match.registration_message_id:
        await db.commit()
        from app.bot.notifications import refresh_card
        await refresh_card(request.app.state.telegram_bot, match.id)
    return result


@router.post("/matches/{match_id}/guests")
async def save_guest(request: Request, match_id: int, data: GuestInput, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    await matches.add_guest(db, match, actor, data.display_name)
    return await view_with_card(request, db, match, group, actor)


@router.post("/matches/{match_id}/lock-roster")
async def lock(request: Request, match_id: int, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    await matches.lock_roster(db, match)
    return await view_with_card(request, db, match, group, actor)


@router.post("/matches/{match_id}/flights/auto")
async def auto_assign(request: Request, match_id: int, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    if match.organizer_user_id is not None:
        matches.fail(409, "Set up this flight in Flight & Friends")
    assignments = await matches.auto_flights(db, match, group, actor)
    await matches.save_flights(db, match, actor, assignments)
    return await matches.match_view(db, match, group, actor)


@router.put("/matches/{match_id}/flights")
async def assign(request: Request, match_id: int, data: FlightAssignments, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    if match.organizer_user_id is not None:
        matches.fail(409, "Set up this flight in Flight & Friends")
    await matches.save_flights(db, match, actor, data.flights)
    return await matches.match_view(db, match, group, actor)


@router.post("/matches/{match_id}/start")
async def start(request: Request, match_id: int, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    if match.organizer_user_id is not None and match.status == "SETUP":
        await flight_setup.validate_start(db, match)
    await matches.start_round(db, match)
    return await matches.match_view(db, match, group, actor)


@router.post("/matches/{match_id}/finish")
async def finish(request: Request, match_id: int, db=Depends(get_db, scope="function")):
    match, group, actor = await match_actor(request, db, match_id, organizer=True, write=True)
    await settle(db, match)
    return await matches.match_view(db, match, group, actor)
