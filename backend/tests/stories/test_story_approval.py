"""J-4: an approved story goes back to «مقترحة» when its content changes (FR-025),
only approved, non-archived stories play, and archiving hides without changing status."""

import pytest

from tests.db.fixtures import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture
def h(make_teacher, make_token):
    tid = make_teacher("أ. لمى")
    return {"Authorization": f"Bearer {make_token(tid)}"}


def _approved_story(client, h) -> tuple[str, str]:
    s = client.post("/api/v1/stories", headers=h, json={"title": "الأرنب الصادق", "kind": "animated", "origin": "manual"}).json()
    sc = client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": "كان يا ما كان", "layout": {"background": "#FAEFE9", "elements": []}}).json()
    assert client.post(f"/api/v1/stories/{s['id']}/approve", headers=h).json()["approval_status"] == "approved"
    return s["id"], sc["id"]


def _status(client, h, sid) -> str:
    return client.get(f"/api/v1/stories/{sid}", headers=h).json()["approval_status"]


def test_content_edits_send_an_approved_story_back_for_review(db_client, h):
    sid, scene = _approved_story(db_client, h)
    # moving pictures around keeps the approval
    db_client.patch(f"/api/v1/stories/{sid}/scenes/{scene}", headers=h, json={"layout": {"background": "#BCE8DE", "elements": []}})
    assert _status(db_client, h, sid) == "approved"
    db_client.patch(f"/api/v1/stories/{sid}", headers=h, json={"cover_asset_id": None})
    assert _status(db_client, h, sid) == "approved"
    # what the children hear does not
    db_client.patch(f"/api/v1/stories/{sid}/scenes/{scene}", headers=h, json={"narration": "كان يا ما كان أرنب"})
    story = db_client.get(f"/api/v1/stories/{sid}", headers=h).json()
    assert story["approval_status"] == "proposed" and story["approved_at"] is None


@pytest.mark.parametrize("change", ["title", "closing", "new_scene", "delete_scene", "interaction"])
def test_every_kind_of_content_change_resets(db_client, h, change):
    sid, scene = _approved_story(db_client, h)
    if change == "title":
        db_client.patch(f"/api/v1/stories/{sid}", headers=h, json={"title": "الأرنب الأمين"})
    elif change == "closing":
        db_client.patch(f"/api/v1/stories/{sid}", headers=h, json={"closing_questions": [{"question": "وش تعلمنا؟", "expected_answers": []}]})
    elif change == "new_scene":
        db_client.post(f"/api/v1/stories/{sid}/scenes", headers=h, json={"narration": "وبعدين"})
    elif change == "delete_scene":
        db_client.post(f"/api/v1/stories/{sid}/scenes", headers=h, json={"narration": "وبعدين"})
        db_client.post(f"/api/v1/stories/{sid}/approve", headers=h)
        assert db_client.delete(f"/api/v1/stories/{sid}/scenes/{scene}", headers=h).status_code == 204
    else:
        db_client.patch(f"/api/v1/stories/{sid}/scenes/{scene}", headers=h, json={"interaction": {"kind": "question", "prompt": "ليش؟", "expected_answers": []}})
    assert _status(db_client, h, sid) == "proposed"


def test_video_cues_reset_too(db_client, h, migrated_dsn):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "فيديو", "kind": "video"}).json()
    db_client.post(f"/api/v1/stories/{s['id']}/cues", headers=h, json={"at_seconds": 5, "kind": "chant", "prompt": "قولوا معي"})
    # approve directly (the test has no uploaded video), then add a cue
    import asyncio

    import asyncpg

    async def approve() -> None:
        conn = await asyncpg.connect(migrated_dsn)
        await conn.execute("update public.stories set approval_status = 'approved', approved_at = now() where id = $1", s["id"])
        await conn.close()

    asyncio.run(approve())
    assert _status(db_client, h, s["id"]) == "approved"
    db_client.post(f"/api/v1/stories/{s['id']}/cues", headers=h, json={"at_seconds": 9, "kind": "action", "prompt": "صفقوا"})
    assert _status(db_client, h, s["id"]) == "proposed"


def test_only_approved_stories_play(db_client, h):
    sid, scene = _approved_story(db_client, h)
    r = db_client.get(f"/api/v1/stories/{sid}/play", headers=h)
    assert r.status_code == 200 and r.json()["scenes"][0]["narration"] == "كان يا ما كان"
    db_client.patch(f"/api/v1/stories/{sid}/scenes/{scene}", headers=h, json={"narration": "تغيّرت"})
    r = db_client.get(f"/api/v1/stories/{sid}/play", headers=h)
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"field": "approval_status", "type": "not_approved"}]


def test_archive_hides_and_blocks_play_then_restores(db_client, h):
    sid, _ = _approved_story(db_client, h)
    archived = db_client.post(f"/api/v1/stories/{sid}/archive", headers=h).json()
    assert archived["archived_at"] is not None and archived["approval_status"] == "approved"
    assert db_client.get("/api/v1/stories", headers=h).json()["total"] == 0
    assert [s["id"] for s in db_client.get("/api/v1/stories?archived=true", headers=h).json()["items"]] == [sid]
    r = db_client.get(f"/api/v1/stories/{sid}/play", headers=h)
    assert r.status_code == 409 and r.json()["error"]["details"][0]["type"] == "archived"
    back = db_client.post(f"/api/v1/stories/{sid}/unarchive", headers=h).json()
    assert back["archived_at"] is None and back["approval_status"] == "approved"
    assert db_client.get(f"/api/v1/stories/{sid}/play", headers=h).status_code == 200


def test_other_teachers_cannot_play_or_archive(db_client, h, make_teacher, make_token):
    sid, _ = _approved_story(db_client, h)
    other = {"Authorization": f"Bearer {make_token(make_teacher('أ. سارة'))}"}
    assert db_client.get(f"/api/v1/stories/{sid}/play", headers=other).status_code == 404
    assert db_client.post(f"/api/v1/stories/{sid}/archive", headers=other).status_code == 404
