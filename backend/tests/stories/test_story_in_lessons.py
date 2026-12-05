"""J-13: a story inside a lesson slide (owner checked; no story in a story) and linked activity ideas."""

import pytest

from app.modules.ai.openai_text import TextUsage
from app.modules.stories.ai import ACTIVITIES_SCHEMA, clean_activities
from tests.db.fixtures import requires_db


def test_clean_activities():
    raw = {"activities": [
        {"title": "نرسم أرنوب", "kind": "art", "minutes": 99, "materials": ["ألوان", ""], "steps": ["ارسموا", "لوّنوا"]},
        {"title": "", "kind": "game", "minutes": 5, "steps": ["x"]},
        {"title": "نمثّل", "kind": "dance", "minutes": "abc", "steps": ["نمثّل المشهد"]},
        {"title": "بدون خطوات", "kind": "talk", "minutes": 5, "steps": []},
    ]}
    out = clean_activities(raw)
    assert [(a.title, a.kind, a.minutes) for a in out] == [("نرسم أرنوب", "art", 30)]  # empty, broken and step-less ones dropped
    assert out[0].materials == ["ألوان"]
    item = ACTIVITIES_SCHEMA["properties"]["activities"]["items"]
    assert set(item["required"]) == set(item["properties"])


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _story(client, h):
    return client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated", "moral": "الرحمة"}).json()["id"]


def _card(story_id):
    return {"elements": [{"id": "st1", "type": "story", "story_id": story_id, "x": 30, "y": 20, "w": 40, "h": 50}]}


@pytest.mark.integration
@requires_db
def test_story_card_on_a_lesson_slide(db_client, h, make_teacher, make_token):
    sid = _story(db_client, h)
    lesson = db_client.post("/api/v1/lessons", headers=h, json={"title": "الرحمة", "topic": "قيم", "age_group": "age_4_5"}).json()
    r = db_client.post(f"/api/v1/lessons/{lesson['id']}/slides", headers=h, json={"layout": _card(sid)})
    assert r.status_code == 201, r.text
    assert r.json()["layout"]["elements"][0]["story_id"] == sid
    other = {"Authorization": f"Bearer {make_token(make_teacher('أ. سارة'))}"}
    theirs = db_client.post("/api/v1/lessons", headers=other, json={"title": "x", "topic": "x", "age_group": "age_4_5"}).json()
    bad = db_client.post(f"/api/v1/lessons/{theirs['id']}/slides", headers=other, json={"layout": _card(sid)})
    assert bad.status_code == 422 and bad.json()["error"]["details"][0]["type"] == "unknown_story"


@pytest.mark.integration
@requires_db
def test_no_story_inside_a_story(db_client, h):
    sid = _story(db_client, h)
    r = db_client.post(f"/api/v1/stories/{sid}/scenes", headers=h, json={"layout": {"background": "#FAEFE9", **_card(sid)}})
    assert r.status_code == 422


class FakeOpenAi:
    model = "gpt-6-luna"

    async def generate(self, system, prompt, schema=None, name="reply"):
        self.prompt = prompt
        return {"activities": [{"title": "نرسم أرنوب", "kind": "art", "minutes": 10, "materials": ["ألوان"], "steps": ["ارسموا"]}]}, TextUsage(input_tokens=300, output_tokens=200)


@pytest.mark.integration
@requires_db
def test_suggest_activities(db_client, h):
    sid = _story(db_client, h)
    ai = FakeOpenAi()
    db_client.app.state.openai_text = ai
    r = db_client.post(f"/api/v1/stories/{sid}/activities/suggest", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["activities"][0]["title"] == "نرسم أرنوب" and "الرحمة" in ai.prompt
