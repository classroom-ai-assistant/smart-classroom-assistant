"""Daily schedule (M-09, FR-055..FR-064). Times are the kindergarten's local
clock (no time zone). Two of start / end / duration are enough (FR-056)."""

from datetime import date, datetime, time, timedelta

Day = date  # field names below shadow the type
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

KidsAlert = Literal["none", "tone", "voice"]
Color = Literal["peach", "butter", "mint", "sky", "pink", "lavender", "cream"]
Character = Literal["arnoub", "dobdoub", "qotqot", "boumah", "layan", "fahad"]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Icon = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]
Duration = Annotated[int, Field(ge=1, le=12 * 60)]


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def _plus(t: time, minutes: int) -> time:
    return (datetime.combine(date.min, t) + timedelta(minutes=minutes)).time()


def resolve_times(start: time | None, end: time | None, duration: int | None) -> tuple[time, time]:
    """FR-056: the third value from the other two. Raises ValueError (DR-06) when it cannot be one day."""
    if start and end:
        pass
    elif start and duration:
        if _minutes(start) + duration >= 24 * 60:
            raise ValueError("يجب أن ينتهي النشاط في اليوم نفسه")
        end = _plus(start, duration)
    elif end and duration:
        if _minutes(end) - duration < 0:
            raise ValueError("يجب أن يبدأ النشاط في اليوم نفسه")
        start = _plus(end, -duration)
    else:
        raise ValueError("اكتبي اثنين من: البداية، النهاية، المدة")
    assert start is not None and end is not None
    start, end = start.replace(second=0, microsecond=0), end.replace(second=0, microsecond=0)
    if end <= start:
        raise ValueError("يجب أن يكون وقت النهاية بعد البداية")
    return start, end


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Look(_Strict):
    lesson_id: UUID | None = None
    story_id: UUID | None = None
    alert_lead_minutes: int | None = Field(default=5, ge=0, le=60)  # None = no alert for the teacher
    kids_alert: KidsAlert = "tone"
    kids_phrase: Phrase | None = None
    icon: Icon | None = None
    character: Character | None = None
    color: Color = "sky"


MAX_REPEAT_DAYS = 26 * 7  # half a year
MAX_OCCURRENCES = 200


class Repeat(_Strict):
    """Weekly repeat: weekdays as in JavaScript (0 = Sunday … 6 = Saturday), until a date (inclusive)."""

    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(min_length=1, max_length=7)
    until: Day


def js_weekday(d: date) -> int:
    return (d.weekday() + 1) % 7


def occurrences(first: date, repeat: "Repeat | None") -> list[date]:
    """The days a (repeating) activity happens, starting at `first`."""
    if repeat is None:
        return [first]
    if repeat.until < first:
        raise ValueError("يجب أن يكون تاريخ نهاية التكرار بعد اليوم الأول")
    if (repeat.until - first).days > MAX_REPEAT_DAYS:
        raise ValueError("مدة التكرار ٦ أشهر كحد أقصى")
    days = set(repeat.weekdays)
    out = [first + timedelta(days=k) for k in range((repeat.until - first).days + 1) if js_weekday(first + timedelta(days=k)) in days]
    if not out:
        raise ValueError("لا يوجد أي يوم بين التاريخين يطابق الأيام المختارة")
    return out[:MAX_OCCURRENCES]


class ScheduleCreate(_Look):
    title: Title
    date: Day
    start_time: time | None = None
    end_time: time | None = None
    duration_minutes: Duration | None = None
    repeat: Repeat | None = None
    confirm_overlap: bool = False  # FR-059: the teacher saves anyway

    @model_validator(mode="after")
    def _check(self) -> "ScheduleCreate":
        if self.lesson_id and self.story_id:
            raise ValueError("اربطي النشاط بدرس أو حكاية، وليس بكليهما")
        self.start_time, self.end_time = resolve_times(self.start_time, self.end_time, self.duration_minutes)
        occurrences(self.date, self.repeat)  # validate early
        return self


class ScheduleUpdate(_Strict):
    title: Title | None = None
    date: Day | None = None
    start_time: time | None = None
    end_time: time | None = None
    duration_minutes: Duration | None = None
    lesson_id: UUID | None = None
    story_id: UUID | None = None
    alert_lead_minutes: int | None = Field(default=None, ge=0, le=60)
    kids_alert: KidsAlert | None = None
    kids_phrase: Phrase | None = None
    icon: Icon | None = None
    character: Character | None = None
    color: Color | None = None
    confirm_overlap: bool = False

    @model_validator(mode="after")
    def _check(self) -> "ScheduleUpdate":
        fields = self.model_fields_set - {"confirm_overlap"}
        if not fields:
            raise ValueError("no fields to update")
        for name in fields & {"title", "date", "kids_alert", "color"}:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        if self.lesson_id and self.story_id:
            raise ValueError("اربطي النشاط بدرس أو حكاية، وليس بكليهما")
        return self


class ScheduleOut(BaseModel):
    id: UUID
    title: str
    date: Day
    start_time: time
    end_time: time
    duration_minutes: int
    lesson_id: UUID | None
    lesson_title: str | None = None
    lesson_ready: bool | None = None
    story_id: UUID | None
    story_title: str | None = None
    story_approved: bool | None = None
    alert_lead_minutes: int | None
    kids_alert: str
    kids_phrase: str | None
    icon: str | None
    character: str | None
    color: str
    series_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class ScheduleDay(BaseModel):
    date: Day
    items: list[ScheduleOut]


class ScheduleRange(BaseModel):
    start: Day
    end: Day
    items: list[ScheduleOut]


Scope = Literal["one", "following"]
