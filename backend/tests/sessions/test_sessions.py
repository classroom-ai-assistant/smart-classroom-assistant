"""Sessions and kids-mode PIN on the local Postgres (role authenticated + RLS)."""

import asyncio
from uuid import UUID, uuid4

import asyncpg
import pytest

from tests.db.fixtures import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture
def teacher(make_teacher, make_token):
    tid = make_teacher("أ. لمى")
    return {"id": tid, "headers": {"Authorization": f"Bearer {make_token(tid)}"}}


def _lesson(client, h, slides=2):
    lesson = client.post("/api/v1/lessons", headers=h, json={"title": "الألوان", "topic": "الألوان", "age_group": "age_4_5"}).json()
    ids = []
    for i in range(slides):
        body = {"layout": {"elements": [{"id": "t", "type": "text", "text": f"ش{i}", "x": 1, "y": 1, "w": 50, "h": 20}]}}
        ids.append(client.post(f"/api/v1/lessons/{lesson['id']}/slides", headers=h, json=body).json()["id"])
    return lesson["id"], ids


@pytest.fixture
def admin_db(migrated_dsn):
    """Run SQL as the admin (outside RLS) to inspect or age rows."""

    def run(sql: str, *args):
        async def go():
            conn = await asyncpg.connect(migrated_dsn)
            try:
                return [tuple(r) for r in await conn.fetch(sql, *[UUID(a) if isinstance(a, str) else a for a in args])]
            finally:
                await conn.close()

        return asyncio.run(go())

    return run


def _pin(client, h, pin="1234"):
    assert client.put("/api/v1/me/kids-mode-pin", headers=h, json={"pin": pin}).status_code == 200


def _events(admin_db, session_id):
    return admin_db("select event_type::text, code from public.session_events where session_id = $1 order by id", session_id)


def test_start_requires_ready_lesson_and_pin(db_client, teacher):
    h = teacher["headers"]
    empty, _ = _lesson(db_client, h, slides=0)
    lid, _ = _lesson(db_client, h)
    r = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"})
    assert r.status_code == 422 and r.json()["error"]["details"][0] == {"field": "kids_mode_pin", "type": "required"}
    _pin(db_client, h)
    r = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": empty, "run_mode": "robot"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["type"] == "not_ready"
    assert db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": str(uuid4()), "run_mode": "robot"}).status_code == 404
    assert db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "tv"}).status_code == 422


def test_full_session_flow(db_client, teacher, admin_db):
    h = teacher["headers"]
    _pin(db_client, h)
    lid, (s1, s2) = _lesson(db_client, h)
    assert db_client.get("/api/v1/sessions/active", headers=h).json() == {"session": None}

    r = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "class_screen"})
    assert r.status_code == 201, r.text
    s = r.json()
    assert (s["state"], s["ai_enabled"], s["current_slide_id"], s["lesson_title"]) == ("running", True, s1, "الألوان")
    sid = s["id"]

    # one open session per teacher
    r = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"})
    assert r.status_code == 409 and r.json()["error"]["details"][0]["type"] == "already_active"
    assert db_client.get("/api/v1/sessions/active", headers=h).json()["session"]["id"] == sid

    url = f"/api/v1/sessions/{sid}"
    r = db_client.patch(url, headers=h, json={"current_slide_id": s2, "ai_enabled": False})
    assert r.status_code == 200 and r.json()["current_slide_id"] == s2 and r.json()["ai_enabled"] is False
    assert db_client.patch(url, headers=h, json={"state": "paused"}).json()["state"] == "paused"
    assert db_client.patch(url, headers=h, json={"state": "paused"}).status_code == 200  # no change, no event
    assert db_client.patch(url, headers=h, json={"state": "running", "ai_enabled": True}).json()["state"] == "running"
    other_lesson, (foreign,) = _lesson(db_client, h, slides=1)
    r = db_client.patch(url, headers=h, json={"current_slide_id": foreign})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["type"] == "not_in_lesson"
    assert db_client.patch(url, headers=h, json={"state": "ended"}).status_code == 422

    assert db_client.post(f"{url}/errors", headers=h, json={"code": "ERR-03"}).status_code == 204
    assert db_client.post(f"{url}/errors", headers=h, json={"code": "الطفل قال"}).status_code == 422

    r = db_client.post(f"{url}/end", headers=h)
    assert r.status_code == 200 and r.json()["state"] == "ended" and r.json()["ended_at"]
    assert db_client.post(f"{url}/end", headers=h).status_code == 200  # idempotent
    assert db_client.patch(url, headers=h, json={"state": "paused"}).status_code == 409
    assert db_client.get("/api/v1/sessions/active", headers=h).json() == {"session": None}

    assert _events(admin_db, sid) == [
        ("started", None), ("ai_stopped", None), ("activity_changed", None), ("paused", None),
        ("resumed", None), ("ai_resumed", None), ("error", "ERR-03"), ("ended", None),
    ]
    # a new session can start after the old one ended
    assert db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"}).status_code == 201


def test_deleting_current_slide_clears_position(db_client, teacher):
    h = teacher["headers"]
    _pin(db_client, h)
    lid, (s1, _) = _lesson(db_client, h)
    sid = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"}).json()["id"]
    assert db_client.delete(f"/api/v1/lessons/{lid}/slides/{s1}", headers=h).status_code == 204
    assert db_client.get("/api/v1/sessions/active", headers=h).json()["session"]["current_slide_id"] is None


def test_other_teacher_cannot_touch_session(db_client, teacher, make_teacher, make_token):
    h = teacher["headers"]
    _pin(db_client, h)
    lid, _ = _lesson(db_client, h)
    sid = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"}).json()["id"]
    o = {"Authorization": f"Bearer {make_token(make_teacher('أ. هند'))}"}
    assert db_client.patch(f"/api/v1/sessions/{sid}", headers=o, json={"state": "paused"}).status_code == 404
    assert db_client.post(f"/api/v1/sessions/{sid}/end", headers=o).status_code == 404
    assert db_client.post(f"/api/v1/sessions/{sid}/errors", headers=o, json={"code": "ERR-01"}).status_code == 404
    _pin(db_client, o)
    assert db_client.post("/api/v1/sessions", headers=o, json={"lesson_id": lid, "run_mode": "robot"}).status_code == 404


def test_old_events_purged_on_start(db_client, teacher, admin_db):
    h = teacher["headers"]
    _pin(db_client, h)
    lid, _ = _lesson(db_client, h)
    sid = db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"}).json()["id"]
    db_client.post(f"/api/v1/sessions/{sid}/end", headers=h)
    admin_db("update public.session_events set occurred_at = now() - interval '91 days' where session_id = $1 and event_type = 'started'", sid)
    db_client.post("/api/v1/sessions", headers=h, json={"lesson_id": lid, "run_mode": "robot"})
    assert _events(admin_db, sid) == [("ended", None)]


def test_pin_verify_and_lockout(db_client, teacher):
    h = teacher["headers"]
    url = "/api/v1/me/kids-mode-pin/verify"
    assert db_client.post(url, headers=h, json={"pin": "1234"}).status_code == 422  # no PIN yet
    _pin(db_client, h, "2468")
    assert db_client.post(url, headers=h, json={"pin": "2468"}).json() == {"ok": True, "attempts_left": 5}
    lefts = [db_client.post(url, headers=h, json={"pin": "0000"}).json()["attempts_left"] for _ in range(5)]
    assert lefts == [4, 3, 2, 1, 0]
    r = db_client.post(url, headers=h, json={"pin": "2468"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_attempts"
    assert db_client.post(url, headers=h, json={"pin": "12"}).status_code == 422
