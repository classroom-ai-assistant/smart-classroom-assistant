"""POST /api/v1/speech: read lesson text aloud in the robot's voice (PoC)."""

import hashlib
from collections import OrderedDict
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.core.security import CurrentTeacher, get_current_teacher
from app.modules.ai.deps import AiRateLimiter
from app.modules.slides.narration import PAUSE
from app.modules.speech.client import VOICES, SpeechClient, media_type_of
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.modules.usage.prices import per_minute, speech_seconds
from app.shared.errors.exceptions import AiUnavailableError

router = APIRouter(prefix="/api/v1/speech", tags=["speech"])

Voice = Literal[VOICES]  # type: ignore[valid-type]


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]
    voice: Voice = "Puck"  # type: ignore[assignment]


def get_speech_client(request: Request) -> SpeechClient:
    client = getattr(request.app.state, "speech_client", None)
    if client is None:
        raise AiUnavailableError("خدمة الصوت غير مفعّلة حالياً")
    return client


def get_speech_limiter(request: Request) -> AiRateLimiter:
    return request.app.state.speech_limiter


class SpeechCache:
    """Recently spoken clips in memory, per teacher, so replaying a lesson or
    a story does not call the TTS model (or count against the hourly limit)
    again. Lesson/story text only, never anything from children."""

    def __init__(self, max_bytes: int = 40 * 1024 * 1024) -> None:
        self._items: OrderedDict[str, bytes] = OrderedDict()
        self._bytes = 0
        self._max = max_bytes

    @staticmethod
    def key(teacher_id: UUID, voice: str, text: str) -> str:
        return hashlib.sha256(f"{teacher_id}|{voice}|{text}".encode()).hexdigest()

    def get(self, key: str) -> bytes | None:
        audio = self._items.get(key)
        if audio is not None:
            self._items.move_to_end(key)
        return audio

    def put(self, key: str, audio: bytes) -> None:
        if len(audio) > self._max // 4:
            return
        old = self._items.pop(key, None)
        if old is not None:
            self._bytes -= len(old)
        self._items[key] = audio
        self._bytes += len(audio)
        while self._bytes > self._max and self._items:
            _, dropped = self._items.popitem(last=False)
            self._bytes -= len(dropped)


def get_speech_cache(request: Request) -> SpeechCache:
    cache = getattr(request.app.state, "speech_cache", None)
    if cache is None:
        cache = request.app.state.speech_cache = SpeechCache()
    return cache


@router.post(
    "",
    response_class=Response,
    responses={200: {"content": {"audio/mpeg": {}, "audio/wav": {}}}},
    summary="Text to speech in the robot's voice (MP3 or WAV; the browser keeps it in the teacher's robot-speech folder)",
)
async def speak(
    data: SpeechRequest,
    request: Request,
    teacher: CurrentTeacher = Depends(get_current_teacher),
    client: SpeechClient = Depends(get_speech_client),
    limiter: AiRateLimiter = Depends(get_speech_limiter),
    cache: SpeechCache = Depends(get_speech_cache),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> Response:
    # The robot's stop marker is for the player, never read aloud.
    text = " ".join(data.text.replace(PAUSE, "، ").split()).strip(" ،") or "،"
    key = SpeechCache.key(teacher.id, data.voice, text)
    audio = cache.get(key)
    if audio is None:
        limiter.check(teacher.id)  # only new clips count against the hourly limit
        audio, provider = await _synthesize(client, ledger, text, data.voice)
        cache.put(key, audio)
        settings = request.app.state.settings
        seconds = speech_seconds(text)
        cost = per_minute(seconds, ledger.prices.tts_per_min) if provider == "openai" else 0.0
        model = settings.openai_tts_model if provider == "openai" else settings.gemini_tts_model
        await ledger.record("speech", provider, model, {"chars": len(text), "est_seconds": round(seconds, 1)}, cost)
    return Response(content=audio, media_type=media_type_of(audio), headers={"Cache-Control": "no-store"})


async def _synthesize(client: SpeechClient, ledger: UsageLedger, text: str, voice: str) -> tuple[bytes, str]:
    """OpenAI while the month's budget lasts, then only the other providers (if any)."""
    tracked = getattr(client, "synthesize_tracked", None)
    if tracked is None:  # a single provider (tests): the budget applies to it
        await ledger.check()
        return await client.synthesize(text, voice), "openai"
    skip = frozenset() if await ledger.within_budget() else frozenset({"openai"})
    return await tracked(text, voice, skip)
