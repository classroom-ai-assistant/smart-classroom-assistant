"""Lesson cover made by AI (approved 2026-12-01).

POST /api/v1/lessons/{lesson_id}/cover/generate {notes?} -> image/webp bytes.
The picture is not stored here: like a Pixabay picture, the browser uploads
it to the teacher's private files (source "ai") and sets it as the cover, so
she can look at it first and try again.

Only the lesson title, topic and the teacher's optional note are sent, inside
a fixed child-safe style. No text in the picture (models misspell Arabic).
"""

import base64
import logging
from typing import Annotated, Literal, Protocol
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.security import CurrentTeacher, get_current_teacher
from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.ai.deps import AiRateLimiter
from app.modules.lessons.service import LESSON_NOT_FOUND
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.shared.errors.exceptions import (
    AiBusyError,
    AiFailedError,
    AiRateLimitedError,
    AiRejectedError,
    AiUnavailableError,
    NotFoundError,
)

logger = logging.getLogger("app.ai")

router = APIRouter(prefix="/api/v1/lessons/{lesson_id}/cover", tags=["lesson cover"])
draft_router = APIRouter(prefix="/api/v1/covers", tags=["lesson cover"])

API_URL = "https://api.openai.com/v1/images/generations"
AGES = {"age_3_4": "3-4", "age_4_5": "4-5", "age_5_6": "5-6", "mixed_3_6": "3-6"}


class ImageGenerator(Protocol):
    async def generate(self, prompt: str) -> bytes: ...


class OpenAiImageGenerator:
    def __init__(self, api_key: str, model: str, quality: str, http: httpx.AsyncClient) -> None:
        self._api_key = api_key
        self._model = model
        self._quality = quality
        self._http = http

    async def generate(self, prompt: str) -> bytes:
        body = {
            "model": self._model,
            "prompt": prompt,
            "n": 1,
            "size": "1536x1024",
            "quality": self._quality,
            "output_format": "webp",
            "output_compression": 80,
        }
        try:
            response = await self._http.post(API_URL, headers={"Authorization": f"Bearer {self._api_key}"}, json=body)
        except httpx.HTTPError as exc:
            logger.warning("openai image network error: %s", type(exc).__name__)
            raise AiBusyError() from exc
        if response.status_code != 200:
            try:
                err = response.json().get("error") or {}
            except ValueError:
                err = {}
            logger.warning(
                "openai image HTTP %s type=%s code=%s message=%s",
                response.status_code, err.get("type"), err.get("code"), str(err.get("message"))[:200],
            )
            if response.status_code == 429:
                raise AiRateLimitedError()
            if response.status_code in {500, 502, 503, 504}:
                raise AiBusyError()
            if response.status_code == 400 and err.get("code") in {"moderation_blocked", "content_policy_violation"}:
                raise AiRejectedError("ما قدرنا نصمم صورة لهذا الطلب، جرّبي وصفاً ثانياً")
            raise AiFailedError()
        try:
            body = response.json()
            data = base64.b64decode(body["data"][0]["b64_json"])
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AiFailedError() from exc
        usage = body.get("usage") or {}
        logger.info("openai image ok model=%s bytes=%s output_tokens=%s", self._model, len(data), usage.get("output_tokens"))
        return data


Notes = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class CoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: Notes | None = None  # e.g. «بألوان قوس قزح وفيها فراشة»


def cover_prompt(title: str, topic: str, age_group: str, notes: str | None) -> str:
    return (
        "A bright, friendly children's picture-book illustration used as the cover of a kindergarten lesson.\n"
        f"Lesson title (Arabic): <<<{title}>>>\nLesson topic (Arabic): <<<{topic}>>>\n"
        + (f"Teacher's wish (Arabic): <<<{notes}>>>\n" if notes else "")
        + f"Audience: children aged {AGES.get(age_group, '3-6')}.\n"
        "Show cute, simple cartoon objects or animals that clearly represent the topic.\n"
        "Style: soft flat shapes with rounded edges, gentle shading, lots of empty space, warm and calm.\n"
        "Colour palette: cream #FAEFE9, plum #68546F, sunny yellow #FCDC9F, pink #F8CDD4, sky blue #CFD6E8, "
        "mint #B8CCCB, lavender #CAB2D4.\n"
        "Strict rules: absolutely no text, letters, numbers, words or logos; no real or recognisable people; "
        "no brand characters; nothing scary or violent; modest and culturally appropriate for Saudi Arabia; "
        "safe for young children. Landscape composition."
    )


async def _record_cover(request: Request, ledger: UsageLedger) -> None:
    settings = request.app.state.settings
    await ledger.record("cover_image", "openai", settings.openai_image_model, {"images": 1, "quality": settings.openai_image_quality}, ledger.prices.cover)


def get_image_generator(request: Request) -> ImageGenerator:
    gen = getattr(request.app.state, "image_generator", None)
    if gen is None:
        raise AiUnavailableError("تصميم الصور بالذكاء غير مفعّل حالياً")
    return gen


def get_cover_limiter(request: Request) -> AiRateLimiter:
    return request.app.state.cover_limiter


@router.post(
    "/generate",
    response_class=Response,
    responses={200: {"content": {"image/webp": {}}}},
    summary="AI draws a cover picture for the lesson (not saved; the app stores it in ملفاتي)",
)
async def generate_cover(
    lesson_id: UUID,
    request: Request,
    data: CoverRequest | None = None,
    db: TeacherDatabase = Depends(get_teacher_database),
    generator: ImageGenerator = Depends(get_image_generator),
    limiter: AiRateLimiter = Depends(get_cover_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> Response:
    async with db.transaction() as conn:
        lesson = await conn.fetchrow(
            "select title, topic, age_group::text as age_group from public.lessons where id = $1 and teacher_id = $2",
            lesson_id,
            db.teacher.id,
        )
    if lesson is None:
        raise NotFoundError(LESSON_NOT_FOUND)
    limiter.check(db.teacher.id)
    await ledger.check()
    notes = data.notes if data else None
    image = await generator.generate(cover_prompt(lesson["title"], lesson["topic"], lesson["age_group"], notes))
    await _record_cover(request, ledger)
    return Response(content=image, media_type="image/webp", headers={"Cache-Control": "no-store"})


LessonTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
LessonTopic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class DraftCoverRequest(BaseModel):
    """A cover for a lesson that is not created yet (the «درس جديد» dialog)."""

    model_config = ConfigDict(extra="forbid")

    title: LessonTitle
    topic: LessonTopic | None = None
    age_group: Literal["age_3_4", "age_4_5", "age_5_6", "mixed_3_6"] = "mixed_3_6"
    notes: Notes | None = None


@draft_router.post(
    "/generate",
    response_class=Response,
    responses={200: {"content": {"image/webp": {}}}},
    summary="AI draws a cover before the lesson exists (not saved)",
)
async def generate_draft_cover(
    data: DraftCoverRequest,
    request: Request,
    teacher: CurrentTeacher = Depends(get_current_teacher),
    generator: ImageGenerator = Depends(get_image_generator),
    limiter: AiRateLimiter = Depends(get_cover_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> Response:
    limiter.check(teacher.id)
    await ledger.check()
    image = await generator.generate(cover_prompt(data.title, data.topic or data.title, data.age_group, data.notes))
    await _record_cover(request, ledger)
    return Response(content=image, media_type="image/webp", headers={"Cache-Control": "no-store"})
