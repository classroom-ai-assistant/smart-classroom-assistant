"""J-11: a question's picture answers can lead to scenes; a scene can jump or end.
Paths stay inside the story, count as content (approval), and survive undo."""

import pytest

from tests.db.fixtures import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


def _story(client, h, n=4):
    s = client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated"}).json()
    ids = [client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": f"مشهد {i}"}).json()["id"] for i in range(n)]
    return s["id"], ids


def _branch(a, b):
    return {"kind": "question", "prompt": "وش يسوي أرنوب؟", "choices": [{"label": "يساعد", "emoji": "🤝", "goto": a}, {"label": "يمشي", "emoji": "🚶", "goto": b}]}


def test_paths_round_trip_and_reset_approval(db_client, h):
    sid, ids = _story(db_client, h)
    url = f"/api/v1/stories/{sid}/scenes"
    r = db_client.patch(f"{url}/{ids[0]}", headers=h, json={"interaction": _branch(ids[1], ids[2])})
    assert r.status_code == 200, r.text
    assert [c["goto"] for c in r.json()["interaction"]["choices"]] == [ids[1], ids[2]]
    assert db_client.patch(f"{url}/{ids[1]}", headers=h, json={"next_scene_id": ids[3]}).json()["next_scene_id"] == ids[3]
    db_client.post(f"/api/v1/stories/{sid}/approve", headers=h)
    assert db_client.patch(f"{url}/{ids[2]}", headers=h, json={"ends_story": True}).json()["ends_story"] is True
    assert db_client.get(f"/api/v1/stories/{sid}", headers=h).json()["approval_status"] == "proposed"
    # deleting the target clears the jump
    assert db_client.delete(f"{url}/{ids[3]}", headers=h).status_code == 204
    scenes = db_client.get(f"/api/v1/stories/{sid}", headers=h).json()["scenes"]
    assert scenes[1]["next_scene_id"] is None


def test_paths_stay_inside_the_story(db_client, h):
    sid, ids = _story(db_client, h, 2)
    _other, other_ids = _story(db_client, h, 1)
    url = f"/api/v1/stories/{sid}/scenes/{ids[0]}"
    assert db_client.patch(url, headers=h, json={"next_scene_id": other_ids[0]}).status_code == 422
    assert db_client.patch(url, headers=h, json={"next_scene_id": ids[0]}).status_code == 422
    assert db_client.patch(url, headers=h, json={"interaction": _branch(ids[1], other_ids[0])}).status_code == 422
    closing = [{"question": "x", "choices": [{"label": "a", "goto": ids[1]}, {"label": "b", "goto": ids[1]}]}]
    assert db_client.patch(f"/api/v1/stories/{sid}", headers=h, json={"closing_questions": closing}).status_code == 422


def test_undo_keeps_paths_on_the_restored_scenes(db_client, h):
    sid, ids = _story(db_client, h, 3)
    url = f"/api/v1/stories/{sid}/scenes"
    db_client.patch(f"{url}/{ids[0]}", headers=h, json={"interaction": _branch(ids[1], ids[2])})
    db_client.patch(f"{url}/{ids[1]}", headers=h, json={"next_scene_id": ids[2]})
    db_client.post(f"/api/v1/stories/{sid}/assistant/apply", headers=h, json={"summary": "عنوان", "changes": [{"op": "title", "text": "أرنوب الشجاع"}]})
    rev = db_client.get(f"/api/v1/stories/{sid}/revisions", headers=h).json()[0]["id"]
    back = db_client.post(f"/api/v1/stories/{sid}/revisions/{rev}/restore", headers=h).json()
    new = [s["id"] for s in back["scenes"]]
    assert set(new).isdisjoint(ids)
    assert [c["goto"] for c in back["scenes"][0]["interaction"]["choices"]] == [new[1], new[2]]
    assert back["scenes"][1]["next_scene_id"] == new[2]
