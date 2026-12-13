from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, model_validator

HoleNumber = Annotated[int, Field(ge=1, le=18)]
def integer_mmk(value):
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        return int(value)
    return value


Money = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1), BeforeValidator(integer_mmk)]
Odds = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=6, le=100)]
Comparison = Literal["AT_LEAST", "STRICTLY_GREATER"]


class PropInput(BaseModel):
    tier: Literal["BIRDIE", "PAR", "BOGEY"]
    target_count: Annotated[int, Field(ge=0, le=36)]
    default_comparison: Comparison = "AT_LEAST"
    birdie_counts_as_two: bool = False
    default_odds_multiplier: Odds = Decimal(1)
    max_total_stake: Money | None = None
    start_hole: HoleNumber = 1
    end_hole: HoleNumber = 18
    parent_prop_bet_id: int | None = None
    window_minutes: Annotated[int, Field(ge=1, le=240)] = 15

    @model_validator(mode="after")
    def valid_range(self):
        if self.start_hole > self.end_hole:
            raise ValueError("The last hole must be at or after the first")
        if self.birdie_counts_as_two and self.tier != "PAR":
            raise ValueError("Birdie = 2 is only available for Par props")
        if self.parent_prop_bet_id is None and (self.start_hole, self.end_hole) != (1, 18):
            raise ValueError("An original prop covers holes 1–18")
        maximum = (self.end_hole - self.start_hole + 1) * (2 if self.birdie_counts_as_two else 1)
        if self.target_count + (self.default_comparison == "STRICTLY_GREATER") > maximum:
            raise ValueError("The starting target must be reachable")
        return self


class EntryInput(BaseModel):
    stake_amount: Money
    counter: bool = False
    comparison: Comparison | None = None
    odds: Odds | None = None


class DecisionInput(BaseModel):
    accept: bool


class AmendmentInput(BaseModel):
    effective_from_hole: HoleNumber
    birdie_counts_as_two: bool
    adjusted_odds_multiplier: Odds


class TeamInput(BaseModel):
    start_hole: HoleNumber = 1
    end_hole: HoleNumber = 18
    team_a_player_ids: Annotated[list[int], Field(min_length=1, max_length=6)]
    team_b_player_ids: Annotated[list[int], Field(min_length=1, max_length=6)]
    base_stake_per_player: Money

    @model_validator(mode="after")
    def valid_teams(self):
        members = self.team_a_player_ids + self.team_b_player_ids
        if len(members) != len(set(members)):
            raise ValueError("Each player can appear on only one team")
        if self.start_hole > self.end_hole:
            raise ValueError("The last hole must be at or after the first")
        return self


class PvPInput(BaseModel):
    opponent_id: int
    stake_per_hole: Money
    give_mode: Literal["NONE", "GIVE_2", "GIVE_4"] = "NONE"
    give_receiver_id: int | None = None


class StartHoleInput(BaseModel):
    hole_number: HoleNumber


class PressInput(BaseModel):
    scope: Literal["SINGLE_HOLE", "REMAINING_HOLES"]
    start_hole: HoleNumber
    stake: Money | None = None
