"""J-5/J-6: camera, page transition and beats per scene; six more effects.
Stage settings are presentation, so they keep an approved story approved."""

import pytest

from app.modules.stories.ai import clean_scene
from tests.db.fixtures import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


LAYOUT = {"background": "#BCE8DE", "elements": [{"id": "c1", "type": "character", "character": "arnoub", "x": 10, "y": 40, "w": 22, "h": 40}]}


def test_stage_settings_round_trip_and_keep_approval(db_client, h):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated"}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={
        "narration": "كان يا ما كان [وقفة] وبعدين", "layout": LAYOUT, "camera": "zoom_in", "transition": "page_turn",
        "beats": [{"element_id": "c1", "part": 1}], "effect": "fireflies",
    })
    assert sc.status_code == 201, sc.text
    body = sc.json()
    assert (body["camera"], body["transition"], body["beats"], body["effect"]) == ("zoom_in", "page_turn", [{"element_id": "c1", "part": 1}], "fireflies")
    assert db_client.post(f"/api/v1/stories/{s['id']}/approve", headers=h).json()["approval_status"] == "approved"
    r = db_client.patch(f"/api/v1/stories/{s['id']}/scenes/{body['id']}", headers=h, json={"camera": "pan_left", "transition": "slide", "beats": []})
    assert r.status_code == 200 and r.json()["camera"] == "pan_left"
    assert db_client.get(f"/api/v1/stories/{s['id']}", headers=h).json()["approval_status"] == "approved"
    db_client.patch(f"/api/v1/stories/{s['id']}/scenes/{body['id']}", headers=h, json={"effect": "night"})
    assert db_client.get(f"/api/v1/stories/{s['id']}", headers=h).json()["approval_status"] == "proposed"


@pytest.mark.parametrize("bad", [{"camera": "spin"}, {"transition": "explode"}, {"beats": [{"element_id": "c1", "part": 99}]}, {"camera": None}])
def test_invalid_stage_settings(db_client, h, bad):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "x", "kind": "animated"}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": "x"}).json()
    assert sc["camera"] == "none" and sc["transition"] == "fade" and sc["beats"] == []
    assert db_client.patch(f"/api/v1/stories/{s['id']}/scenes/{sc['id']}", headers=h, json=bad).status_code == 422


def test_ai_scene_keeps_known_camera_only():
    a = clean_scene({"narration": "x", "camera": "zoom_in", "transition": "page_turn"})
    b = clean_scene({"narration": "x", "camera": "spin", "transition": "boom"})
    assert (a.camera, a.transition) == ("zoom_in", "page_turn") and (b.camera, b.transition) == ("none", "fade")
