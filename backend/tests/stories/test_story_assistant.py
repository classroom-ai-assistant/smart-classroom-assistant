"""J-9: edit a story by conversation (proposals are not saved), apply accepted
changes with a revision first, undo by restoring, last 20 kept."""

import asyncio
from uuid import UUID

import asyncpg
import pytest

from app.modules.ai.openai_text import TextUsage
from app.modules.stories.assistant import (
    CHANGES_SCHEMA,
    assistant_prompt,
    clean_changes,
)
from tests.db.fixtures import requires_db


class FakeOpenAi:
    model = "gpt-6-luna"

    def __init__(self, reply: dict) -> None:
        self.reply, self.calls = reply, []

    async def generate(self, system, prompt, schema=None, name="reply"):
        self.calls.append((prompt, schema))
        return self.reply, TextUsage(input_tokens=1500, output_tokens=300)


U = [UUID(int=i + 1) for i in range(10)]


def _story(n=3):
    return {
        "title": "أرنوب", "moral": "الرحمة", "age_group": "age_4_5", "closing_questions": [{"question": "وش تعلمنا؟"}], "bible": None,
        "scenes": [{"id": U[i], "narration": f"مشهد {i}", "effect": "none", "interaction": None, "layout": {}} for i in range(n)],
    }


# ------------------------------------------------------------------ pure
def test_scene_request_sends_only_that_scene_and_neighbours():
    s = _story(6)
    s["scenes"][4]["narration"] = "سر بعيد"
    p = assistant_prompt(s, "خلّيه أقصر", focus=1)
    assert "[2] (none) مشهد 1" in p and "مشهد 0" in p and "مشهد 2" in p
    assert "سر بعيد" not in p and "عدّل هذا المشهد فقط" in p


def test_clean_changes_maps_numbers_and_drops_bad_ones():
    s = _story(3)
    raw = [
        {"op": "narration", "scene": 2, "text": "أرنوب يضحك [وقفة] ويقفز"},
        {"op": "narration", "scene": 9, "text": "x"},          # no such scene
        {"op": "effect", "scene": 1, "effect": "lava"},        # unknown effect
        {"op": "title", "scene": None, "text": "أرنوب الشجاع"},
        {"op": "add_scene", "scene": 0, "text": "في البداية"},
        {"op": "remove_scene", "scene": 3},
        {"op": "interaction", "scene": 1, "interaction": {"kind": "question", "prompt": "ليش؟", "expected_answers": [], "hint": None}},
    ]
    out = clean_changes(raw, s, None)
    assert [(c.op, c.scene_id) for c in out] == [
        ("narration", U[1]), ("title", None), ("add_scene", None), ("remove_scene", U[2]), ("interaction", U[0])
    ]
    assert out[0].before == "مشهد 1" and out[1].before == "أرنوب"


def test_scene_scope_cannot_touch_other_scenes_or_the_title():
    s = _story(3)
    raw = [{"op": "narration", "scene": 1, "text": "x"}, {"op": "title", "text": "y"}, {"op": "narration", "scene": 2, "text": "z"}]
    assert [c.scene_id for c in clean_changes(raw, s, 1)] == [U[1]]


def test_schema_is_strict():
    item = CHANGES_SCHEMA["properties"]["changes"]["items"]
    assert item["additionalProperties"] is False and set(item["required"]) == set(item["properties"])


# ------------------------------------------------------------------ endpoints


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _make(client, h, n=2):
    s = client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated", "age_group": "age_4_5"}).json()
    ids = [client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": f"مشهد {i}", "layout": {"background": "#BCE8DE", "elements": []}}).json()["id"] for i in range(n)]
    return s["id"], ids


@pytest.mark.integration
@requires_db
def test_propose_does_not_save_and_apply_keeps_a_revision(db_client, h):
    sid, ids = _make(db_client, h)
    db_client.post(f"/api/v1/stories/{sid}/approve", headers=h)
    ai = FakeOpenAi({"reply": "قصّرت المشهد", "summary": "مشهد أقصر", "changes": [
        {"op": "narration", "scene": 2, "text": "أرنوب يقفز", "effect": None, "interaction": None, "closing_questions": None}]})
    db_client.app.state.openai_text = ai
    r = db_client.post(f"/api/v1/stories/{sid}/assistant", headers=h, json={"message": "قصّري المشهد", "scene_id": ids[1]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changes"][0]["scene_id"] == ids[1] and body["changes"][0]["before"] == "مشهد 1"
    assert ai.calls[0][1] is CHANGES_SCHEMA
    story = db_client.get(f"/api/v1/stories/{sid}", headers=h).json()
    assert story["scenes"][1]["narration"] == "مشهد 1" and story["approval_status"] == "approved"  # nothing saved

    r = db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": body["summary"], "changes": body["changes"]})
    assert r.status_code == 200, r.text
    assert r.json()["scenes"][1]["narration"] == "أرنوب يقفز"
    assert r.json()["approval_status"] == "proposed"  # FR-025: needs approval again
    revs = db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json()
    assert [(x["source"], x["summary"]) for x in revs] == [("assistant", "مشهد أقصر")]


@pytest.mark.integration
@requires_db
def test_add_remove_and_undo(db_client, h):
    sid, ids = _make(db_client, h, 3)
    changes = [
        {"op": "add_scene", "scene_id": ids[0], "text": "مشهد جديد", "effect": "stars"},
        {"op": "remove_scene", "scene_id": ids[2]},
        {"op": "title", "text": "أرنوب الشجاع"},
    ]
    after = db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": "تغييرات", "changes": changes}).json()
    assert after["title"] == "أرنوب الشجاع"
    assert [s["narration"] for s in after["scenes"]] == ["مشهد 0", "مشهد جديد", "مشهد 1"]
    assert [s["order_index"] for s in after["scenes"]] == [0, 1, 2] and after["scenes"][1]["layout"]["background"] == "#BCE8DE"

    rev = db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json()[0]["id"]
    back = db_client.post(f"/api/v1/stories/{sid}/revisions/{rev}/restore", headers=h).json()
    assert back["title"] == "أرنوب" and [s["narration"] for s in back["scenes"]] == ["مشهد 0", "مشهد 1", "مشهد 2"]
    revs = db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json()
    assert revs[0]["source"] == "restore" and len(revs) == 2  # the restore itself can be undone


@pytest.mark.integration
@requires_db
def test_stale_scene_and_last_scene_are_refused(db_client, h):
    sid, ids = _make(db_client, h, 1)
    r = db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": "x", "changes": [{"op": "remove_scene", "scene_id": ids[0]}]})
    assert r.status_code == 422
    r = db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": "x", "changes": [{"op": "narration", "scene_id": "00000000-0000-0000-0000-000000000000", "text": "y"}]})
    assert r.status_code == 422
    assert db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json() == []


@pytest.mark.integration
@requires_db
def test_keeps_last_20_and_other_teachers_cannot_see(db_client, h, make_teacher, make_token, migrated_dsn):
    sid, ids = _make(db_client, h, 1)
    for i in range(23):
        db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": f"v{i}", "changes": [{"op": "narration", "scene_id": ids[0], "text": f"نص {i}"}]})
    revs = db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json()
    assert len(revs) == 20 and revs[0]["summary"] == "v22"
    other = {"Authorization": f"Bearer {make_token(make_teacher('أ. سارة'))}"}
    assert db_client.get(f"/api/v1/stories/{sid}/revisions", headers=other).status_code == 404
    assert db_client.post(f"/api/v1/stories/{sid}/revisions/{revs[0]['id']}/restore", headers=other).status_code == 404

    async def raw_count() -> int:
        conn = await asyncpg.connect(migrated_dsn)
        try:
            return await conn.fetchval("select count(*) from public.story_revisions")
        finally:
            await conn.close()

    assert asyncio.run(raw_count()) == 20
