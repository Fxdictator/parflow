"""Organizer-owned single flights backed by the existing scoring tables."""
from sqlalchemy import delete, select, update

from app import matches
from app.config import get_settings
from app.models import Flight, FlightPlayer, Friendship, Group, MatchDay, Player, Registration, User
from app.profiles import user_stats


async def workspace(db, user, *, create=False):
    # Telegram group IDs are negative. Positive IDs in this compatibility table
    # identify private organizer workspaces and are never used as chat destinations.
    if create:
        await db.execute(update(User).where(User.id == user.id).values(id=User.id))
    row = await db.scalar(select(Group).where(Group.telegram_chat_id == user.id))
    if row is None and create:
        row = Group(telegram_chat_id=user.id, title="Personal flight")
        db.add(row)
        await db.flush()
    return row


async def workspace_player(db, group, user):
    query = select(Player).where(Player.group_id == group.id, Player.user_id == user.id).order_by(Player.id).limit(1)
    player = await db.scalar(query)
    if player is None:
        await db.execute(update(Group).where(Group.id == group.id).values(id=Group.id))
        player = await db.scalar(query)
    if player is None:
        player = Player(group_id=group.id, user_id=user.id, display_name=user.display_name, is_guest=user.is_guest)
        db.add(player)
        await db.flush()
    return player


async def create_flight(db, user, data):
    group = await workspace(db, user, create=True)
    match = await matches.create_match(db, group.id, data)
    match.organizer_user_id = user.id
    match.status = "SETUP"
    match.is_roster_locked = True
    player = await workspace_player(db, group, user)
    flight = Flight(match_day_id=match.id, flight_number=1, name="Current flight", scorekeeper_id=player.id)
    db.add(flight)
    await db.flush()
    db.add_all([
        Registration(match_day_id=match.id, player_id=player.id, status="PLAYING"),
        FlightPlayer(flight_id=flight.id, player_id=player.id, slot_order=1, is_scorekeeper=True),
    ])
    await db.flush()
    return flight


async def match_player(db, match, user):
    player = await db.scalar(select(Player).join(FlightPlayer, FlightPlayer.player_id == Player.id)
                             .join(Flight, Flight.id == FlightPlayer.flight_id).where(
                                 Flight.match_day_id == match.id, Player.user_id == user.id))
    if player is None:
        matches.fail(404, "Flight not found")
    player._telegram_admin = match.organizer_user_id == user.id
    return player


async def list_flights(db, user):
    enrolled = select(Flight.id).join(FlightPlayer, FlightPlayer.flight_id == Flight.id).join(Player, Player.id == FlightPlayer.player_id).where(Player.user_id == user.id)
    rows = await db.execute(select(Flight.id, MatchDay.title, MatchDay.status, MatchDay.scheduled_date,
                                   (MatchDay.organizer_user_id == user.id).label("organizer"))
                            .join(MatchDay, MatchDay.id == Flight.match_day_id).where(MatchDay.organizer_user_id.is_not(None), Flight.id.in_(enrolled))
                            .order_by(MatchDay.scheduled_date.desc(), Flight.id.desc()).limit(40))
    return [dict(row._mapping) for row in rows]


async def roster_rows(db, flight):
    return (await db.execute(select(FlightPlayer, Player, User).join(Player, Player.id == FlightPlayer.player_id)
                             .join(User, User.id == Player.user_id).where(FlightPlayer.flight_id == flight.id)
                             .order_by(FlightPlayer.slot_order))).all()


async def available_friends(db, user):
    return set(await db.scalars(select(Friendship.friend_user_id).where(Friendship.user_id == user.id)))


async def check_setup(db, match, flight):
    from app.models import PropBet, PvPBet, TeamBet

    if match.status != "SETUP":
        matches.fail(409, "The flight has started")
    for table in (PropBet, PvPBet, TeamBet):
        if await db.scalar(select(table.id).where(table.flight_id == flight.id).limit(1)):
            matches.fail(409, "The roster and teams are locked after a bet is posted")


async def replace_roster(db, match, flight, organizer, data):
    await check_setup(db, match, flight)
    group = await db.get(Group, match.group_id)
    existing = {user.id: player for _, player, user in await roster_rows(db, flight)}
    friends = await available_friends(db, organizer)
    selected = {row.user_id for row in data.players}
    if organizer.id not in selected:
        matches.fail(422, "The organizer must be in the flight")
    if selected - existing.keys() - friends:
        matches.fail(422, "Add people from your Friends list or create a guest slot")
    users = {u.id: u for u in await db.scalars(select(User).where(User.id.in_(selected)))}
    if selected != users.keys():
        matches.fail(404, "A selected player could not be found")
    keeper = next(row.user_id for row in data.players if row.scorekeeper)
    if users[keeper].is_guest:
        matches.fail(422, "A guest cannot be the scorekeeper")
    for row in data.players:
        if row.captain and users[row.user_id].is_guest:
            matches.fail(422, "A guest cannot be a team captain")
    await db.execute(delete(FlightPlayer).where(FlightPlayer.flight_id == flight.id))
    await db.execute(delete(Registration).where(Registration.match_day_id == match.id))
    for slot, row in enumerate(data.players, 1):
        player = existing.get(row.user_id) or await workspace_player(db, group, users[row.user_id])
        if row.scorekeeper:
            flight.scorekeeper_id = player.id
        db.add(FlightPlayer(flight_id=flight.id, player_id=player.id, slot_order=slot, team_code=row.team,
                            is_captain=row.captain, is_scorekeeper=row.scorekeeper))
        db.add(Registration(match_day_id=match.id, player_id=player.id, status="PLAYING"))
    await db.flush()


async def add_flight_guest(db, match, flight, name):
    await check_setup(db, match, flight)
    roster = await roster_rows(db, flight)
    if len(roster) >= 6:
        matches.fail(422, "A flight has up to six players")
    guest = User(display_name=name, is_guest=True)
    db.add(guest)
    await db.flush()
    player = await workspace_player(db, await db.get(Group, match.group_id), guest)
    db.add_all([
        FlightPlayer(flight_id=flight.id, player_id=player.id, slot_order=len(roster) + 1),
        Registration(match_day_id=match.id, player_id=player.id, status="PLAYING"),
    ])
    await db.flush()


async def mutual_candidates(db, match, users, viewer_id):
    if match.status not in {"LIVE", "SETTLED"}:
        return set()
    rows = await db.execute(select(Friendship.user_id, Friendship.friend_user_id).where(
        Friendship.user_id.in_(users), Friendship.friend_user_id.in_(users)))
    directed = set(rows)
    return {other for other in users if other != viewer_id and (viewer_id, other) not in directed
            and any((mutual, viewer_id) in directed and (mutual, other) in directed
                    for mutual in users - {viewer_id, other})}


async def setup_view(db, match, flight, viewer):
    roster = await roster_rows(db, flight)
    stats = await user_stats(db, [u.id for _, _, u in roster])
    candidates = await mutual_candidates(db, match, set(stats), viewer.id)
    items = [{"user_id": u.id, "player_id": player.id, "name": u.display_name, "guest": u.is_guest,
              "team": member.team_code, "captain": member.is_captain, "scorekeeper": member.is_scorekeeper,
              "can_add_friend": u.id in candidates and not u.is_guest, **stats[u.id]} for member, player, u in roster]
    settings = get_settings()
    short_name = f"/{settings.mini_app_short_name}" if settings.mini_app_short_name else ""
    share_url = (f"https://t.me/{settings.bot_username}{short_name}?startapp=flight_{flight.id}"
                 if settings.bot_username else None)
    can_post_receipts = (settings.pilot_chat_id and viewer.id == match.organizer_user_id
                         and viewer.telegram_user_id is not None and match.status in {"LIVE", "SETTLED"})
    return {"id": flight.id, "match_id": match.id, "title": match.title, "status": match.status,
            "share_url": share_url, "settle_command": f"/settle flight_{flight.id}" if can_post_receipts else None,
            "organizer_id": match.organizer_user_id, "viewer_id": viewer.id, "players": items,
            "can_edit": viewer.id == match.organizer_user_id and match.status == "SETUP"}


async def validate_start(db, match):
    flight = await db.scalar(select(Flight).where(Flight.match_day_id == match.id))
    if not flight:
        matches.fail(409, "Create the flight before starting")
    members = [member for member, _, _ in await roster_rows(db, flight)]
    teams = [[member for member in members if member.team_code == code] for code in ("A", "B")]
    if any(teams) and any(not side or not any(member.is_captain for member in side) for side in teams):
        matches.fail(422, "Assign a captain and at least one player to each team before starting")
