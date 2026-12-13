from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, JSON, Numeric, String, UniqueConstraint, false
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow():
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Group(Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    title: Mapped[str] = mapped_column(String(128))
    currency_code: Mapped[str] = mapped_column(String(3), default="MMK")
    good_max: Mapped[float] = mapped_column(default=8.0)
    medium_max: Mapped[float] = mapped_column(default=18.0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class GroupEntitlement(Base):
    __tablename__ = "group_entitlements"
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), primary_key=True)
    plan_tier: Mapped[str] = mapped_column(String(20), default="FREE")
    flight_credits_remaining: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Course(Base):
    __tablename__ = "courses"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    total_par: Mapped[int]
    is_active: Mapped[bool] = mapped_column(default=True)


class CourseHole(Base):
    __tablename__ = "course_holes"
    __table_args__ = (
        CheckConstraint("hole_number BETWEEN 1 AND 18"),
        CheckConstraint("par BETWEEN 3 AND 5"),
    )
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    hole_number: Mapped[int] = mapped_column(primary_key=True)
    par: Mapped[int]
    is_give_2: Mapped[bool]
    is_give_4: Mapped[bool]


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    telegram_subject: Mapped[str | None] = mapped_column(String(80), unique=True)
    telegram_login_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    linked_telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), unique=True)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    display_name: Mapped[str] = mapped_column(String(128))
    username: Mapped[str | None] = mapped_column(String(64))
    is_guest: Mapped[bool] = mapped_column(default=False)
    phone_number: Mapped[str | None] = mapped_column(String(16), unique=True)
    phone_verified_at: Mapped[datetime | None]
    phone_discoverable: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class UserEntitlement(Base):
    __tablename__ = "user_entitlements"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    plan_tier: Mapped[str] = mapped_column(String(20), default="FREE")
    round_credits_remaining: Mapped[int] = mapped_column(default=0)


class Friendship(Base):
    __tablename__ = "friendships"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    friend_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    added_via: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ContactRequest(Base):
    __tablename__ = "contact_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(12))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Player(Base):
    __tablename__ = "players"
    __table_args__ = (UniqueConstraint("group_id", "telegram_user_id"), UniqueConstraint("group_id", "account_id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), index=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger)
    display_name: Mapped[str] = mapped_column(String(128))
    username: Mapped[str | None] = mapped_column(String(64))
    is_guest: Mapped[bool] = mapped_column(default=False)
    is_organizer: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def can_organize(self):
        return self.is_organizer or getattr(self, "_telegram_admin", False)


class MatchDay(Base):
    __tablename__ = "match_days"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), index=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    organizer_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    scheduled_date: Mapped[date]
    title: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16), default="REGISTRATION")
    registration_message_id: Mapped[int | None] = mapped_column(BigInteger)
    is_roster_locked: Mapped[bool] = mapped_column(default=False)
    course_snapshot: Mapped[list | None] = mapped_column(JSON)
    course_name_snapshot: Mapped[str | None] = mapped_column(String(120))


class Registration(Base):
    __tablename__ = "match_day_registrations"
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(12))
    added_by_player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Flight(Base):
    __tablename__ = "flights"
    __table_args__ = (UniqueConstraint("match_day_id", "flight_number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), index=True)
    flight_number: Mapped[int]
    name: Mapped[str] = mapped_column(String(32))
    scorekeeper_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    status: Mapped[str] = mapped_column(String(12), default="SETUP")


class FlightPlayer(Base):
    __tablename__ = "flight_players"
    __table_args__ = (UniqueConstraint("flight_id", "slot_order"), CheckConstraint("slot_order BETWEEN 1 AND 6"))
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"), primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), primary_key=True)
    slot_order: Mapped[int]
    is_scorekeeper: Mapped[bool] = mapped_column(default=False)
    team_code: Mapped[str] = mapped_column(String(4), default="NONE", server_default="NONE")
    is_captain: Mapped[bool] = mapped_column(default=False, server_default=false())


class HoleScore(Base):
    __tablename__ = "hole_scores"
    __table_args__ = (CheckConstraint("hole_number BETWEEN 1 AND 18"), CheckConstraint("strokes >= 1"))
    flight_id: Mapped[int] = mapped_column(primary_key=True)
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), primary_key=True)
    hole_number: Mapped[int] = mapped_column(primary_key=True)
    strokes: Mapped[int]
    version: Mapped[int]
    updated_by_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class ScoreEdit(Base):
    __tablename__ = "score_edits"
    operation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), index=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    request: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)


class RoundHistory(Base):
    __tablename__ = "player_round_history"
    player_id: Mapped[int] = mapped_column(ForeignKey("players.id"), primary_key=True)
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    gross_score: Mapped[int]
    course_par: Mapped[int]
    differential: Mapped[int]
    locked_at: Mapped[datetime] = mapped_column(default=utcnow)


class BindToken(Base):
    __tablename__ = "bind_tokens"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"))
    player_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class MagicToken(Base):
    __tablename__ = "magic_tokens"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(254))
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class FlightProgress(Base):
    __tablename__ = "flight_progress"
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"), primary_key=True)
    last_started_hole: Mapped[int] = mapped_column(default=0)


class PropBet(Base):
    __tablename__ = "prop_bets"
    id: Mapped[int] = mapped_column(primary_key=True)
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), index=True)
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"))
    seller_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    parent_prop_bet_id: Mapped[int | None] = mapped_column(ForeignKey("prop_bets.id"), unique=True)
    start_hole: Mapped[int]
    end_hole: Mapped[int]
    tier: Mapped[str] = mapped_column(String(8))
    target_count: Mapped[int]
    default_comparison: Mapped[str] = mapped_column(String(20))
    birdie_counts_as_two: Mapped[bool]
    default_odds_multiplier: Mapped[Decimal] = mapped_column(Numeric(12, 6, asdecimal=True))
    max_total_stake: Mapped[int | None] = mapped_column(BigInteger)
    closes_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class PropAmendment(Base):
    __tablename__ = "prop_bet_amendments"
    id: Mapped[int] = mapped_column(primary_key=True)
    prop_bet_id: Mapped[int] = mapped_column(ForeignKey("prop_bets.id"), unique=True)
    effective_from_hole: Mapped[int]
    birdie_counts_as_two: Mapped[bool]
    adjusted_odds_multiplier: Mapped[Decimal] = mapped_column(Numeric(12, 6, asdecimal=True))
    proposed_by_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    closes_at: Mapped[datetime]


class PropEntry(Base):
    __tablename__ = "prop_bet_entries"
    __table_args__ = (UniqueConstraint("prop_bet_id", "buyer_player_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    prop_bet_id: Mapped[int] = mapped_column(ForeignKey("prop_bets.id"), index=True)
    buyer_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    stake_amount: Mapped[int] = mapped_column(BigInteger)
    agreed_comparison: Mapped[str] = mapped_column(String(20))
    agreed_odds_multiplier: Mapped[Decimal] = mapped_column(Numeric(12, 6, asdecimal=True))
    status: Mapped[str] = mapped_column(String(12))
    accepted_amendment_id: Mapped[int | None] = mapped_column(ForeignKey("prop_bet_amendments.id"))
    declined_amendment: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class TeamBet(Base):
    __tablename__ = "team_bets"
    __table_args__ = (UniqueConstraint("flight_id", "start_hole"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"), index=True)
    start_hole: Mapped[int]
    end_hole: Mapped[int]
    team_a_player_ids: Mapped[list] = mapped_column(JSON)
    team_b_player_ids: Mapped[list] = mapped_column(JSON)
    base_stake_per_player: Mapped[int] = mapped_column(BigInteger)


class PvPBet(Base):
    __tablename__ = "pvp_bets"
    __table_args__ = (UniqueConstraint("flight_id", "pair_low_id", "pair_high_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    flight_id: Mapped[int] = mapped_column(ForeignKey("flights.id"), index=True)
    player_a_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    player_b_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    pair_low_id: Mapped[int]
    pair_high_id: Mapped[int]
    stake_per_hole: Mapped[int] = mapped_column(BigInteger)
    give_mode: Mapped[str] = mapped_column(String(8))
    give_receiver_id: Mapped[int | None] = mapped_column(ForeignKey("players.id"))
    status: Mapped[str] = mapped_column(String(12))


class Settlement(Base):
    __tablename__ = "settlements"
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), primary_key=True)
    group_result: Mapped[dict] = mapped_column(JSON)
    private_pvp: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class MatchNotification(Base):
    __tablename__ = "match_notifications"
    __table_args__ = (UniqueConstraint("match_day_id", "event"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    match_day_id: Mapped[int] = mapped_column(ForeignKey("match_days.id"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    delivered_at: Mapped[datetime | None]
    next_attempt_at: Mapped[datetime] = mapped_column(default=utcnow)
    attempts: Mapped[int] = mapped_column(default=0)


class PropShare(Base):
    __tablename__ = "prop_shares"
    prop_bet_id: Mapped[int] = mapped_column(ForeignKey("prop_bets.id"), primary_key=True)
    token: Mapped[str] = mapped_column(String(48), unique=True)


class TeamPress(Base):
    __tablename__ = "team_bet_presses"
    id: Mapped[int] = mapped_column(primary_key=True)
    team_bet_id: Mapped[int] = mapped_column(ForeignKey("team_bets.id"), index=True)
    requesting_side: Mapped[str] = mapped_column(String(1))
    approving_side: Mapped[str] = mapped_column(String(1))
    requesting_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    approving_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    status: Mapped[str] = mapped_column(String(10), default="PENDING")
    scope: Mapped[str] = mapped_column(String(16))
    start_hole: Mapped[int]
    end_hole: Mapped[int]
    stake_per_player: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    closes_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]


class PvPPress(Base):
    __tablename__ = "pvp_bet_presses"
    id: Mapped[int] = mapped_column(primary_key=True)
    pvp_bet_id: Mapped[int] = mapped_column(ForeignKey("pvp_bets.id"), index=True)
    requesting_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    approving_player_id: Mapped[int] = mapped_column(ForeignKey("players.id"))
    status: Mapped[str] = mapped_column(String(10), default="PENDING")
    scope: Mapped[str] = mapped_column(String(16))
    start_hole: Mapped[int]
    end_hole: Mapped[int]
    stake_per_hole: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    closes_at: Mapped[datetime]
    decided_at: Mapped[datetime | None]
