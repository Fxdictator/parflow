from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update

from app.models import (
    Course, CourseHole, Flight, FlightPlayer, Group, GroupEntitlement, HoleScore, MatchDay,
    Player, PropBet, PvPBet, Registration, RoundHistory, ScoreEdit, TeamBet, User,
)
from app.schemas import FlightInput

DEFAULT_COURSE = "Mandalay · Par 72 Template"
DEMO_CHAT = -100100


def today():
    return datetime.now(ZoneInfo("Asia/Yangon")).date()


def fail(status, detail):
    raise HTTPException(status, detail)


async def add_group(db, chat_id, title):
    group = Group(telegram_chat_id=chat_id, title=title[:128])
    db.add(group)
    await db.flush()
    db.add(GroupEntitlement(group_id=group.id))
    return group


async def seed_demo(db):
    if await db.scalar(select(Group).where(Group.telegram_chat_id == DEMO_CHAT)):
        return
    course = await db.scalar(select(Course).where(Course.group_id.is_(None), Course.name == DEFAULT_COURSE))
    group = await add_group(db, DEMO_CHAT, "Mandalay Golf Club")
    match = MatchDay(group_id=group.id, course_id=course.id, scheduled_date=today(), title="Mandalay Weekend Round")
    db.add(match)
    await db.flush()
    names = ["Ko Min", "Aung Kyaw", "Ye Htet", "Thiha Zaw", "Nay Lin", "Htet Aung", "Kyaw Zin",
             "Soe Myat", "Wai Yan", "Pyae Sone", "Thant Zin"]
    for i, name in enumerate(names):
        player = Player(group_id=group.id, display_name=name, telegram_user_id=1 if i == 0 else None,
                        is_organizer=i == 0, is_guest=i != 0)
        db.add(player)
        await db.flush()
        db.add(Registration(match_day_id=match.id, player_id=player.id, status="PLAYING"))


async def course_for_group(db, course_id, group_id):
    course = await db.get(Course, course_id)
    if course is None or course.group_id not in (None, group_id):
        fail(404, "Course not found")
    return course


async def course_holes(db, course_id):
    rows = (await db.scalars(select(CourseHole).where(CourseHole.course_id == course_id)
                             .order_by(CourseHole.hole_number))).all()
    return [{"hole_number": hole.hole_number, "par": hole.par,
             "is_give_2": hole.is_give_2, "is_give_4": hole.is_give_4} for hole in rows]


async def courses_for_group(db, group_id):
    return (await db.scalars(select(Course).where(or_(Course.group_id == group_id, Course.group_id.is_(None)))
                             .order_by(Course.name))).all()


async def create_match(db, group_id, data):
    course = await course_for_group(db, data.course_id, group_id)
    if not course.is_active:
        fail(409, "Choose an active course")
    match = MatchDay(group_id=group_id, **data.model_dump())
    db.add(match)
    await db.flush()
    return match


async def get_match(db, match_id, *, write=False):
    if write:
        # A write locks the match row on MySQL and acquires SQLite's write lock.
        await db.execute(update(MatchDay).where(MatchDay.id == match_id).values(id=MatchDay.id))
    match = await db.get(MatchDay, match_id, populate_existing=write)
    if not match:
        fail(404, "Match not found")
    return match


async def rsvp(db, match, player, status):
    if match.is_roster_locked or match.status != "REGISTRATION":
        fail(409, "The roster is locked")
    row = await db.get(Registration, (match.id, player.id))
    if row is None:
        db.add(Registration(match_day_id=match.id, player_id=player.id, status=status))
    else:
        row.status = status
    await db.flush()


async def add_guest(db, match, actor, name):
    if match.is_roster_locked or match.status != "REGISTRATION":
        fail(409, "The roster is locked")
    player = Player(group_id=match.group_id, display_name=name, is_guest=True)
    db.add(player)
    await db.flush()
    db.add(Registration(match_day_id=match.id, player_id=player.id, status="PLAYING", added_by_player_id=actor.id))
    await db.flush()
    return player


async def roster(db, match):
    rows = (await db.execute(select(Registration, Player).join(Player, Player.id == Registration.player_id)
                             .where(Registration.match_day_id == match.id, Player.group_id == match.group_id)
                             .order_by(Player.display_name, Player.id))).all()
    return rows


def handicap(differentials, good_max=8, medium_max=18):
    if len(differentials) < 5:
        return {"index": None, "tier": "UNRATED"}
    index = sum(sorted(differentials[:5])[:2]) / 2
    return {"index": index, "tier": "GOOD" if index <= good_max else "MEDIUM" if index <= medium_max else "BEGINNER"}


async def ratings(db, group, player_ids):
    if not player_ids:
        return {}
    rows = await db.execute(select(RoundHistory.player_id, RoundHistory.differential)
                            .where(RoundHistory.player_id.in_(player_ids))
                            .order_by(RoundHistory.locked_at.desc(), RoundHistory.match_day_id.desc()))
    results = defaultdict(list)
    for player_id, differential in rows:
        if len(results[player_id]) < 5:
            results[player_id].append(differential)
    return {player_id: handicap(results[player_id], group.good_max, group.medium_max) for player_id in player_ids}


def flight_sizes(count):
    if count < 1:
        return []
    flights = (count + 5) // 6
    base, remainder = divmod(count, flights)
    return [base + int(i < remainder) for i in range(flights)]


def balance_flights(players, ranked, sizes):
    rated = sorted((p for p in players if ranked[p.id]["index"] is not None),
                   key=lambda p: (ranked[p.id]["index"], p.id))
    unrated = sorted((p for p in players if ranked[p.id]["index"] is None), key=lambda p: p.id)
    flights = [[] for _ in sizes]
    direction = range(len(sizes))
    while rated:
        for i in direction:
            if rated and len(flights[i]) < sizes[i]:
                flights[i].append(rated.pop(0))
        direction = direction[::-1]
    unrated_counts = [0] * len(sizes)
    for player in unrated:
        i = min((i for i, size in enumerate(sizes) if len(flights[i]) < size),
                key=lambda i: (unrated_counts[i], len(flights[i]), i))
        flights[i].append(player)
        unrated_counts[i] += 1
    # Swap a player to a guest-only flight when enough active scorekeepers exist.
    for flight in flights:
        if any(not p.is_guest for p in flight):
            continue
        source = next((f for f in flights if sum(not p.is_guest for p in f) > 1), None)
        if source:
            i = max(i for i, p in enumerate(source) if not p.is_guest)
            flight[0], source[i] = source[i], flight[0]
    return flights


async def auto_flights(db, match, group, actor):
    playing = [p for registration, p in await roster(db, match) if registration.status == "PLAYING"]
    if not playing:
        fail(409, "Confirm at least one player first")
    ranked = await ratings(db, group, [p.id for p in playing])
    flights = balance_flights(playing, ranked, flight_sizes(len(playing)))
    return [FlightInput(player_ids=[p.id for p in flight],
                        scorekeeper_id=next((p.id for p in flight if not p.is_guest), actor.id))
            for flight in flights]


async def save_flights(db, match, actor, assignments):
    if match.status != "SETUP" or not match.is_roster_locked:
        fail(409, "Lock the roster before assigning flights")
    playing = {p.id: p for r, p in await roster(db, match) if r.status == "PLAYING"}
    all_ids = [player_id for flight in assignments for player_id in flight.player_ids]
    if len(all_ids) != len(set(all_ids)) or set(all_ids) != playing.keys():
        fail(422, "Assign every confirmed player to exactly one flight")
    for flight in assignments:
        if flight.scorekeeper_id == actor.id:
            continue
        if flight.scorekeeper_id not in flight.player_ids or playing[flight.scorekeeper_id].is_guest:
            fail(422, "Choose a signed-in flight member or yourself as scorekeeper")
    ids = select(Flight.id).where(Flight.match_day_id == match.id)
    for table in (PropBet, TeamBet, PvPBet):
        if await db.scalar(select(table.id).where(table.flight_id.in_(ids)).limit(1)):
            fail(409, "Flights are frozen once a bet offer has been posted")
    await db.execute(delete(FlightPlayer).where(FlightPlayer.flight_id.in_(ids)))
    await db.execute(delete(Flight).where(Flight.match_day_id == match.id))
    for number, assignment in enumerate(assignments, 1):
        flight = Flight(match_day_id=match.id, flight_number=number, name=f"Flight {number}", scorekeeper_id=assignment.scorekeeper_id)
        db.add(flight)
        await db.flush()
        db.add_all([FlightPlayer(flight_id=flight.id, player_id=player_id, slot_order=slot,
                                 is_scorekeeper=player_id == assignment.scorekeeper_id)
                    for slot, player_id in enumerate(assignment.player_ids, 1)])
    await db.flush()


async def lock_roster(db, match):
    if match.status != "REGISTRATION":
        if match.is_roster_locked:
            return
        fail(409, "Registration has ended")
    if not any(r.status == "PLAYING" for r, _ in await roster(db, match)):
        fail(409, "Confirm at least one player before locking")
    match.is_roster_locked = True
    match.status = "SETUP"
    await db.flush()


async def get_flights(db, match):
    return (await db.scalars(select(Flight).where(Flight.match_day_id == match.id).order_by(Flight.flight_number))).all()


async def start_round(db, match):
    if match.status == "LIVE":
        return
    if match.status != "SETUP":
        fail(409, "Finish flight setup before starting")
    flights = await get_flights(db, match)
    if not flights:
        fail(409, "Assign flights before starting")
    await db.execute(update(Course).where(Course.id == match.course_id).values(id=Course.id))
    course = await db.get(Course, match.course_id, populate_existing=True)
    if not course.is_active:
        fail(409, "The selected course is inactive")
    holes = await course_holes(db, match.course_id)
    if len(holes) != 18:
        fail(409, "The selected course needs 18 holes")
    match.course_snapshot = holes
    match.course_name_snapshot = course.name
    match.status = "LIVE"
    for flight in flights:
        flight.status = "LIVE"
    await db.flush()


async def finish_round(db, match):
    if match.status == "SETTLED":
        return
    if match.status != "LIVE":
        fail(409, "Start the round before locking scores")
    flight_ids = select(Flight.id).where(Flight.match_day_id == match.id)
    scores = (await db.scalars(select(HoleScore).where(HoleScore.flight_id.in_(flight_ids)))).all()
    memberships = (await db.scalars(select(FlightPlayer).where(FlightPlayer.flight_id.in_(flight_ids)))).all()
    by_player = defaultdict(list)
    for score in scores:
        by_player[(score.flight_id, score.player_id)].append(score.strokes)
    missing = sum(18 - len(by_player[(member.flight_id, member.player_id)]) for member in memberships)
    if missing:
        fail(409, f"Sync and fill the remaining {missing} score cells before locking the round")
    total_par = sum(hole["par"] for hole in match.course_snapshot)
    for member in memberships:
        gross = sum(by_player[(member.flight_id, member.player_id)])
        db.add(RoundHistory(player_id=member.player_id, match_day_id=match.id, course_id=match.course_id,
                            gross_score=gross, course_par=total_par, differential=gross - total_par))
    for flight in await get_flights(db, match):
        flight.status = "FINISHED"
    match.status = "SETTLED"
    await db.flush()


def score_view(row):
    return {"flight_id": row.flight_id, "player_id": row.player_id, "hole_number": row.hole_number,
            "strokes": row.strokes, "version": row.version}


async def edit_score(db, match, actor, data):
    request = data.model_dump(mode="json", exclude={"operation_id"})
    prior = await db.get(ScoreEdit, str(data.operation_id))
    if prior:
        if prior.match_day_id != match.id or prior.actor_id != actor.id or prior.request != request:
            fail(409, "This score operation ID has already been used")
        return prior.result
    flight = await db.get(Flight, data.flight_id)
    if flight is None or flight.match_day_id != match.id:
        fail(404, "Flight not found")
    member = await db.get(FlightPlayer, (flight.id, data.player_id))
    if member is None:
        fail(404, "Player not found in this flight")
    if not (actor.can_organize or actor.id == member.player_id or actor.id == flight.scorekeeper_id):
        fail(403, "Only this player, the flight scorekeeper, or an organizer can edit this score")
    if match.status != "LIVE":
        fail(409, "Scores can only change while the round is live")
    key = (flight.id, data.player_id, data.hole_number)
    row = await db.get(HoleScore, key)
    version = row.version if row else 0
    if data.expected_version != version:
        fail(409, {"code": "score_conflict", "current": score_view(row) if row else None})
    if row is None:
        row = HoleScore(flight_id=flight.id, player_id=data.player_id, hole_number=data.hole_number)
        db.add(row)
    row.strokes, row.version, row.updated_by_player_id = data.strokes, version + 1, actor.id
    result = score_view(row)
    db.add(ScoreEdit(operation_id=str(data.operation_id), match_day_id=match.id,
                     actor_id=actor.id, request=request, result=result))
    await db.flush()
    return result


async def match_view(db, match, group, actor):
    roster_rows = await roster(db, match)
    players = {actor.id: actor, **{player.id: player for _, player in roster_rows}}
    names = {id_: player.display_name for id_, player in players.items()}
    if match.organizer_user_id is not None:
        from app.profiles import user_stats
        profiles = {user.id: user for user in await db.scalars(
            select(User).where(User.id.in_([player.user_id for player in players.values()])))}
        stats = await user_stats(db, profiles)
        ranked = {id_: stats[player.user_id] for id_, player in players.items()}
        names = {id_: profiles[player.user_id].display_name for id_, player in players.items()}
    else:
        ranked = await ratings(db, group, players)
    flights = []
    for flight in await get_flights(db, match):
        members = (await db.scalars(select(FlightPlayer).where(FlightPlayer.flight_id == flight.id)
                                    .order_by(FlightPlayer.slot_order))).all()
        scores = (await db.scalars(select(HoleScore).where(HoleScore.flight_id == flight.id))).all()
        flights.append({"id": flight.id, "number": flight.flight_number, "name": flight.name,
                        "status": flight.status, "player_ids": [m.player_id for m in members],
                        "scorekeeper_id": flight.scorekeeper_id,
                        "scores": [score_view(s) for s in scores],
                        "team_codes": {m.player_id: m.team_code for m in members} if match.organizer_user_id else {}})
    course = await db.get(Course, match.course_id)
    holes = match.course_snapshot or await course_holes(db, match.course_id)
    return {
        "id": match.id, "single_flight": match.organizer_user_id is not None, "group_id": group.id, "group_title": group.title, "title": match.title,
        "scheduled_date": match.scheduled_date, "status": match.status, "course_id": course.id,
        "course_name": match.course_name_snapshot or course.name, "holes": holes,
        "total_par": sum(hole["par"] for hole in holes), "roster_locked": match.is_roster_locked,
        "handicap_thresholds": {"good_max": group.good_max, "medium_max": group.medium_max},
        "viewer": {"id": actor.id, "name": names[actor.id], "organizer": actor.can_organize, **ranked[actor.id]},
        "roster": [{"id": p.id, "name": names[p.id], "guest": p.is_guest, "status": r.status, **ranked[p.id]}
                   for r, p in roster_rows],
        "suggested_sizes": flight_sizes(sum(r.status == "PLAYING" for r, _ in roster_rows)), "flights": flights,
    }
