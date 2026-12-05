"""J-3: usage log, monthly budget guard and «كلّمي» limits; J-2: MP3 voice.
No network. Database tests run on local Postgres (TEST_ADMIN_DATABASE_URL)."""

import asyncio
import json
from decimal import Decimal

import asyncpg
import httpx
import pytest

from app.modules.speech.client import (
    FallbackSpeechClient,
    OpenAiSpeechClient,
    looks_like_mp3,
    media_type_of,
)
from app.modules.usage.prices import per_minute, recording_seconds, speech_seconds
from app.shared.errors.exceptions import (
    AiBudgetExceededError,
    AiFailedError,
    AiRateLimitedError,
)
from tests.db.fixtures import requires_db

MP3 = b"ID3" + b"\x00" * 120
WAV = b"RIFF" + b"\x00" * 120


# ------------------------------------------------------------------ pure
def test_price_estimates():
    assert speech_seconds("") == 1.0 and speech_seconds("ا" * 130) == 10.0
    assert per_minute(60, 0.015) == 0.015 and per_minute(180, 0.06) == 0.18 and per_minute(-5, 1) == 0
    assert recording_seconds(16_000) == 1.0 and recording_seconds(10_000_000) == 15.0


def test_media_type_and_mp3_check():
    assert media_type_of(WAV) == "audio/wav" and media_type_of(MP3) == "audio/mpeg"
    assert looks_like_mp3(MP3) and looks_like_mp3(b"\xff\xfb" + b"\x00" * 100)
    assert not looks_like_mp3(WAV) and not looks_like_mp3(b"ID3")


def _openai(reply: bytes, fmt: str):
    seen: list[dict] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(json.loads(r.content))
        return httpx.Response(200, content=reply)

    return OpenAiSpeechClient("sk-not-real", "gpt-4o-mini-tts", "marin", httpx.AsyncClient(transport=httpx.MockTransport(handler)), fmt=fmt), seen


def test_openai_voice_asks_for_mp3_and_checks_it():
    client, seen = _openai(MP3, "mp3")
    assert asyncio.run(client.synthesize("كان يا ما كان", "Puck")) == MP3
    assert seen[0]["response_format"] == "mp3"
    bad, _ = _openai(WAV, "mp3")
    with pytest.raises(AiFailedError):
        asyncio.run(bad.synthesize("مرحبا", "Puck"))


class _Fake:
    def __init__(self, audio: bytes, fail: Exception | None = None) -> None:
        self.audio, self.fail, self.calls = audio, fail, 0

    async def synthesize(self, text: str, voice: str) -> bytes:
        self.calls += 1
        if self.fail:
            raise self.fail
        return self.audio


def test_chain_reports_the_provider_and_skips_openai_past_the_budget():
    openai, gemini = _Fake(MP3), _Fake(WAV)
    chain = FallbackSpeechClient([("openai", openai), ("gemini", gemini)])
    assert asyncio.run(chain.synthesize_tracked("أ", "Puck")) == (MP3, "openai")
    assert asyncio.run(chain.synthesize_tracked("ب", "Puck", frozenset({"openai"}))) == (WAV, "gemini")
    assert openai.calls == 1 and gemini.calls == 1
    only_openai = FallbackSpeechClient([("openai", _Fake(MP3))])
    with pytest.raises(AiBudgetExceededError):
        asyncio.run(only_openai.synthesize_tracked("ج", "Puck", frozenset({"openai"})))


def test_chain_still_falls_back_on_quota():
    chain = FallbackSpeechClient([("openai", _Fake(MP3, AiRateLimitedError())), ("gemini", _Fake(WAV))])
    assert asyncio.run(chain.synthesize_tracked("أ", "Puck")) == (WAV, "gemini")


# ------------------------------------------------------------------ database
@pytest.fixture
def two_teachers(make_teacher, make_token):
    a, b = make_teacher("أ. لمى"), make_teacher("أ. سارة")
    return ({"id": a, "headers": {"Authorization": f"Bearer {make_token(a)}"}},
            {"id": b, "headers": {"Authorization": f"Bearer {make_token(b)}"}})


def _spent(client, h) -> float:
    r = client.get("/api/v1/usage", headers=h)
    assert r.status_code == 200, r.text
    return r.json()["month_spent_usd"]


@pytest.mark.integration
@requires_db
def test_speech_is_logged_per_teacher_and_counted_in_the_shared_total(db_client, two_teachers):
    a, b = two_teachers
    db_client.app.state.speech_client = FallbackSpeechClient([("openai", _Fake(MP3))])
    before = _spent(db_client, b["headers"])
    r = db_client.post("/api/v1/speech", headers=a["headers"], json={"text": "ا" * 780, "voice": "Puck"})  # ~60 s
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == MP3
    # the same clip again comes from the server cache: no second row
    assert db_client.post("/api/v1/speech", headers=a["headers"], json={"text": "ا" * 780, "voice": "Puck"}).status_code == 200

    mine = db_client.get("/api/v1/usage", headers=a["headers"]).json()
    assert mine["budget_usd"] == 4.0 and mine["estimated"] is True
    assert mine["mine"] == [{"feature": "speech", "provider": "openai", "calls": 1, "cost_usd": 0.015}]
    other = db_client.get("/api/v1/usage", headers=b["headers"]).json()
    assert other["mine"] == []  # her rows stay hers
    assert round(other["month_spent_usd"] - before, 5) == 0.015  # but the shared budget counts them


@pytest.mark.integration
@requires_db
def test_past_the_budget_openai_calls_are_refused_and_gemini_takes_over(db_client, two_teachers):
    a, _ = two_teachers
    h = a["headers"]
    db_client.app.state.settings.ai_budget_usd = 0.0
    db_client.app.state.speech_client = FallbackSpeechClient([("openai", _Fake(MP3))])
    r = db_client.post("/api/v1/speech", headers=h, json={"text": "مرحبا يا أطفال"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "ai_budget_exceeded"

    db_client.app.state.speech_client = FallbackSpeechClient([("openai", _Fake(MP3)), ("gemini", _Fake(WAV))])
    r = db_client.post("/api/v1/speech", headers=h, json={"text": "أهلاً يا أصدقائي"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert db_client.get("/api/v1/usage", headers=h).json()["mine"] == [
        {"feature": "speech", "provider": "gemini", "calls": 1, "cost_usd": 0.0}
    ]

    lesson = db_client.post("/api/v1/lessons", headers=h, json={"title": "حرف الباء", "topic": "الحروف", "age_group": "age_4_5"}).json()
    from app.modules.listening.live import LiveConfig

    db_client.app.state.live_config = LiveConfig(api_key="sk-not-real", model="gpt-realtime-2.1-mini", voice="marin")
    db_client.app.state.live_http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500)))
    r = db_client.post(f"/api/v1/lessons/{lesson['id']}/live-session", headers=h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "ai_budget_exceeded"


@pytest.mark.integration
@requires_db
def test_live_call_report_is_logged_with_its_estimate(db_client, two_teachers):
    a, _ = two_teachers
    h = a["headers"]
    assert db_client.post("/api/v1/usage/live-call", headers=h, json={"seconds": 180, "context": "story"}).status_code == 204
    assert db_client.post("/api/v1/usage/live-call", headers=h, json={"seconds": 0}).status_code == 422
    assert db_client.post("/api/v1/usage/live-call", headers=h, json={"seconds": 60, "cost_usd": 0}).status_code == 422
    assert db_client.get("/api/v1/usage", headers=h).json()["mine"] == [
        {"feature": "live_call", "provider": "openai", "calls": 1, "cost_usd": 0.18}
    ]


@pytest.mark.integration
@requires_db
def test_rls_teachers_cannot_change_or_forge_usage_rows(migrated_dsn, two_teachers):
    a, b = two_teachers

    async def run() -> None:
        conn = await asyncpg.connect(migrated_dsn)
        try:
            async with conn.transaction():
                await conn.execute("set local role authenticated")
                await conn.execute("select set_config('request.jwt.claims', $1, true)", json.dumps({"sub": str(a["id"]), "role": "authenticated"}))
                await conn.execute(
                    "insert into public.ai_usage (teacher_id, feature, provider, model, cost_usd) values ($1, 'speech', 'openai', 'm', 0.01)", a["id"]
                )
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with conn.transaction():
                        await conn.execute(
                            "insert into public.ai_usage (teacher_id, feature, provider, model) values ($1, 'speech', 'openai', 'm')", b["id"]
                        )
                for sql in ("update public.ai_usage set cost_usd = 0", "delete from public.ai_usage"):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        async with conn.transaction():
                            await conn.execute(sql)
                assert await conn.fetchval("select count(*) from public.ai_usage where teacher_id = $1", b["id"]) == 0
                assert await conn.fetchval("select public.ai_spend_this_month('openai')") >= Decimal("0.01")
        finally:
            await conn.close()

    asyncio.run(run())


@pytest.mark.integration
@requires_db
def test_robot_speech_bucket_is_private_per_teacher(migrated_dsn, two_teachers):
    a, b = two_teachers

    async def run() -> None:
        conn = await asyncpg.connect(migrated_dsn)
        try:
            bucket = await conn.fetchrow("select public, allowed_mime_types from storage.buckets where id = 'robot-speech'")
            assert bucket["public"] is False and "audio/mpeg" in bucket["allowed_mime_types"]
            async with conn.transaction():
                await conn.execute("set local role authenticated")
                await conn.execute("select set_config('request.jwt.claims', $1, true)", json.dumps({"sub": str(a["id"]), "role": "authenticated"}))
                await conn.execute("insert into storage.objects (bucket_id, name) values ('robot-speech', $1)", f"{a['id']}/abc")
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    async with conn.transaction():
                        await conn.execute("insert into storage.objects (bucket_id, name) values ('robot-speech', $1)", f"{b['id']}/abc")
        finally:
            await conn.close()

    asyncio.run(run())
