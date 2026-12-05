"""Robot voice: Gemini text-to-speech over REST (voice PoC, slice 5 preview).

Input is lesson text written or approved by the teacher; nothing about the
children is sent. Audio is returned to the browser and never stored.
"""

import base64
import io
import logging
import time
import wave
from typing import Protocol

import httpx

from app.modules.ai.client import API_BASE
from app.shared.errors.exceptions import (
    AiBudgetExceededError,
    AiBusyError,
    AiFailedError,
    AiRateLimitedError,
    AiRejectedError,
)

logger = logging.getLogger("app.speech")

# Gemini TTS returns 24 kHz, mono, 16-bit PCM (WAV for unary calls).
SAMPLE_RATE = 24_000
_TRANSIENT = {500, 502, 503, 504}

# Voices offered for the PoC comparison; Lama picks the robot's voice from these.
VOICES = ("Puck", "Kore", "Leda", "Achird", "Sulafat", "Zephyr")
DEFAULT_STYLE = "بصوت دافئ ومرح وواضح، وببطء مناسب لأطفال الروضة"


class SpeechClient(Protocol):
    async def synthesize(self, text: str, voice: str) -> bytes: ...


def media_type_of(audio: bytes) -> str:
    """WAV (Gemini, or OpenAI in wav mode) or MP3 (OpenAI default)."""
    return "audio/wav" if audio[:4] == b"RIFF" else "audio/mpeg"


def looks_like_mp3(audio: bytes) -> bool:
    return len(audio) >= 64 and (audio[:3] == b"ID3" or (audio[0] == 0xFF and (audio[1] & 0xE0) == 0xE0))


def pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buffer.getvalue()


class GeminiSpeechClient:
    def __init__(self, api_key: str, model: str, http: httpx.AsyncClient, fallback_model: str | None = None) -> None:
        self._api_key = api_key
        self._models = [model] + ([fallback_model] if fallback_model and fallback_model != model else [])
        self._http = http

    async def synthesize(self, text: str, voice: str) -> bytes:
        body = {
            "contents": [{"role": "user", "parts": [{"text": text, "speech_metadata": {"style": DEFAULT_STYLE}}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"voice": voice}},
            },
        }
        limited = False
        for model in self._models:
            try:
                response = await self._http.post(
                    f"{API_BASE}/models/{model}:generateContent",
                    json=body,
                    headers={"x-goog-api-key": self._api_key},
                )
            except httpx.HTTPError as exc:
                logger.warning("gemini tts request failed model=%s: %s", model, type(exc).__name__)
                continue
            if response.status_code in _TRANSIENT or response.status_code == 429:
                # Each model has its own quota: a used-up one does not mean the next one is.
                self._log_error(response, model)
                limited = limited or response.status_code == 429
                continue
            return self._read(response, model)
        if limited:
            raise AiRateLimitedError("خدمة الصوت وصلت حدّها، حاولي بعد قليل")
        raise AiBusyError()

    @staticmethod
    def _log_error(response: httpx.Response, model: str) -> None:
        try:
            error = response.json().get("error", {})
        except ValueError:
            error = {}
        logger.warning(
            "gemini tts returned HTTP %s model=%s status=%s message=%s",
            response.status_code,
            model,
            error.get("status"),
            str(error.get("message", ""))[:200],
        )

    def _read(self, response: httpx.Response, model: str) -> bytes:
        if response.status_code == 429:
            self._log_error(response, model)
            raise AiRateLimitedError("خدمة الصوت وصلت حدّها، حاولي بعد قليل")
        if response.status_code != 200:
            self._log_error(response, model)
            raise AiFailedError("تعذّر تجهيز الصوت الآن، حاولي مرة أخرى")
        data = response.json()
        if data.get("promptFeedback", {}).get("blockReason"):
            raise AiRejectedError()
        try:
            part = data["candidates"][0]["content"]["parts"][0]
            audio = base64.b64decode(part["inlineData"]["data"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("gemini tts reply had no audio model=%s", model)
            raise AiFailedError("تعذّر تجهيز الصوت الآن، حاولي مرة أخرى") from exc
        return audio if audio[:4] == b"RIFF" else pcm_to_wav(audio)


OPENAI_SPEECH_URL = "https://api.openai.com/v1/audio/speech"
OPENAI_STYLE = (
    "Speak Modern Standard Arabic warmly and clearly, slowly enough for kindergarten children, "
    "with a cheerful, friendly storyteller tone."
)


# The six voices in the teacher's settings, each mapped to a distinct OpenAI voice.
OPENAI_VOICES = {
    "Puck": "verse",
    "Kore": "coral",
    "Leda": "shimmer",
    "Achird": "ash",
    "Sulafat": "sage",
    "Zephyr": "marin",
}


class OpenAiSpeechClient:
    """The robot's main voice (OpenAI TTS, the provider Lama pays for). The
    six voices in the settings map to six different OpenAI voices."""

    def __init__(self, api_key: str, model: str, voice: str, http: httpx.AsyncClient, fmt: str = "wav") -> None:
        self._api_key = api_key
        self._model = model
        self._voice = voice
        self._http = http
        self._format = fmt

    async def synthesize(self, text: str, voice: str) -> bytes:
        body = {
            "model": self._model,
            "input": text,
            "voice": OPENAI_VOICES.get(voice, self._voice),
            "instructions": OPENAI_STYLE,
            "response_format": self._format,
        }
        try:
            response = await self._http.post(
                OPENAI_SPEECH_URL, json=body, headers={"Authorization": f"Bearer {self._api_key}"}
            )
        except httpx.HTTPError as exc:
            logger.warning("openai tts request failed: %s", type(exc).__name__)
            raise AiBusyError() from exc
        if response.status_code != 200:
            try:
                err = response.json().get("error") or {}
            except ValueError:
                err = {}
            logger.warning(
                "openai tts returned HTTP %s code=%s message=%s",
                response.status_code, err.get("code"), str(err.get("message", ""))[:200],
            )
            if response.status_code == 429:
                raise AiRateLimitedError("خدمة الصوت وصلت حدّها، حاولي بعد قليل")
            if response.status_code in _TRANSIENT:
                raise AiBusyError()
            raise AiFailedError("تعذّر تجهيز الصوت الآن، حاولي مرة أخرى")
        audio = response.content
        valid = audio[:4] == b"RIFF" if self._format == "wav" else looks_like_mp3(audio)
        if not valid:
            raise AiFailedError("تعذّر تجهيز الصوت الآن، حاولي مرة أخرى")
        return audio


class FallbackSpeechClient:
    """Tries each voice provider in order. A provider that is out of quota is
    skipped for a while instead of being asked again on every clip."""

    COOLDOWN_SECONDS = 600

    def __init__(self, clients: list[tuple[str, SpeechClient]]) -> None:
        self._clients = clients
        self._resting: dict[str, float] = {}

    async def synthesize(self, text: str, voice: str) -> bytes:
        return (await self.synthesize_tracked(text, voice))[0]

    async def synthesize_tracked(self, text: str, voice: str, skip: frozenset[str] = frozenset()) -> tuple[bytes, str]:
        """Like synthesize, and says which provider answered. `skip` leaves providers out
        (e.g. "openai" once the month's budget is used)."""
        allowed = [c for c in self._clients if c[0] not in skip]
        if not allowed:
            raise AiBudgetExceededError() if "openai" in skip else AiBusyError()
        last: Exception | None = None
        now = time.monotonic()
        candidates = [c for c in allowed if self._resting.get(c[0], 0) <= now] or allowed
        for name, client in candidates:
            try:
                return await client.synthesize(text, voice), name
            except AiRateLimitedError as exc:
                self._resting[name] = time.monotonic() + self.COOLDOWN_SECONDS
                logger.warning("tts provider %s out of quota; using the next one", name)
                last = exc
            except AiBusyError as exc:
                last = exc
        raise last or AiBusyError()
