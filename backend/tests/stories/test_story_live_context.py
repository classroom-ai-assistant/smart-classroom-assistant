"""J-12: «كلّمي» only knows what the children heard on their path — no spoilers."""

import json
from uuid import UUID

import httpx
import pytest

from app.modules.listening.live import LiveConfig
from app.modules.stories.live import cast_text, heard_so_far
from tests.db.fixtures import requires_db

A, B, C, D = (UUID(int=i) for i in range(1, 5))
SCENES = [{"id": A, "narration": "بداية"}, {"id": B, "narration": "طريق الغابة"}, {"id": C, "narration": "طريق البحر"}, {"id": D, "narration": "النهاية السعيدة"}]


def test_heard_so_far_follows_the_path():
    assert [s["narration"] for s in heard_so_far(SCENES, 2, [A, C])] == ["بداية", "طريق البحر"]  # skipped B
    assert [s["narration"] for s in heard_so_far(SCENES, 1, [])] == ["بداية", "طريق الغابة"]   # no path sent: order
    assert [s["narration"] for s in heard_so_far(SCENES, 2, [A])] == ["بداية", "طريق البحر"]   # current always included
    assert heard_so_far(SCENES, None, []) == []
    assert [s["id"] for s in heard_so_far(SCENES, 0, [A, UUID(int=99), A])] == [A]            # unknown and repeats dropped


def test_cast_without_beats():
    bible = {"setting": "الغابة", "characters": [{"name": "أرنوب", "traits": "لطيف", "speech_style": "هادئ"}], "beats": [{"summary": "سر النهاية"}]}
    text = cast_text(bible)
    assert "أرنوب" in text and "الغابة" in text and "سر النهاية" not in text
    assert cast_text(None) == ""


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


@pytest.mark.integration
@requires_db
def test_live_session_sends_only_the_heard_path(db_client, h):
    plan = {"title": "أرنوب", "moral": "الرحمة", "summary": "سر", "learning_goals": [], "setting": "الغابة",
            "characters": [{"name": "أرنوب", "kind": "animal", "look": "أرنب", "traits": "لطيف", "speech_style": "هادئ"}],
            "beats": [{"summary": "خطة سرية"}] * 4}
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated", "bible": plan,
                                                            "closing_questions": [{"question": "وش النهاية؟"}]}).json()
    ids = [db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": t}).json()["id"]
           for t in ("بداية", "طريق الغابة", "طريق البحر", "النهاية السعيدة")]
    sent = []
    db_client.app.state.live_config = LiveConfig(api_key="k", model="gpt-realtime-2.1-mini", voice="marin")
    db_client.app.state.live_http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: (sent.append(json.loads(r.content)), httpx.Response(200, json={"value": "ek", "expires_at": 1890000000}))[1]))
    r = db_client.post(f"/api/v1/stories/{s['id']}/live-session?scene_id={ids[2]}", headers=h, json={"seen": [ids[0], ids[2]]})
    assert r.status_code == 200, r.text
    ins = sent[0]["session"]["instructions"]
    assert "بداية" in ins and "▶ 2. طريق البحر" in ins and "أرنوب" in ins
    for secret in ("طريق الغابة", "النهاية السعيدة", "خطة سرية", "وش النهاية؟"):
        assert secret not in ins
    assert "وش تتوقعون أنتم" in ins
    # old clients without a body still work (scenes up to the current one)
    assert db_client.post(f"/api/v1/stories/{s['id']}/live-session?scene_id={ids[1]}", headers=h).status_code == 200
    assert "النهاية السعيدة" not in sent[1]["session"]["instructions"] and "طريق الغابة" in sent[1]["session"]["instructions"]
