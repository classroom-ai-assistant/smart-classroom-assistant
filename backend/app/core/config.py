"""Application settings, read from environment variables / .env.

Secrets are wrapped in SecretStr so they never appear in logs or reprs.
"""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"

    supabase_url: AnyHttpUrl
    database_url: SecretStr

    # Supabase access tokens for signed-in users carry aud = "authenticated".
    jwt_audience: str = "authenticated"

    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    db_pool_min_size: int = Field(default=1, ge=0)
    db_pool_max_size: int = Field(default=10, ge=1)

    # AI content (slice 3). Without a key the AI endpoints answer 503 and
    # everything else keeps working. The key lives only in the host's env.
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    # Used when the main model is overloaded or down; empty disables it.
    gemini_fallback_model: str | None = "gemini-3.5-flash-lite"
    # Per model call; primary + fallback must fit in the frontend's 90 s.
    gemini_timeout_seconds: float = Field(default=40, gt=0)
    # Per-teacher cap on AI calls, protecting the API quota.
    ai_requests_per_hour: int = Field(default=30, ge=1)

    # Robot voice (TTS PoC); uses the same GEMINI_API_KEY.
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    gemini_tts_fallback_model: str | None = "gemini-3.8-flash-lite-tts"
    speech_requests_per_hour: int = Field(default=400, ge=1)  # a story = many short clips

    # Free photo search (Pixabay, safe search always on). Optional key.
    pixabay_api_key: SecretStr | None = None
    image_requests_per_hour: int = Field(default=300, ge=1)

    # Listening to answers (internship prototype, team voices only): OpenAI
    # speech-to-text. Without a key the listen endpoint answers 503.
    openai_api_key: SecretStr | None = None
    openai_transcribe_model: str = "gpt-transcribe"
    openai_timeout_seconds: float = Field(default=20, gt=0)
    listen_requests_per_hour: int = Field(default=300, ge=1)
    # Questions to the robot (each = one AI answer, plus listening if by voice).
    ask_requests_per_hour: int = Field(default=120, ge=1)
    # Live voice call with the robot (OpenAI Realtime, same key).
    openai_realtime_model: str = "gpt-realtime-2.1-mini"
    # J-8 (Q-2): writing and editing stories. Gemini stays the fallback.
    openai_text_model: str = "gpt-6-luna"
    openai_text_timeout_seconds: float = Field(default=90, gt=0)
    openai_realtime_voice: str = "marin"
    live_sessions_per_hour: int = Field(default=20, ge=1)
    # Backup robot voice when Gemini's voice quota is used up (same OpenAI key).
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "marin"
    # MP3 is about ten times smaller than WAV: cheaper to store and faster to load.
    openai_tts_format: Literal["mp3", "wav"] = "mp3"
    # AI lesson covers (OpenAI images, same key). "low" keeps each picture cheap.
    openai_image_model: str = "gpt-image-2.6-flare"
    openai_image_quality: Literal["low", "medium", "high"] = "low"
    covers_per_hour: int = Field(default=10, ge=1)

    # J-3: monthly budget guard for the shared OpenAI key (estimated USD, all
    # teachers together). Past it, paid OpenAI calls are refused with a clear
    # message; stored story voices keep playing.
    ai_budget_usd: float = Field(default=4.0, ge=0)
    # Price estimates used for the usage log (USD). The OpenAI dashboard stays
    # the reference; adjust here when the published prices change.
    price_tts_usd_per_min: float = Field(default=0.015, ge=0)
    price_transcribe_usd_per_min: float = Field(default=0.006, ge=0)
    price_live_usd_per_min: float = Field(default=0.06, ge=0)
    price_cover_usd: float = Field(default=0.01, ge=0)
    price_text_in_per_m: float = Field(default=0.10, ge=0)  # gpt-6-luna, USD per 1M input tokens
    price_text_out_per_m: float = Field(default=0.50, ge=0)  # gpt-6-luna, USD per 1M output tokens
    # «كلّمي» limits (decision Q-5, proposed values): the call ends after this
    # long, or after this many seconds with nobody speaking.
    live_call_max_seconds: int = Field(default=180, ge=30, le=600)
    live_call_idle_seconds: int = Field(default=25, ge=10, le=120)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("gemini_api_key", "pixabay_api_key", "openai_api_key", mode="before")
    @classmethod
    def _blank_key_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def supabase_base(self) -> str:
        return str(self.supabase_url).rstrip("/")

    @property
    def jwt_issuer(self) -> str:
        return f"{self.supabase_base}/auth/v1"

    @property
    def jwks_url(self) -> str:
        return f"{self.supabase_base}/auth/v1/.well-known/jwks.json"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
