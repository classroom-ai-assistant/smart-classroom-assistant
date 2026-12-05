"""Cost estimates for the usage log (J-3). Pure functions, no I/O.

These are estimates in USD from the settings, not invoices: the OpenAI
dashboard stays the reference. They exist so the app can stop before the
shared prepaid balance runs out.
"""

from pydantic import BaseModel

from app.core.config import Settings

# Arabic narration read slowly for kindergarten children: about 13 characters per second.
CHARS_PER_SECOND = 13.0


class Prices(BaseModel):
    tts_per_min: float
    transcribe_per_min: float
    live_per_min: float
    cover: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "Prices":
        return cls(
            tts_per_min=settings.price_tts_usd_per_min,
            transcribe_per_min=settings.price_transcribe_usd_per_min,
            live_per_min=settings.price_live_usd_per_min,
            cover=settings.price_cover_usd,
        )


def speech_seconds(text: str) -> float:
    return max(1.0, len(text) / CHARS_PER_SECOND)


def per_minute(seconds: float, usd_per_min: float) -> float:
    return round(max(0.0, seconds) / 60 * usd_per_min, 5)


def recording_seconds(audio_bytes: int) -> float:
    """Browser recordings (Opus/WebM) are about 16 KB per second; the API caps them at 15 s."""
    return min(15.0, max(1.0, audio_bytes / 16_000))
