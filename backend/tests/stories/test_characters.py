"""J-7: the app's own characters are a layout element (lessons and stories),
validated by id, expression and pose; AI scenes may use them."""

import pytest
from pydantic import ValidationError

from app.modules.pages.layout import Layout
from app.modules.slides.ai import clean_slide
from app.modules.stories.story_prompts import (
    CHARACTER_LIBRARY,
    StoryPlan,
    scenes_prompt,
)

BOX = {"id": "c1", "x": 10, "y": 40, "w": 22, "h": 40}


def test_character_element_is_validated():
    layout = Layout.model_validate({"elements": [{**BOX, "type": "character", "character": "arnoub", "expression": "talking", "pose": "wave", "flip": True}]})
    el = layout.elements[0]
    assert (el.character, el.expression, el.pose, el.flip) == ("arnoub", "talking", "wave", True)
    assert Layout.model_validate({"elements": [{**BOX, "type": "character", "character": "layan"}]}).elements[0].pose == "stand"
    for bad in ({"character": "mickey"}, {"character": "fahad", "expression": "angry"}, {"character": "fahad", "pose": "fly"}):
        with pytest.raises(ValidationError):
            Layout.model_validate({"elements": [{**BOX, "type": "character", **bad}]})


def test_ai_characters_are_cleaned():
    slide = clean_slide({"layout": {"elements": [
        {**BOX, "type": "character", "character": "dobdoub", "expression": "angry", "pose": "jump"},
        {**BOX, "id": "c2", "type": "character", "character": "not-ours"},
    ]}})
    assert slide is not None
    [el] = slide.layout.elements
    assert (el.character, el.expression, el.pose) == ("dobdoub", "happy", "jump")


def test_scene_prompt_offers_the_library():
    plan = StoryPlan.model_validate({
        "title": "t", "moral": "m", "summary": "s", "learning_goals": [], "setting": "g",
        "characters": [{"name": "أرنوب", "kind": "animal", "look": "أرنب", "traits": "لطيف", "speech_style": "هادئ"}],
        "beats": [{"summary": "a"}] * 4,
    })
    p = scenes_prompt(plan, "age_4_5", None)
    assert all(k in p for k in CHARACTER_LIBRARY) and "نفس الاختيار في كل المشاهد" in p
