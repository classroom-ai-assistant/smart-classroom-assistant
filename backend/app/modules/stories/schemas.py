"""Stories (الحكايات), approved 2026-12-02. Shapes mirror the DB CHECKs."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.modules.pages.layout import CHARACTERS, Layout

AgeGroup = Literal["age_3_4", "age_4_5", "age_5_6", "mixed_3_6"]
Kind = Literal["animated", "video"]
Effect = Literal[
    "none", "rain", "snow", "stars", "leaves", "bubbles", "hearts", "sparkles",
    "fireflies", "confetti", "clouds", "wind", "magic", "night",
]
EFFECTS = (
    "none", "rain", "snow", "stars", "leaves", "bubbles", "hearts", "sparkles",
    "fireflies", "confetti", "clouds", "wind", "magic", "night",
)
Camera = Literal["none", "zoom_in", "zoom_out", "pan_left", "pan_right"]
Transition = Literal["none", "fade", "page_turn", "slide"]
InteractionKind = Literal["question", "chant", "action"]

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Moral = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Prompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Answer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Hint = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Narration = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]

MAX_SCENES = 30
MAX_CUES = 40


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# J-10: what a question asks for. Prediction and reflection have no wrong answer.
QuestionType = Literal["prediction", "comprehension", "reflection"]
OPEN_TYPES = frozenset({"prediction", "reflection"})


class Choice(_Strict):
    """A picture answer the children point at: a word with an emoji or one of the app's characters."""

    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    emoji: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8)] | None = None
    character: Literal[CHARACTERS] | None = None  # type: ignore[valid-type]
    correct: bool = False
    goto: UUID | None = None  # J-11: this answer leads to that scene of the same story


Choices = Annotated[list[Choice], Field(min_length=2, max_length=4)]


def _check_choices(kind: str, qtype: str | None, choices: list[Choice] | None) -> None:
    if not choices:
        return
    if kind != "question":
        raise ValueError("choices are for questions only")
    if any(c.goto for c in choices):
        return  # a path choice: every answer is right, it only picks where the story goes
    if qtype not in OPEN_TYPES and not any(c.correct for c in choices):
        raise ValueError("mark the right choice")


class Interaction(_Strict):
    """At the end of a scene: a question, «قولوا معي», or a movement («صفّقوا»)."""

    kind: InteractionKind
    prompt: Prompt
    expected_answers: list[Answer] = Field(default_factory=list, max_length=10)
    hint: Hint | None = None
    type: QuestionType | None = None
    choices: Choices | None = None

    @model_validator(mode="after")
    def _choices(self) -> "Interaction":
        _check_choices(self.kind, self.type, self.choices)
        return self


class ClosingQuestion(_Strict):
    """«وش تعلمنا؟» — asked after the story ends."""

    question: Prompt
    expected_answers: list[Answer] = Field(default_factory=list, max_length=10)
    hint: Hint | None = None
    type: QuestionType | None = None
    choices: Choices | None = None

    @model_validator(mode="after")
    def _choices(self) -> "ClosingQuestion":
        if any(c.goto for c in self.choices or []):
            raise ValueError("closing questions cannot change the path")
        _check_choices("question", self.type, self.choices)
        return self


ClosingQuestions = Annotated[list[ClosingQuestion], Field(max_length=5)]


class StoryCreate(_Strict):
    title: Title
    moral: Moral | None = None
    age_group: AgeGroup = "mixed_3_6"
    kind: Kind
    origin: Literal["manual", "ai"] = "manual"
    closing_questions: ClosingQuestions = Field(default_factory=list)
    bible: dict[str, Any] | None = None  # J-8: the reviewed plan (validated as StoryPlan by the router)


class StoryUpdate(_Strict):
    title: Title | None = None
    moral: Moral | None = None
    age_group: AgeGroup | None = None
    video_asset_id: UUID | None = None
    cover_asset_id: UUID | None = None
    closing_questions: ClosingQuestions | None = None
    bible: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check(self) -> "StoryUpdate":
        if not self.model_fields_set:
            raise ValueError("no fields to update")
        for name in self.model_fields_set & {"title", "age_group", "closing_questions"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class Beat(_Strict):
    """J-5: a picture of the scene appears when the narration reaches `part` (0 = start)."""

    element_id: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    part: int = Field(ge=0, le=10)


Beats = Annotated[list[Beat], Field(max_length=40)]


class SceneCreate(_Strict):
    layout: Layout = Field(default_factory=Layout)
    narration: Narration | None = None
    effect: Effect = "none"
    interaction: Interaction | None = None
    camera: Camera = "none"
    transition: Transition = "fade"
    beats: Beats = Field(default_factory=list)
    next_scene_id: UUID | None = None
    ends_story: bool = False
    position: int | None = Field(default=None, ge=0)


class SceneUpdate(_Strict):
    layout: Layout | None = None
    narration: Narration | None = None
    effect: Effect | None = None
    interaction: Interaction | None = None
    camera: Camera | None = None
    transition: Transition | None = None
    beats: Beats | None = None
    next_scene_id: UUID | None = None
    ends_story: bool | None = None

    @model_validator(mode="after")
    def _check(self) -> "SceneUpdate":
        if not self.model_fields_set:
            raise ValueError("no fields to update")
        for name in self.model_fields_set & {"layout", "effect", "camera", "transition", "beats", "ends_story"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class SceneOrder(_Strict):
    scene_ids: list[UUID] = Field(min_length=1, max_length=MAX_SCENES)


class CueCreate(_Strict):
    at_seconds: float = Field(ge=0, le=36000)
    kind: InteractionKind
    prompt: Prompt
    expected_answers: list[Answer] = Field(default_factory=list, max_length=10)
    hint: Hint | None = None


class CueUpdate(_Strict):
    at_seconds: float | None = Field(default=None, ge=0, le=36000)
    kind: InteractionKind | None = None
    prompt: Prompt | None = None
    expected_answers: list[Answer] | None = Field(default=None, max_length=10)
    hint: Hint | None = None

    @model_validator(mode="after")
    def _check(self) -> "CueUpdate":
        if not self.model_fields_set:
            raise ValueError("no fields to update")
        for name in self.model_fields_set - {"hint"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class SceneOut(BaseModel):
    id: UUID
    story_id: UUID
    order_index: int
    layout: dict
    narration: str | None
    effect: str
    interaction: dict | None
    camera: str = "none"
    transition: str = "fade"
    beats: list[dict] = []
    next_scene_id: UUID | None = None
    ends_story: bool = False
    created_at: datetime
    updated_at: datetime


class CueOut(BaseModel):
    id: UUID
    story_id: UUID
    at_seconds: float
    kind: str
    prompt: str
    expected_answers: list[str]
    hint: str | None


class StorySummary(BaseModel):
    id: UUID
    title: str
    moral: str | None
    age_group: AgeGroup
    kind: Kind
    approval_status: Literal["proposed", "approved", "rejected"]
    origin: Literal["manual", "ai"]
    approved_at: datetime | None
    cover_asset_id: UUID | None
    cover_path: str | None
    video_asset_id: UUID | None
    video_path: str | None
    scene_count: int
    cue_count: int
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class StoryDetail(StorySummary):
    closing_questions: list[dict]
    bible: dict[str, Any] | None = None
    scenes: list[SceneOut] = []
    cues: list[CueOut] = []


class StoryList(BaseModel):
    items: list[StorySummary]
    total: int
