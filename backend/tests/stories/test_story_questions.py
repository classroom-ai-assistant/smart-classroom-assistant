"""J-10: question types, picture choices, and voice answers for stories (audio not stored)."""

import pytest
from pydantic import ValidationError

from app.modules.stories.ai import clean_scene
from app.modules.stories.listen import expected_of
from app.modules.stories.schemas import ClosingQuestion, Interaction
from tests.db.fixtures import requires_db
from tests.listening.test_listening import AUDIO, FakeTranscriber

CHOICES = [{"label": "جزرة", "emoji": "🥕", "correct": True}, {"label": "سمكة", "emoji": "🐟"}]


def test_choices_rules():
    q = Interaction(kind="question", prompt="وش ياكل أرنوب؟", type="comprehension", choices=CHOICES)
    assert q.choices[0].correct
    with pytest.raises(ValidationError):  # a comprehension question needs a right choice
        Interaction(kind="question", prompt="x", type="comprehension", choices=[{"label": "a"}, {"label": "b"}])
    with pytest.raises(ValidationError):  # choices are for questions
        Interaction(kind="chant", prompt="x", choices=CHOICES)
    with pytest.raises(ValidationError):
        ClosingQuestion(question="x", choices=CHOICES[:1])
    assert Interaction(kind="question", prompt="وش بيصير؟", type="prediction", choices=[{"label": "يطير"}, {"label": "ينام", "character": "boumah"}]).choices[1].character == "boumah"


def test_ai_extras_are_cleaned():
    sc = clean_scene({"narration": "x", "interaction": {"kind": "question", "prompt": "وش ياكل؟", "type": "comprehension",
                     "choices": [{"label": "جزرة", "correct": True}, {"label": "حجر", "character": "elsa"}, {"label": ""}]}})
    assert sc.interaction.type == "comprehension" and [c.label for c in sc.interaction.choices] == ["جزرة", "حجر"]
    assert sc.interaction.choices[1].character is None
    broken = clean_scene({"narration": "x", "interaction": {"kind": "question", "prompt": "ليش؟", "type": "x", "choices": [{"label": "a"}, {"label": "b"}]}})
    assert broken.interaction.prompt == "ليش؟" and broken.interaction.choices is None and broken.interaction.type is None
    assert expected_of({"expected_answers": ["جزر"], "choices": CHOICES}) == ["جزر", "جزرة"]


@pytest.fixture
def h(make_teacher, make_token):
    return {"Authorization": f"Bearer {make_token(make_teacher('أ. لمى'))}"}


@pytest.mark.integration
@requires_db
def test_listen_scene_and_closing(db_client, h):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "أرنوب", "kind": "animated", "closing_questions": [
        {"question": "وش تعلمنا؟", "type": "reflection", "expected_answers": ["نساعد"]}]}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": "x", "interaction": {
        "kind": "question", "prompt": "وش ياكل أرنوب؟", "type": "comprehension", "choices": CHOICES, "hint": "لونها برتقالي"}})
    assert sc.status_code == 201, sc.text
    audio_h = {**h, "Content-Type": "audio/webm"}
    fake = FakeTranscriber("جزرة", "سمك", "", "نلعب سوا")
    db_client.app.state.transcriber = fake
    url = f"/api/v1/stories/{s['id']}/scenes/{sc.json()['id']}/listen"
    r = db_client.post(url, headers=audio_h, content=AUDIO).json()
    assert r["result"] == "correct" and r["matched"] == "جزرة" and fake.calls[0]["keywords"] == ["جزرة"]
    r = db_client.post(url, headers=audio_h, content=AUDIO).json()
    assert r["result"] == "wrong" and r["hint"] == "لونها برتقالي"
    assert db_client.post(url, headers=audio_h, content=AUDIO).json()["result"] == "silent"
    # reflection: no wrong answer
    r = db_client.post(f"/api/v1/stories/{s['id']}/closing/0/listen", headers=audio_h, content=AUDIO).json()
    assert r["result"] == "heard" and r["heard"] == "نلعب سوا"
    assert db_client.post(f"/api/v1/stories/{s['id']}/closing/3/listen", headers=audio_h, content=AUDIO).status_code == 404


@pytest.mark.integration
@requires_db
def test_listen_needs_a_question_and_the_owner(db_client, h, make_teacher, make_token):
    s = db_client.post("/api/v1/stories", headers=h, json={"title": "x", "kind": "animated"}).json()
    sc = db_client.post(f"/api/v1/stories/{s['id']}/scenes", headers=h, json={"narration": "x"}).json()
    db_client.app.state.transcriber = FakeTranscriber("x")
    url = f"/api/v1/stories/{s['id']}/scenes/{sc['id']}/listen"
    assert db_client.post(url, headers={**h, "Content-Type": "audio/webm"}, content=AUDIO).status_code == 422
    other = {"Authorization": f"Bearer {make_token(make_teacher('أ. سارة'))}", "Content-Type": "audio/webm"}
    assert db_client.post(url, headers=other, content=AUDIO).status_code == 404
