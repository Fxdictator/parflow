from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
RSVP = Literal["PLAYING", "MAYBE", "OUT"]


class RSVPInput(BaseModel):
    status: RSVP


class GuestInput(BaseModel):
    display_name: Name


class MatchInput(BaseModel):
    title: Name
    scheduled_date: date
    course_id: int


class CourseHoleInput(BaseModel):
    par: Literal[3, 4, 5]
    is_give_2: bool = False
    is_give_4: bool = False


class CourseInput(BaseModel):
    name: Name
    is_active: bool = True
    holes: Annotated[list[CourseHoleInput], Field(min_length=18, max_length=18)]

    @model_validator(mode="after")
    def give_holes(self):
        if sum(hole.is_give_2 for hole in self.holes) != 2 or sum(hole.is_give_4 for hole in self.holes) != 4:
            raise ValueError("Select two Give 2 holes and four Give 4 holes")
        return self


class FlightInput(BaseModel):
    player_ids: Annotated[list[int], Field(min_length=1, max_length=6)]
    scorekeeper_id: int


class FlightAssignments(BaseModel):
    flights: Annotated[list[FlightInput], Field(min_length=1)]


class ScoreInput(BaseModel):
    operation_id: UUID
    flight_id: int
    player_id: int
    hole_number: Annotated[int, Field(ge=1, le=18)]
    strokes: Annotated[int, Field(strict=True, ge=1, le=10000)]
    expected_version: Annotated[int, Field(strict=True, ge=0)]


class HandicapThresholds(BaseModel):
    good_max: Annotated[float, Field(ge=-90, le=300)]
    medium_max: Annotated[float, Field(ge=-90, le=300)]

    @model_validator(mode="after")
    def ordered_thresholds(self):
        if self.good_max >= self.medium_max:
            raise ValueError("The Good cutoff must be lower than the Medium cutoff")
        return self
