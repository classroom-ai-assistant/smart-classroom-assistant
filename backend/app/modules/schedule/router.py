"""الجدول اليومي — /api/v1/schedule (UC-04).

Alerts (UC-12) run in the browser while the platform is open (G-10); the
server only stores the plan. Nothing ever starts by itself (BRL-13)."""

from datetime import date
from typing import Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Query, Response, status

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.schedule.repository import ScheduleRepository
from app.modules.schedule.schemas import (
    ScheduleCreate,
    ScheduleDay,
    ScheduleOut,
    ScheduleUpdate,
    resolve_times,
)
from app.shared.errors.exceptions import AppError, NotFoundError, ValidationFailedError

router = APIRouter(prefix="/api/v1/schedule", tags=["daily schedule"])
ITEM_NOT_FOUND = "النشاط غير موجود في جدولك"


class ScheduleConflictError(AppError):
    """FR-059 / ERR-11: overlapping times. The teacher may save anyway (confirm_overlap)."""

    status_code = 409
    code = "schedule_conflict"
    message = "الوقت متداخل مع نشاط ثاني"


def get_repo(db: TeacherDatabase = Depends(get_teacher_database)) -> ScheduleRepository:
    return ScheduleRepository(db)


async def _conflicts(repo: ScheduleRepository, values: dict[str, Any], exclude: UUID | None, confirmed: bool) -> None:
    if confirmed:
        return
    found = await repo.overlaps(values["date"], values["start_time"], values["end_time"], exclude)
    if found:
        raise ScheduleConflictError(details=[
            {"field": "start_time", "type": "overlap", "id": str(r["id"]), "title": r["title"],
             "start_time": r["start_time"].strftime("%H:%M"), "end_time": r["end_time"].strftime("%H:%M")}
            for r in found
        ])


def _bad_link(exc: asyncpg.ForeignKeyViolationError) -> ValidationFailedError:
    field = "story_id" if "story" in (exc.constraint_name or "") else "lesson_id"
    return ValidationFailedError("الدرس أو الحكاية مو من مكتبتك", details=[{"field": field, "type": "not_found"}])


async def _out(repo: ScheduleRepository, item_id: UUID) -> ScheduleOut:
    row = await repo.get(item_id)
    if row is None:
        raise NotFoundError(ITEM_NOT_FOUND)
    return ScheduleOut(**row)


@router.get("", response_model=ScheduleDay, summary="A day's schedule in time order")
async def get_day(day: date = Query(alias="date"), repo: ScheduleRepository = Depends(get_repo)) -> ScheduleDay:
    return ScheduleDay(date=day, items=[ScheduleOut(**r) for r in await repo.day(day)])


@router.post("", response_model=ScheduleOut, status_code=status.HTTP_201_CREATED, summary="Add an activity to a day")
async def add_item(data: ScheduleCreate, repo: ScheduleRepository = Depends(get_repo)) -> ScheduleOut:
    values = data.model_dump(exclude={"duration_minutes", "confirm_overlap"})
    await _conflicts(repo, values, None, data.confirm_overlap)
    try:
        item_id = await repo.create(values)
    except asyncpg.ForeignKeyViolationError as exc:
        raise _bad_link(exc) from exc
    return await _out(repo, item_id)


@router.patch("/{item_id}", response_model=ScheduleOut, summary="Edit, move or re-time an activity")
async def update_item(item_id: UUID, data: ScheduleUpdate, repo: ScheduleRepository = Depends(get_repo)) -> ScheduleOut:
    current = await repo.get(item_id)
    if current is None:
        raise NotFoundError(ITEM_NOT_FOUND)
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


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove an activity")
async def delete_item(item_id: UUID, repo: ScheduleRepository = Depends(get_repo)) -> Response:
    if not await repo.delete(item_id):
        raise NotFoundError(ITEM_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
