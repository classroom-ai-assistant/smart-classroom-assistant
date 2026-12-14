"""الجدول اليومي — /api/v1/schedule (UC-04).

Alerts (UC-12) run in the browser while the platform is open (G-10); the
server only stores the plan. Nothing ever starts by itself (BRL-13)."""

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, Query, Response, status

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.schedule.repository import ScheduleRepository
from app.modules.schedule.schemas import (
    ScheduleCreate,
    ScheduleDay,
    ScheduleOut,
    ScheduleRange,
    ScheduleUpdate,
    Scope,
    occurrences,
    resolve_times,
)
from app.shared.errors.exceptions import AppError, NotFoundError, ValidationFailedError

router = APIRouter(prefix="/api/v1/schedule", tags=["daily schedule"])
ITEM_NOT_FOUND = "النشاط غير موجود في جدولك"


class ScheduleConflictError(AppError):
    """FR-059 / ERR-11: overlapping times. The teacher may save anyway (confirm_overlap)."""

    status_code = 409
    code = "schedule_conflict"
    message = "الوقت متداخل مع نشاط آخر"


def get_repo(db: TeacherDatabase = Depends(get_teacher_database)) -> ScheduleRepository:
    return ScheduleRepository(db)


def _conflict_error(found: list[dict[str, Any]]) -> ScheduleConflictError:
    return ScheduleConflictError(details=[
        {"field": "start_time", "type": "overlap", "id": str(r["id"]), "title": r["title"],
         "date": r["date"].isoformat() if r.get("date") else None,
         "start_time": r["start_time"].strftime("%H:%M"), "end_time": r["end_time"].strftime("%H:%M")}
        for r in found
    ])


async def _conflicts(repo: ScheduleRepository, values: dict[str, Any], exclude: UUID | None, confirmed: bool) -> None:
    if confirmed:
        return
    found = await repo.overlaps(values["date"], values["start_time"], values["end_time"], exclude)
    if found:
        raise _conflict_error(found)


def _bad_link(exc: asyncpg.ForeignKeyViolationError) -> ValidationFailedError:
    field = "story_id" if "story" in (exc.constraint_name or "") else "lesson_id"
    return ValidationFailedError("الدرس أو الحكاية ليسا من مكتبتك", details=[{"field": field, "type": "not_found"}])


async def _out(repo: ScheduleRepository, item_id: UUID) -> ScheduleOut:
    row = await repo.get(item_id)
    if row is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    return ScheduleOut(**row)


@router.get("", response_model=ScheduleDay, summary="A day's schedule in time order")
async def get_day(day: date = Query(alias="date"), repo: ScheduleRepository = Depends(get_repo)) -> ScheduleDay:
    return ScheduleDay(date=day, items=[ScheduleOut(**r) for r in await repo.day(day)])


MAX_RANGE_DAYS = 42


@router.get("/range", response_model=ScheduleRange, summary="Activities from one day to another (calendar week or month)")
async def get_range(
    start: date = Query(alias="from"), end: date = Query(alias="to"), repo: ScheduleRepository = Depends(get_repo)
) -> ScheduleRange:
    if end < start or (end - start).days > MAX_RANGE_DAYS:
        raise ValidationFailedError("يجب أن تكون المدة ٦ أسابيع أو أقل", details=[{"field": "to", "type": "range"}])
    return ScheduleRange(start=start, end=end, items=[ScheduleOut(**r) for r in await repo.range(start, end)])


@router.post("", response_model=ScheduleOut, status_code=status.HTTP_201_CREATED, summary="Add an activity (once or every week)")
async def add_item(data: ScheduleCreate, repo: ScheduleRepository = Depends(get_repo)) -> ScheduleOut:
    values = data.model_dump(exclude={"duration_minutes", "confirm_overlap", "repeat"})
    days = occurrences(data.date, data.repeat)
    if not data.confirm_overlap:
        found = await repo.overlaps_many([(d, data.start_time, data.end_time) for d in days], [])  # type: ignore[misc]
        if found:
            raise _conflict_error(found)
    series = uuid4() if data.repeat else None
    rows = [{**values, "date": d, **({"series_id": series} if series else {})} for d in days]
    try:
        ids = await repo.create_many(rows)
    except asyncpg.ForeignKeyViolationError as exc:
        raise _bad_link(exc) from exc
    return await _out(repo, ids[0])


@router.patch("/{item_id}", response_model=ScheduleOut, summary="Edit, move or re-time an activity (this day, or this and the following)")
async def update_item(
    item_id: UUID, data: ScheduleUpdate, scope: Scope = "one", repo: ScheduleRepository = Depends(get_repo)
) -> ScheduleOut:
    current = await repo.get(item_id)
    if current is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    if scope == "following" and current["series_id"]:
        return await _update_following(repo, current, data)
    fields = data.model_fields_set - {"confirm_overlap", "duration_minutes"}
    values: dict[str, Any] = {f: getattr(data, f) for f in fields}
    timing = {"start_time", "end_time", "duration_minutes"} & data.model_fields_set
    if timing or "date" in fields:
        start = data.start_time if "start_time" in timing else None
        end = data.end_time if "end_time" in timing else None
        duration = data.duration_minutes if "duration_minutes" in timing else None
        # keep what was not sent: moving the start keeps the length, a new end keeps the start
        if start and not end and not duration:
            duration = current["duration_minutes"]
        elif (end and not start and not duration) or (duration and not start and not end):
            start = current["start_time"]
        elif not timing:
            start, end = current["start_time"], current["end_time"]
        try:
            values["start_time"], values["end_time"] = resolve_times(start, end, duration)
        except ValueError as exc:
            raise ValidationFailedError(str(exc), details=[{"field": "end_time", "type": "invalid_time"}]) from exc
        merged = {"date": values.get("date", current["date"]), "start_time": values["start_time"], "end_time": values["end_time"]}
        await _conflicts(repo, merged, item_id, data.confirm_overlap)
    if values.get("lesson_id"):
        values["story_id"] = None  # one link at a time
    if values.get("story_id"):
        values["lesson_id"] = None
    try:
        await repo.update(item_id, values)
    except asyncpg.ForeignKeyViolationError as exc:
        raise _bad_link(exc) from exc
    return await _out(repo, item_id)


async def _update_following(repo: ScheduleRepository, current: dict[str, Any], data: ScheduleUpdate) -> ScheduleOut:
    """Same change on this day and the following days of the series (the date itself is not moved)."""
    if "date" in data.model_fields_set:
        raise ValidationFailedError("نقل التاريخ يكون ليوم واحد فقط", details=[{"field": "date", "type": "series"}])
    rows = await repo.series_from(current["series_id"], current["date"])
    fields = data.model_fields_set - {"confirm_overlap", "duration_minutes", "start_time", "end_time"}
    values: dict[str, Any] = {f: getattr(data, f) for f in fields}
    timing = {"start_time", "end_time", "duration_minutes"} & data.model_fields_set
    if timing:
        start = data.start_time or (None if data.end_time and data.duration_minutes else current["start_time"])
        end = data.end_time if "end_time" in timing else None
        duration = data.duration_minutes if "duration_minutes" in timing else (None if end else current["duration_minutes"])
        try:
            values["start_time"], values["end_time"] = resolve_times(start, end, duration)
        except ValueError as exc:
            raise ValidationFailedError(str(exc), details=[{"field": "end_time", "type": "invalid_time"}]) from exc
        if not data.confirm_overlap:
            found = await repo.overlaps_many([(r["date"], values["start_time"], values["end_time"]) for r in rows], [r["id"] for r in rows])
            if found:
                raise _conflict_error(found)
    if values.get("lesson_id"):
        values["story_id"] = None
    if values.get("story_id"):
        values["lesson_id"] = None
    try:
        await repo.update_many([r["id"] for r in rows], values)
    except asyncpg.ForeignKeyViolationError as exc:
        raise _bad_link(exc) from exc
    return await _out(repo, current["id"])


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove an activity (this day, or this and the following)")
async def delete_item(item_id: UUID, scope: Scope = "one", repo: ScheduleRepository = Depends(get_repo)) -> Response:
    current = await repo.get(item_id)
    if current is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    if scope == "following" and current["series_id"]:
        await repo.delete_many([r["id"] for r in await repo.series_from(current["series_id"], current["date"])])
    elif not await repo.delete(item_id):
        raise NotFoundError(ITEM_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
