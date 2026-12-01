"""Sessions on slides (approved 2026-12-01). Positions and states only:
nothing about any child and no spoken content is ever stored here."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

RunMode = Literal["teacher_device", "class_screen", "robot"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionStart(_Strict):
    lesson_id: UUID
    run_mode: RunMode


class SessionUpdate(_Strict):
    """Only the fields sent are changed; each change is logged as an event."""

    state: Literal["running", "paused"] | None = None
    ai_enabled: bool | None = None  # FR-068: stop / resume the robot with one command
    current_slide_id: UUID | None = None


class SessionOut(BaseModel):
    id: UUID
    lesson_id: UUID | None
    lesson_title: str | None
    run_mode: RunMode
    state: Literal["running", "paused", "ended"]
    ai_enabled: bool
    current_slide_id: UUID | None
    started_at: datetime
    ended_at: datetime | None
    updated_at: datetime


class ActiveSession(BaseModel):
    session: SessionOut | None


class ErrorEvent(_Strict):
    """A technical problem seen on the device (FR-073). Code only, no text."""

    code: Annotated[str, StringConstraints(pattern=r"^(ERR|T)-[0-9]{2}$")]


class PinCheck(_Strict):
    pin: Annotated[str, StringConstraints(pattern=r"^[0-9]{4,6}$")]


class PinResult(BaseModel):
    ok: bool
    attempts_left: int
