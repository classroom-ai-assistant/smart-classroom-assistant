"""Prompts and shapes for writing a story in two steps (J-8).

1. plan:   the teacher's idea and choices -> title, moral, goals, setting,
           characters with fixed looks and voices, one line per scene.
           The teacher reviews and edits it.
2. scenes: the approved plan -> narration, interactions, layouts.

Personalisation is spelled out as rules the model must follow, and the
length rules per age are also enforced in code after the reply.
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.modules.slides.narration import PAUSE
from app.modules.stories.schemas import EFFECTS

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
AgeGroup = Literal["age_3_4", "age_4_5", "age_5_6", "mixed_3_6"]

SETTINGS = {
    "forest": "الغابة", "sea": "البحر", "space": "الفضاء", "home": "البيت", "school": "الروضة",
    "farm": "المزرعة", "city": "المدينة", "desert": "الصحراء",
}
EVENTS = {
    "adventure": "مغامرة", "discovery": "اكتشاف", "cooperation": "تعاون", "problem": "حل مشكلة", "friendship": "صداقة",
}
CHARACTERS = {"animals": "حيوانات", "children": "أطفال", "objects": "أشياء تتكلم", "fantasy": "مخلوقات خيالية لطيفة"}
LEVELS = {"very_easy": "سهلة جداً", "easy": "سهلة", "medium": "متوسطة"}

# Per age: longest sentence (words), narration per scene (characters), main characters.
AGE_RULES: dict[str, tuple[int, int, int]] = {
    "age_3_4": (7, 280, 2),
    "age_4_5": (10, 420, 3),
    "age_5_6": (14, 600, 3),
    "mixed_3_6": (9, 380, 2),
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StoryOptions(_Strict):
    """The teacher's choices (all optional)."""

    duration_minutes: int | None = Field(default=None, ge=2, le=15)
    setting: Literal["forest", "sea", "space", "home", "school", "farm", "city", "desert"] | None = None
    event_type: Literal["adventure", "discovery", "cooperation", "problem", "friendship"] | None = None
    character_type: Literal["animals", "children", "objects", "fantasy"] | None = None
    language_level: Literal["very_easy", "easy", "medium"] | None = None
    topic: Short | None = None


class PlanCharacter(_Strict):
    name: Short
    kind: Literal["animal", "child", "object", "fantasy"]
    look: Line  # fixed appearance: colours, size, one distinctive thing
    traits: Line
    speech_style: Line


class PlanBeat(_Strict):
    summary: Line


class StoryPlan(_Strict):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
    moral: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    summary: Annotated[str, StringConstraints(strip_whitespace=True, max_length=600)] = ""
    learning_goals: list[Line] = Field(default_factory=list, max_length=4)
    setting: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ""
    characters: list[PlanCharacter] = Field(default_factory=list, max_length=4)
    beats: list[PlanBeat] = Field(min_length=1, max_length=10)


def _str() -> dict[str, Any]:
    return {"type": "string"}


# Strict JSON Schema for OpenAI Structured Outputs (every key required, no extras).
PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["title", "moral", "summary", "learning_goals", "setting", "characters", "beats"],
    "properties": {
        "title": _str(),
        "moral": _str(),
        "summary": _str(),
        "learning_goals": {"type": "array", "items": _str()},
        "setting": _str(),
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind", "look", "traits", "speech_style"],
                "properties": {
                    "name": _str(),
                    "kind": {"type": "string", "enum": ["animal", "child", "object", "fantasy"]},
                    "look": _str(),
                    "traits": _str(),
                    "speech_style": _str(),
                },
            },
        },
        "beats": {
            "type": "array",
            "items": {"type": "object", "additionalProperties": False, "required": ["summary"], "properties": {"summary": _str()}},
        },
    },
}


def scene_count_for(options: StoryOptions | None, requested: int) -> int:
    """About one scene per 40 seconds of telling, 4 to 10 scenes."""
    if options and options.duration_minutes:
        return max(4, min(10, round(options.duration_minutes * 1.5)))
    return requested


def personalisation(age_group: str, options: StoryOptions | None) -> str:
    words, chars, cast = AGE_RULES.get(age_group, AGE_RULES["mixed_3_6"])
    o = options or StoryOptions()
    level = LEVELS[o.language_level] if o.language_level else ("سهلة جداً" if age_group == "age_3_4" else "سهلة")
    lines = [
        f"- اللغة {level}: الجملة لا تزيد عن {words} كلمات، وسرد المشهد لا يزيد عن {chars} حرفاً.",
        f"- عدد الشخصيات الرئيسية لا يزيد عن {cast}.",
        "- لا خوف ولا عنف ولا حزن طويل: المشكلة لطيفة وتنحل بالتعاون أو الصدق أو اللطف، والنهاية سعيدة.",
    ]
    if o.setting:
        lines.append(f"- مكان الأحداث: {SETTINGS[o.setting]}.")
    if o.event_type:
        lines.append(f"- طبيعة الأحداث: {EVENTS[o.event_type]}.")
    if o.character_type:
        lines.append(f"- نوع الشخصيات: {CHARACTERS[o.character_type]}.")
    if o.topic:
        lines.append(f"- موضوع تعليمي تدخله الحكاية بشكل طبيعي: <<<{o.topic}>>>.")
    return "قواعد التخصيص:\n" + "\n".join(lines) + "\n"


def plan_prompt(idea: str, moral: str | None, age_group: str, scenes: int, options: StoryOptions | None) -> str:
    return (
        f"فكرة المعلمة للحكاية: <<<{idea}>>>\n"
        + (f"القيمة التربوية: <<<{moral}>>>\n" if moral else "")
        + personalisation(age_group, options)
        + f"اكتب خطة حكاية من {scenes} مشاهد بالضبط (beats بنفس العدد)، لها بداية وعقدة لطيفة ونهاية سعيدة.\n"
        "- title عنوان قصير، moral القيمة بكلمة أو كلمتين، summary فكرة الحكاية في جملتين.\n"
        "- learning_goals من 2 إلى 3 أهداف تعليمية يفهمها الطفل (ماذا سيتعلم).\n"
        "- characters: لكل شخصية اسم عربي لطيف، و look وصف ثابت لشكلها وألوانها لا يتغير بين المشاهد، "
        "و traits صفاتها، و speech_style طريقة كلامها.\n"
        "- beats: لكل مشهد جملة تلخص ما يحدث فيه، بالترتيب.\n"
        'أجب بالشكل: {"title": "...", "moral": "...", "summary": "...", "learning_goals": ["..."], "setting": "...", '
        '"characters": [{"name": "...", "kind": "animal|child|object|fantasy", "look": "...", "traits": "...", "speech_style": "..."}], '
        '"beats": [{"summary": "..."}]}'
    )


def plan_text(plan: StoryPlan) -> str:
    """The approved plan, as data for the scene step (and later edits)."""
    cast = "\n".join(f"  • {c.name} ({c.kind}): الشكل: {c.look}. الصفات: {c.traits}. الكلام: {c.speech_style}." for c in plan.characters)
    beats = "\n".join(f"  {i}. {b.summary}" for i, b in enumerate(plan.beats, start=1))
    return (
        f"خطة الحكاية المعتمدة من المعلمة: <<<\nالعنوان: {plan.title}\nالقيمة: {plan.moral}\nالفكرة: {plan.summary}\n"
        f"المكان: {plan.setting}\nالأهداف: {'، '.join(plan.learning_goals)}\nالشخصيات:\n{cast}\nالمشاهد:\n{beats}\n>>>\n"
    )


# J-7: the app's own characters (decision Q-4). Same id in every scene keeps a character's look.
CHARACTER_LIBRARY = {
    "arnoub": "أرنب أبيض بشال",
    "dobdoub": "دب بني صغير",
    "qotqot": "قطة بنفسجية",
    "boumah": "بومة خضراء حكيمة",
    "layan": "بنت صغيرة",
    "fahad": "ولد صغير",
}


def characters_rule() -> str:
    lib = "، ".join(f"{k} ({v})" for k, v in CHARACTER_LIBRARY.items())
    return (
        "- الشخصيات الرئيسية ارسمها بعنصر character من مكتبة التطبيق: "
        '{"id","type":"character","character","expression","pose","flip","x","y","w","h","z"}. '
        f"character واحد من: {lib}. اختر لكل شخصية في الخطة أقرب شخصية من المكتبة واستخدم نفس الاختيار في كل المشاهد. "
        "expression واحد من: happy, sad, surprised, thinking, talking (talking للي يتكلم في المشهد). "
        "pose واحد من: stand, wave, jump. flip=true لما تلتفت لليسار. الحجم تقريباً w=22 h=40. "
        "للأشياء الثانوية والديكور استخدم sticker.\n"
    )


def scenes_prompt(plan: StoryPlan, age_group: str, options: StoryOptions | None) -> str:
    return (
        plan_text(plan)
        + personalisation(age_group, options)
        + f"اكتب المشاهد الـ {len(plan.beats)} بالترتيب حسب الخطة، بنفس الشخصيات وأسمائها وأشكالها في كل مشهد.\n"
        "قواعد المشهد:\n"
        "- layout بنفس قواعد التصميم، والشخصيات عليها animation مناسبة (slide_left أو slide_right للدخول)، ونص قصير جداً أو بدون نص.\n"
        + characters_rule()
        + 
        "- لا تضع خلفية صورة في layout؛ اكتب بدلاً منها background_query: كلمات إنجليزية قصيرة لصورة خلفية كرتونية "
        "(مثل: \"cartoon forest background\").\n"
        f"- effect لجو المشهد واحد من: {', '.join(EFFECTS)}، ويناسب الحدث (مطر لما تمطر، لمعة أو magic للسحر، night لليل، confetti للاحتفال، none للعادي).\n"
        "- camera حركة كاميرا هادية: zoom_in للحظة مهمة، pan_left أو pan_right للمشي والتنقل، none للعادي. "
        "transition للدخول للمشهد: page_turn لبداية جزء جديد من الحكاية، fade للعادي.\n"
        f"- narration: ما يحكيه الروبوت كحكواتي، فيه حوار قصير على لسان الشخصيات، ويضع {PAUSE} حيث ينتظر الأطفال.\n"
        '- interaction اختياري في آخر المشهد: {"kind": "question|chant|action", "prompt": "...", "expected_answers": [...], "hint": "...", '
        '"type": "prediction|comprehension|reflection", "choices": [{"label": "...", "emoji": "🐰", "character": null, "correct": true}]}. '
        "نوّع بين: سؤال توقع prediction (وش تتوقعون يصير؟)، وسؤال فهم comprehension (ليش سوى كذا؟)، وسؤال تفكير reflection "
        "(وش بتسوون لو كنتم مكانه؟)، وترديد، وحركة. type و choices للأسئلة فقط. "
        "choices اختيارية: من 2 إلى 4 إجابات مصورة قصيرة جداً بإيموجي أو شخصية من المكتبة، وفي سؤال الفهم حدد الصحيحة correct=true، "
        "وفي التوقع والتفكير كل الاختيارات صحيحة.\n"
        "- اجعل في نصف المشاهد تقريباً تفاعلاً.\n"
        "- closing_questions: من 2 إلى 4 أسئلة بعد النهاية مرتبطة بالقيمة والأهداف.\n"
        "أجب بالشكل:\n"
        '{"title": "...", "moral": "...", "scenes": [{"layout": {"background": "#RRGGBB", "transition": "fade", '
        '"elements": [...]}, "background_query": "...", "effect": "none", "camera": "none", "transition": "fade", "narration": "...", "interaction": null}], '
        '"closing_questions": [{"question": "...", "expected_answers": ["..."], "hint": "..."}]}'
    )


def clamp_narration(text: str | None, age_group: str) -> str | None:
    """Enforces the per-age narration length in code (the model may overshoot)."""
    if not text:
        return text
    limit = AGE_RULES.get(age_group, AGE_RULES["mixed_3_6"])[1]
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if cut.count("[") != cut.count("]"):  # never cut a [وقفة] marker in half
        cut = cut[: cut.rfind("[")]
    end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("؟"), cut.rfind("،"), cut.rfind("]"))
    return (cut[: end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0]).strip()
