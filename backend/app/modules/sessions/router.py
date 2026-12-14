"""Sessions and kids mode (UC-05, UC-10, UC-11; approved 2026-12-01).

- POST   /api/v1/sessions                 start from a ready lesson
- GET    /api/v1/sessions/active          the open session, if any (to resume)
- PATCH  /api/v1/sessions/{id}            pause/resume, robot off/on, slide
- POST   /api/v1/sessions/{id}/end        end (idempotent)
- POST   /api/v1/sessions/{id}/errors     log a technical error code
- POST   /api/v1/me/kids-mode-pin/verify  unlock kids mode (rate limited)
"""

import time
from collections import defaultdict, deque
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from starlette.concurrency import run_in_threadpool

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.lessons.service import LESSON_NOT_FOUND
from app.modules.sessions.repository import SessionRepository
from app.modules.sessions.schemas import (
    ActiveSession,
    ErrorEvent,
    PinCheck,
    PinResult,
    SessionOut,
    SessionStart,
    SessionUpdate,
)
from app.modules.teachers.pin import verify_pin
from app.shared.errors.exceptions import (
    ConflictError,
    NotFoundError,
    TooManyAttemptsError,
    ValidationFailedError,
)

router = APIRouter(tags=["sessions"])

SESSION_NOT_FOUND = "الجلسة غير موجودة"


def get_repo(db: TeacherDatabase = Depends(get_teacher_database)) -> SessionRepository:
    return SessionRepository(db)


@router.post("/api/v1/sessions", response_model=SessionOut, status_code=status.HTTP_201_CREATED, summary="Start a session")
async def start_session(data: SessionStart, repo: SessionRepository = Depends(get_repo)) -> SessionOut:
    info = await repo.lesson_start_info(data.lesson_id)
    if info is None:
        raise NotFoundError(LESSON_NOT_FOUND)
    if not info["ready"]:
        raise ValidationFailedError(
            "الدرس غير جاهز، أضيفي له شرائح أولاً", details=[{"field": "lesson_id", "type": "not_ready"}]
        )
    if not info["has_pin"]:
        raise ValidationFailedError(
            "ضعي رمز قفل وضع الأطفال من الإعدادات قبل بدء الحلقة",
            details=[{"field": "kids_mode_pin", "type": "required"}],
        )
    row = await repo.start(data.lesson_id, data.run_mode, info["first_slide"])
    if row is None:
        raise ConflictError(
            "لديكِ حلقة مفتوحة، أكمليها أو أنهيها أولاً", details=[{"field": "session", "type": "already_active"}]
        )
    return SessionOut(**row)


@router.get("/api/v1/sessions/active", response_model=ActiveSession, summary="My open session, if any")
async def active_session(repo: SessionRepository = Depends(get_repo)) -> ActiveSession:
    row = await repo.active()
    return ActiveSession(session=SessionOut(**row) if row else None)


@router.patch("/api/v1/sessions/{session_id}", response_model=SessionOut, summary="Control an open session")
async def update_session(
    session_id: UUID, data: SessionUpdate, repo: SessionRepository = Depends(get_repo)
) -> SessionOut:
    current = await repo.get(session_id)
    if current is None:
        raise NotFoundError(SESSION_NOT_FOUND)
    if current["state"] == "ended":
        raise ConflictError("الحلقة منتهية", details=[{"field": "state", "type": "ended"}])
    values: dict = {}
    events: list[str] = []
    if data.state is not None and data.state != current["state"]:
        values["state"] = data.state
        events.append("paused" if data.state == "paused" else "resumed")
    if data.ai_enabled is not None and data.ai_enabled != current["ai_enabled"]:
        values["ai_enabled"] = data.ai_enabled
        events.append("ai_resumed" if data.ai_enabled else "ai_stopped")
    if data.current_slide_id is not None and data.current_slide_id != current["current_slide_id"]:
        if not await repo.slide_in_lesson(data.current_slide_id, current["lesson_id"]):
            raise ValidationFailedError(
                "الشريحة ليست من درس الحلقة", details=[{"field": "current_slide_id", "type": "not_in_lesson"}]
            )
        values["current_slide_id"] = data.current_slide_id
        events.append("activity_changed")
    if not values:
        return SessionOut(**current)
    row = await repo.update(session_id, values, events)
    if row is None:
        raise ConflictError("الحلقة منتهية", details=[{"field": "state", "type": "ended"}])
    return SessionOut(**row)


@router.post("/api/v1/sessions/{session_id}/end", response_model=SessionOut, summary="End a session")
async def end_session(session_id: UUID, repo: SessionRepository = Depends(get_repo)) -> SessionOut:
    row = await repo.end(session_id)
    if row is None:
        raise NotFoundError(SESSION_NOT_FOUND)
    return SessionOut(**row)


@router.post(
    "/api/v1/sessions/{session_id}/errors", status_code=status.HTTP_204_NO_CONTENT, summary="Log a technical error code"
)
async def log_error(session_id: UUID, data: ErrorEvent, repo: SessionRepository = Depends(get_repo)) -> Response:
    if not await repo.log_error(session_id, data.code):
        raise NotFoundError(SESSION_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------- kids-mode PIN
class PinGuard:
    """At most MAX_FAILS wrong PINs per teacher in LOCK_SECONDS (in memory)."""

    MAX_FAILS = 5
    LOCK_SECONDS = 300

    def __init__(self) -> None:
        self._fails: dict[UUID, deque[float]] = defaultdict(deque)

    def _recent(self, teacher_id: UUID) -> deque[float]:
        fails, now = self._fails[teacher_id], time.monotonic()
        while fails and now - fails[0] >= self.LOCK_SECONDS:
            fails.popleft()
        return fails

    def check(self, teacher_id: UUID) -> None:
        if len(self._recent(teacher_id)) >= self.MAX_FAILS:
            raise TooManyAttemptsError()

    def failed(self, teacher_id: UUID) -> int:
        fails = self._recent(teacher_id)
        fails.append(time.monotonic())
        return max(0, self.MAX_FAILS - len(fails))

    def passed(self, teacher_id: UUID) -> None:
        self._fails.pop(teacher_id, None)


def get_pin_guard(request: Request) -> PinGuard:
    return request.app.state.pin_guard


@router.post("/api/v1/me/kids-mode-pin/verify", response_model=PinResult, summary="Check the kids-mode PIN")
async def verify_kids_pin(
    data: PinCheck, repo: SessionRepository = Depends(get_repo), guard: PinGuard = Depends(get_pin_guard)
) -> PinResult:
    teacher_id = repo._teacher_id
    guard.check(teacher_id)
    stored = await repo.pin_hash()
    if stored is None:
        raise ValidationFailedError("لا يوجد رمز قفل محفوظ", details=[{"field": "kids_mode_pin", "type": "required"}])
    if await run_in_threadpool(verify_pin, data.pin, stored):
        guard.passed(teacher_id)
        return PinResult(ok=True, attempts_left=PinGuard.MAX_FAILS)
    return PinResult(ok=False, attempts_left=guard.failed(teacher_id))
