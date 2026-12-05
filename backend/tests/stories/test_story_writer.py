"""J-8: two-step story writing with gpt-6-luna (Q-2), personalisation, Gemini fallback,
usage logging, and the plan kept as the story's bible. No network."""

import asyncio
import json

import httpx
import pytest

from app.modules.ai.client import AiReplyFormatError
from app.modules.ai.openai_text import OpenAiTextClient, TextUsage
from app.modules.stories.ai import clean_plan
from app.modules.stories.story_prompts import (
    PLAN_SCHEMA,
    StoryOptions,
    clamp_narration,
    personalisation,
    plan_prompt,
    scene_count_for,
)
from app.shared.errors.exceptions import (
    AiBusyError,
    AiRateLimitedError,
    AiRejectedError,
)
from tests.db.fixtures import requires_db

PLAN = {
    "title": "أرنوب والعصفور", "moral": "الرحمة", "summary": "أرنوب يلقى عصفوراً مصاباً ويساعده.",
    "learning_goals": ["نساعد من يحتاج", "نطلب المساعدة من الكبار"], "setting": "الغابة",
    "characters": [{"name": "أرنوب", "kind": "animal", "look": "أرنب أبيض بأذن وردية وشال أزرق", "traits": "لطيف", "speech_style": "يتكلم بهدوء"}],
    "beats": [{"summary": "أرنوب يلعب"}, {"summary": "يلقى العصفور"}, {"summary": "يجيب المساعدة"}, {"summary": "العصفور يطير"}],
}


# ------------------------------------------------------------------ OpenAI client
def _client(status: int, payload: dict):
    seen: list[dict] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(json.loads(r.content))
        return httpx.Response(status, json=payload)

    return OpenAiTextClient("sk-not-real", "gpt-6-luna", httpx.AsyncClient(transport=httpx.MockTransport(handler))), seen


def _reply(text: str, **extra) -> dict:
    return {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
            "usage": {"input_tokens": 1200, "output_tokens": 800}, **extra}


def test_structured_plan_request_and_usage():
    client, seen = _client(200, _reply(json.dumps(PLAN)))
    data, usage = asyncio.run(client.generate("نظام", "طلب", PLAN_SCHEMA, "story_plan"))
    assert data["title"] == "أرنوب والعصفور" and usage == TextUsage(input_tokens=1200, output_tokens=800)
    body = seen[0]
    assert body["model"] == "gpt-6-luna" and body["store"] is False and body["instructions"] == "نظام"
    assert body["text"]["format"] == {"type": "json_schema", "name": "story_plan", "schema": PLAN_SCHEMA, "strict": True}


def test_json_mode_without_schema_and_lenient_parsing():
    client, seen = _client(200, _reply('```json\n{"scenes": []}\n```'))
    assert asyncio.run(client.generate_json("s", "p")) == {"scenes": []}
    assert seen[0]["text"]["format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    ("status", "payload", "error"),
    [
        (429, {"error": {"code": "rate_limit_exceeded"}}, AiRateLimitedError),
        (503, {}, AiBusyError),
        (200, {"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}, AiRejectedError),
        (200, _reply('{"a"', status="incomplete", incomplete_details={"reason": "max_output_tokens"}), AiReplyFormatError),
    ],
)
def test_openai_text_errors(status, payload, error):
    client, _ = _client(status, payload)
    with pytest.raises(error):
        asyncio.run(client.generate("s", "p"))


# ------------------------------------------------------------------ prompts and cleaning
def test_personalisation_rules_per_age_and_choices():
    young = personalisation("age_3_4", StoryOptions(setting="sea", event_type="cooperation", character_type="animals", topic="الألوان"))
    assert "7 كلمات" in young and "280" in young and "البحر" in young and "تعاون" in young and "<<<الألوان>>>" in young
    assert "14 كلمات" in personalisation("age_5_6", None)
    assert scene_count_for(StoryOptions(duration_minutes=5), 6) == 8 and scene_count_for(None, 6) == 6
    assert scene_count_for(StoryOptions(duration_minutes=2), 6) == 4 and scene_count_for(StoryOptions(duration_minutes=15), 6) == 10
    assert "4 مشاهد" in plan_prompt("أرنب", "الرحمة", "age_4_5", 4, None)


def test_narration_is_clamped_per_age_without_breaking_a_pause():
    long = ("أرنوب يمشي في الغابة. " * 20) + "[وقفة] وش تتوقعون؟"
    short = clamp_narration(long, "age_3_4")
    assert len(short) <= 280 and short.endswith(".") and short.count("[") == short.count("]")
    assert clamp_narration("قصير [وقفة] جداً", "age_3_4") == "قصير [وقفة] جداً"


def test_clean_plan_trims_to_the_asked_scenes_and_fixes_characters():
    raw = {**PLAN, "beats": PLAN["beats"] * 3, "characters": [{"name": "", "kind": "x"}, {"name": "بطوط", "kind": "robot"}]}
    plan = clean_plan(raw, 4)
    assert plan is not None and len(plan.beats) == 4
    assert [(c.name, c.kind, c.look) for c in plan.characters] == [("بطوط", "animal", "—")]
    assert clean_plan({"title": "x", "beats": []}, 4) is None


# ------------------------------------------------------------------ endpoints
class FakeOpenAi:
    model = "gpt-6-luna"

    def __init__(self, reply: dict, fail: Exception | None = None) -> None:
        self.reply, self.fail, self.prompts = reply, fail, []

    async def generate(self, system, prompt, schema=None, name="reply"):
        self.prompts.append((prompt, schema is not None))
        if self.fail:
            raise self.fail
        return self.reply, TextUsage(input_tokens=2000, output_tokens=1000)


class FakeGemini:
    def __init__(self, reply: dict) -> None:
        self.reply, self.calls = reply, 0

    async def generate_json(self, system, prompt):
        self.calls += 1
        return self.reply


SCENES = {
    "title": "أرنوب والعصفور", "moral": "الرحمة",
    "scenes": [{"layout": {"background": "#BCE8DE", "elements": []}, "narration": ("أرنوب يمشي. " * 40), "effect": "leaves", "interaction": None}],
    "closing_questions": [{"question": "وش تعلمنا؟", "expected_answers": ["نساعد"], "hint": None}],
}


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _mine(client, h):
    return client.get("/api/v1/usage", headers=h).json()["mine"]


@pytest.mark.integration
@requires_db
def test_plan_with_luna_is_logged_with_its_token_cost(db_client, h):
    openai = FakeOpenAi(PLAN)
    db_client.app.state.openai_text = openai
    r = db_client.post("/api/v1/stories/plan", headers=h, json={
        "idea": "أرنب يساعد عصفور", "age_group": "age_4_5", "scene_count": 6,
        "options": {"duration_minutes": 3, "setting": "forest", "event_type": "cooperation"},
    })
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "أرنوب والعصفور" and len(r.json()["beats"]) == 4
    prompt, strict = openai.prompts[0]
    assert strict and "4 مشاهد" in prompt and "الغابة" in prompt  # 3 minutes -> 4 scenes (clamped)
    assert _mine(db_client, h) == [{"feature": "story_ai", "provider": "openai", "calls": 1, "cost_usd": 0.0007}]


@pytest.mark.integration
@requires_db
def test_scenes_follow_the_reviewed_plan_and_respect_the_age(db_client, h):
    openai = FakeOpenAi(SCENES)
    db_client.app.state.openai_text = openai
    r = db_client.post("/api/v1/stories/generate", headers=h, json={"idea": "أرنب", "age_group": "age_3_4", "plan": PLAN})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["requested"] == 4 and len(draft["scenes"][0]["narration"]) <= 280
    assert "أرنب أبيض بأذن وردية وشال أزرق" in openai.prompts[0][0]  # the fixed look reaches every scene


@pytest.mark.integration
@requires_db
def test_gemini_takes_over_past_the_budget_or_when_openai_is_busy(db_client, h):
    gemini = FakeGemini(PLAN)
    db_client.app.state.ai_client = gemini
    db_client.app.state.openai_text = FakeOpenAi(PLAN, fail=AiBusyError())
    assert db_client.post("/api/v1/stories/plan", headers=h, json={"idea": "أرنب"}).status_code == 200
    db_client.app.state.openai_text = FakeOpenAi(PLAN)
    db_client.app.state.settings.ai_budget_usd = 0.0
    assert db_client.post("/api/v1/stories/plan", headers=h, json={"idea": "أرنب"}).status_code == 200
    assert gemini.calls == 2
    assert _mine(db_client, h) == [{"feature": "story_ai", "provider": "gemini", "calls": 2, "cost_usd": 0.0}]
    db_client.app.state.ai_client = None
    r = db_client.post("/api/v1/stories/plan", headers=h, json={"idea": "أرنب"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "ai_budget_exceeded"


@pytest.mark.integration
@requires_db
def test_the_plan_is_kept_as_the_bible_and_does_not_reset_approval(db_client, h):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated", "origin": "ai", "bible": PLAN}).json()
    assert s["bible"]["characters"][0]["look"] == "أرنب أبيض بأذن وردية وشال أزرق"
    db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": "كان يا ما كان"})
    db_client.post(f"/api/v1/stories/{s['id']}/approve", headers=h)
    changed = db_client.patch(f"/api/v1/stories/{s['id']}", headers=h, json={"bible": {**PLAN, "summary": "تعديل"}}).json()
    assert changed["bible"]["summary"] == "تعديل" and changed["approval_status"] == "approved"
    bad = db_client.post("/api/v1/stories", headers=h, json={"title": "x", "kind": "animated", "bible": {"title": "x"}})
    assert bad.status_code == 422 and bad.json()["error"]["details"] == [{"field": "bible", "type": "invalid"}]
