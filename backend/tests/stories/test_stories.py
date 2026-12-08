"""Stories on the local Postgres (role authenticated + RLS). AI is faked."""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from app.modules.stories.ai import clean_scene
from tests.db.fixtures import requires_db


# ------------------------------------------------------------- pure
def test_clean_scene_keeps_safe_parts():
    s = clean_scene({
        "layout": {"background": "#FCDC9F", "elements": [
            {"id": "a", "type": "sticker", "name": "not_a_sticker", "x": 1, "y": 1, "w": 10, "h": 10},
            {"id": "b", "type": "text", "text": "الأرنب", "x": 10, "y": 10, "w": 50, "h": 20},
        ]},
        "background_query": "cartoon forest background",
        "effect": "lava",
        "narration": "كان يا ما كان (وقفة) أحسنتم",
        "interaction": {"kind": "dance", "prompt": "وش تتوقعون؟", "expected_answers": ["يهرب"]},
    })
    assert [e.type for e in s.layout.elements] == ["text"]
    assert s.effect == "none" and s.background_query == "cartoon forest background"
    assert s.narration == "كان يا ما كان [وقفة] أحسنتم"
    assert s.interaction.kind == "question" and s.interaction.expected_answers == ["يهرب"]
    assert clean_scene({"layout": {"elements": []}}) is None
    assert clean_scene("junk") is None


# ------------------------------------------------------------- API


@pytest.fixture
def teacher(make_teacher, make_token):
    tid = make_teacher("أ. لمى")
    return {"id": tid, "headers": {"Authorization": f"Bearer {make_token(tid)}"}}


def _asset(dsn, teacher_id, kind):
    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            ext, mime = ("mp4", "video/mp4") if kind == "video" else ("webp", "image/webp")
            return await conn.fetchval(
                "insert into public.assets (teacher_id, kind, storage_path, file_name, mime_type, size_bytes) "
                "values ($1, $2::public.asset_kind, $3, $4, $5, 1000) returning id",
                UUID(str(teacher_id)), kind, f"{teacher_id}/{uuid4()}.{ext}", f"f.{ext}", mime,
            )
        finally:
            await conn.close()

    return asyncio.run(go())


SCENE = {"layout": {"background": "#CFD6E8", "elements": [{"id": "s", "type": "sticker", "name": "red_apple", "x": 10, "y": 10, "w": 20, "h": 20}]},
         "narration": "كان يا ما كان أرنب صغير. [وقفة] أحسنتم!", "effect": "leaves",
         "interaction": {"kind": "chant", "prompt": "قولوا معي: الصدق منجاة"}}


@pytest.mark.integration
@requires_db
def test_animated_story_flow(db_client, teacher, migrated_dsn):
    h = teacher["headers"]
    r = db_client.post("/api/v1/stories", headers=h, json={"title": "الأرنب الصادق", "moral": "الصدق", "kind": "animated",
                                                           "age_group": "age_4_5", "closing_questions": [{"question": "وش تعلمنا؟"}]})
    assert r.status_code == 201, r.text
    s = r.json()
    assert (s["approval_status"], s["origin"], s["scene_count"], s["closing_questions"][0]["question"]) == ("proposed", "manual", 0, "وش تعلمنا؟")
    url = f"/api/v1/stories/{s['id']}"

    # cannot approve an empty story
    r = db_client.post(f"{url}/approve", headers=h)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["type"] == "empty"

    a = db_client.post(f"{url}/scenes", headers=h, json=SCENE)
    assert a.status_code == 201, a.text
    b = db_client.post(f"{url}/scenes", headers=h, json={**SCENE, "narration": "النهاية", "effect": "stars"}).json()
    c = db_client.post(f"{url}/scenes", headers=h, json={"narration": "البداية", "position": 0}).json()
    detail = db_client.get(url, headers=h).json()
    assert [x["narration"] for x in detail["scenes"]] == ["البداية", SCENE["narration"], "النهاية"]
    assert detail["scenes"][1]["interaction"]["kind"] == "chant" and detail["scene_count"] == 3

    # edit, reorder, delete
    r = db_client.patch(f"{url}/scenes/{b['id']}", headers=h, json={"effect": "snow", "interaction": None})
    assert r.json()["effect"] == "snow" and r.json()["interaction"] is None
    assert db_client.patch(f"{url}/scenes/{b['id']}", headers=h, json={"effect": "lava"}).status_code == 422
    order = [b["id"], c["id"], a.json()["id"]]
    assert [x["id"] for x in db_client.put(f"{url}/scenes/order", headers=h, json={"scene_ids": order}).json()] == order
    assert db_client.put(f"{url}/scenes/order", headers=h, json={"scene_ids": order[:2]}).status_code == 422
    assert db_client.delete(f"{url}/scenes/{c['id']}", headers=h).status_code == 204
    assert [x["order_index"] for x in db_client.get(url, headers=h).json()["scenes"]] == [0, 1]

    # scene image must be my image
    img = _asset(migrated_dsn, teacher["id"], "image")
    ok = {"layout": {"background_asset_id": str(img), "elements": []}, "narration": "غابة"}
    assert db_client.post(f"{url}/scenes", headers=h, json=ok).status_code == 201
    bad = {"layout": {"background_asset_id": str(uuid4()), "elements": []}, "narration": "x"}
    assert db_client.post(f"{url}/scenes", headers=h, json=bad).status_code == 422

    # cues are for video stories only
    assert db_client.post(f"{url}/cues", headers=h, json={"at_seconds": 3, "kind": "question", "prompt": "؟"}).status_code == 422

    # cover, closing questions, approve, reject
    r = db_client.patch(url, headers=h, json={"cover_asset_id": str(img), "closing_questions": [{"question": "وش سوّى الأرنب؟", "expected_answers": ["قال الصدق"]}], "moral": None})
    assert r.status_code == 200 and r.json()["cover_path"] and r.json()["moral"] is None
    assert db_client.patch(url, headers=h, json={"video_asset_id": str(img)}).status_code == 422
    r = db_client.post(f"{url}/approve", headers=h)
    assert r.json()["approval_status"] == "approved" and r.json()["approved_at"]
    r = db_client.post(f"{url}/reject", headers=h)
    assert r.json()["approval_status"] == "rejected" and r.json()["approved_at"] is None

    listed = db_client.get("/api/v1/stories?q=الصادق", headers=h).json()
    assert listed["total"] == 1 and listed["items"][0]["scene_count"] == 3
    assert db_client.get("/api/v1/stories?q=xyz", headers=h).json()["total"] == 0
    assert db_client.delete(url, headers=h).status_code == 204
    assert db_client.get(url, headers=h).status_code == 404


@pytest.mark.integration
@requires_db
def test_video_story_with_cues(db_client, teacher, migrated_dsn):
    h = teacher["headers"]
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "رحلة القطرة", "kind": "video"}).json()
    url = f"/api/v1/stories/{s['id']}"
    assert db_client.post(f"{url}/scenes", headers=h, json=SCENE).status_code == 422
    r = db_client.post(f"{url}/approve", headers=h)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["type"] == "required"

    img = _asset(migrated_dsn, teacher["id"], "image")
    assert db_client.patch(url, headers=h, json={"video_asset_id": str(img)}).status_code == 422  # wrong kind
    vid = _asset(migrated_dsn, teacher["id"], "video")
    r = db_client.patch(url, headers=h, json={"video_asset_id": str(vid)})
    assert r.status_code == 200 and r.json()["video_path"].endswith(".mp4")

    c1 = db_client.post(f"{url}/cues", headers=h, json={"at_seconds": 80.5, "kind": "question", "prompt": "وش تتوقعون يصير؟", "expected_answers": ["تتبخر"], "hint": "الشمس حارة"})
    assert c1.status_code == 201, c1.text
    c2 = db_client.post(f"{url}/cues", headers=h, json={"at_seconds": 12, "kind": "action", "prompt": "صفّقوا ثلاث مرات"}).json()
    dup = db_client.post(f"{url}/cues", headers=h, json={"at_seconds": 12, "kind": "chant", "prompt": "قولوا معي"})
    assert dup.status_code == 409 and dup.json()["error"]["details"][0]["type"] == "taken"
    detail = db_client.get(url, headers=h).json()
    assert [c["at_seconds"] for c in detail["cues"]] == [12.0, 80.5] and detail["cue_count"] == 2
    r = db_client.patch(f"{url}/cues/{c2['id']}", headers=h, json={"at_seconds": 20, "hint": None})
    assert r.status_code == 200 and r.json()["at_seconds"] == 20.0
    assert db_client.patch(f"{url}/cues/{c2['id']}", headers=h, json={"at_seconds": 80.5}).status_code == 409
    assert db_client.delete(f"{url}/cues/{c2['id']}", headers=h).status_code == 204
    assert db_client.post(f"{url}/approve", headers=h).json()["approval_status"] == "approved"

    # deleting the video file clears it
    assert db_client.delete(f"/api/v1/assets/{vid}", headers=h).status_code == 200
    assert db_client.get(url, headers=h).json()["video_asset_id"] is None


@pytest.mark.integration
@requires_db
def test_other_teacher_sees_nothing(db_client, teacher, make_teacher, make_token):
    h = teacher["headers"]
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "سرّية", "kind": "animated"}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json=SCENE).json()
    o = {"Authorization": f"Bearer {make_token(make_teacher('أ. هند'))}"}
    url = f"/api/v1/stories/{s['id']}"
    assert db_client.get(url, headers=o).status_code == 404
    assert db_client.get("/api/v1/stories", headers=o).json()["total"] == 0
    assert db_client.patch(url, headers=o, json={"title": "x"}).status_code == 404
    assert db_client.post(f"{url}/approve", headers=o).status_code == 404
    assert db_client.post(f"{url}/scenes", headers=o, json=SCENE).status_code == 404
    assert db_client.patch(f"{url}/scenes/{sc['id']}", headers=o, json={"effect": "snow"}).status_code == 404
    assert db_client.delete(url, headers=o).status_code == 404


# ------------------------------------------------------------- AI (faked)
class FakeAi:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def generate_json(self, system: str, prompt: str) -> Any:
        self.prompts.append(prompt)
        return self.replies.pop(0)


@pytest.mark.integration
@requires_db
def test_generate_story_and_closing_questions(db_client, teacher):
    h = teacher["headers"]
    reply = {"title": "الأرنب الصادق", "moral": "الصدق", "scenes": [
        {**SCENE, "background_query": "cartoon forest"},
        {"layout": {"elements": []}, "narration": "النهاية السعيدة", "effect": "hearts"},
        "junk",
    ], "closing_questions": [{"question": "وش تعلمنا؟", "expected_answers": ["الصدق"]}, {"question": ""}]}
    ai = FakeAi(reply, {"closing_questions": [{"question": "لو كنت مكان الأرنب؟"}]})
    db_client.app.state.ai_client = ai
    r = db_client.post("/api/v1/stories/generate", headers=h, json={"idea": "أرنب يقول الصدق", "moral": "الصدق", "age_group": "age_4_5", "scene_count": 4})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["title"] == "الأرنب الصادق" and len(d["scenes"]) == 2 and d["requested"] == 4
    assert d["scenes"][0]["background_query"] == "cartoon forest" and d["scenes"][1]["effect"] == "hearts"
    assert [q["question"] for q in d["closing_questions"]] == ["وش تعلمنا؟"]
    assert "<<<أرنب يقول الصدق>>>" in ai.prompts[0] and "4 مشاهد" in ai.prompts[0]
    assert db_client.post("/api/v1/stories/generate", headers=h, json={"idea": "x", "scene_count": 11}).status_code == 422

    s = db_client.post("/api/v1/stories", headers=h, json={"title": d["title"], "kind": "animated", "origin": "ai"}).json()
    assert s["origin"] == "ai"
    db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json=SCENE)
    r = db_client.post(f"/api/v1/stories/{s['id']}/closing-questions/suggest", headers=h)
    assert r.status_code == 200 and r.json()["closing_questions"][0]["question"] == "لو كنت مكان الأرنب؟"
    assert "كان يا ما كان أرنب صغير" in ai.prompts[1] and "[وقفة]" not in ai.prompts[1]
    assert db_client.post(f"/api/v1/stories/{uuid4()}/closing-questions/suggest", headers=h).status_code == 404


@pytest.mark.integration
@requires_db
def test_story_live_session(db_client, teacher, make_teacher, make_token):
    import json as _json

    import httpx

    from app.modules.listening.live import LiveConfig

    h = teacher["headers"]
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "الأرنب الصادق", "moral": "الصدق", "kind": "animated",
                                                           "closing_questions": [{"question": "وش تعلمنا؟"}]}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json=SCENE).json()
    url = f"/api/v1/stories/{s['id']}/live-session"
    assert db_client.post(url, headers=h).status_code == 503  # no key
    seen = []

    def handler(r):
        seen.append(_json.loads(r.content))
        return httpx.Response(200, json={"value": "ek_story", "expires_at": 1890000000})

    db_client.app.state.live_config = LiveConfig(api_key="k", model="gpt-realtime-2.1-mini", voice="marin")
    db_client.app.state.live_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    r = db_client.post(f"{url}?scene_id={sc['id']}", headers=h)
    assert r.status_code == 200 and r.json()["client_secret"] == "ek_story"
    ins = seen[0]["session"]["instructions"]
    assert "الأرنب الصادق" in ins and "قيمتها: الصدق" in ins and "▶ 1." in ins and "[وقفة] أحسنتم" not in ins
    assert "وش تعلمنا؟" not in ins and "يلا نكمل حكايتنا" in ins and "لا تسأل أي طفل عن اسمه" in ins  # J-12: no closing questions
    assert db_client.post(f"{url}?scene_id={uuid4()}", headers=h).status_code == 404
    o = {"Authorization": f"Bearer {make_token(make_teacher('أ. هند'))}"}
    assert db_client.post(url, headers=o).status_code == 404
