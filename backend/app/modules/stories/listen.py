"""J-10: the children answer a story question by voice (same trial rules as
lessons: audio is turned into text and thrown away; nothing is stored or
logged except size-based usage).

POST /api/v1/stories/{id}/scenes/{scene_id}/listen   the scene's question
POST /api/v1/stories/{id}/closing/{index}/listen     a «وش تعلمنا؟» question

Prediction and reflection questions have no wrong answer ("heard"); a
comprehension question is matched against its expected answers and its
correct picture choices.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Request

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.ai.deps import AiRateLimiter
from app.modules.listening.client import Transcriber
from app.modules.listening.matching import match
from app.modules.listening.router import (
    AUDIO_TYPES,
    ListenResult,
    _read_audio,
    get_listen_limiter,
    get_transcriber,
    record_transcription,
)
from app.modules.stories.schemas import OPEN_TYPES
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.shared.errors.exceptions import NotFoundError, ValidationFailedError

router = APIRouter(prefix="/api/v1/stories/{story_id}", tags=["stories (listening)"])
_BODY = {"requestBody": {"content": {t: {"schema": {"type": "string", "format": "binary"}} for t in sorted(AUDIO_TYPES)}, "required": True}}


def expected_of(question: dict[str, Any]) -> list[str]:
    words = [str(a) for a in question.get("expected_answers") or [] if str(a).strip()]
    words += [str(c.get("label")) for c in question.get("choices") or [] if isinstance(c, dict) and c.get("correct") and c.get("label")]
    return list(dict.fromkeys(words))[:20]


async def _judge(
    question: dict[str, Any], request: Request, teacher_id: UUID,
    transcriber: Transcriber, limiter: AiRateLimiter, ledger: UsageLedger,
) -> ListenResult:
    audio, mime = await _read_audio(request)
    limiter.check(teacher_id)
    await ledger.check()
    expected = expected_of(question)
    heard = await transcriber.transcribe(audio, mime, expected)
    await record_transcription(request, ledger, len(audio))
    extra = {"hint": question.get("hint")}
    if not heard:
        return ListenResult(result="silent", heard="", **extra)
    if question.get("type") in OPEN_TYPES or not expected:
        return ListenResult(result="heard", heard=heard, **extra)
    found = match(heard, expected)
    return ListenResult(result="correct" if found else "wrong", heard=heard, matched=found, **extra)


@router.post("/scenes/{scene_id}/listen", response_model=ListenResult, summary="Hear the children's answer to a scene question (not stored)", openapi_extra=_BODY)
async def listen_scene(
    story_id: UUID, scene_id: UUID, request: Request,
    db: TeacherDatabase = Depends(get_teacher_database),
    transcriber: Transcriber = Depends(get_transcriber),
    limiter: AiRateLimiter = Depends(get_listen_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> ListenResult:
    async with db.transaction() as conn:
        found = await conn.fetchrow(
            "select interaction from public.story_scenes where id = $1 and story_id = $2 and teacher_id = $3",
            scene_id, story_id, db.teacher.id,
        )
    if found is None:
        raise NotFoundError("المشهد غير موجود")
    question = found["interaction"]
    if not isinstance(question, dict) or question.get("kind") != "question":
        raise ValidationFailedError("لا يوجد سؤال في المشهد", details=[{"field": "interaction", "type": "no_question"}])
    return await _judge(question, request, db.teacher.id, transcriber, limiter, ledger)


@router.post("/closing/{index}/listen", response_model=ListenResult, summary="Hear the children's answer to a closing question (not stored)", openapi_extra=_BODY)
async def listen_closing(
    story_id: UUID, request: Request, index: int = Path(ge=0, le=4),
    db: TeacherDatabase = Depends(get_teacher_database),
    transcriber: Transcriber = Depends(get_transcriber),
    limiter: AiRateLimiter = Depends(get_listen_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> ListenResult:
    async with db.transaction() as conn:
        questions = await conn.fetchval(
            "select closing_questions from public.stories where id = $1 and teacher_id = $2", story_id, db.teacher.id
        )
    if questions is None:
        raise NotFoundError("الحكاية غير موجودة")
    if index >= len(questions) or not isinstance(questions[index], dict):
        raise NotFoundError("السؤال غير موجود")
    return await _judge(questions[index], request, db.teacher.id, transcriber, limiter, ledger)
