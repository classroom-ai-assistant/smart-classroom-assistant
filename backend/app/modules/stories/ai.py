"""AI for stories (approved 2026-12-02). Drafts only: nothing is saved until
the teacher creates the story and its scenes through the normal API.

- POST /api/v1/stories/generate {idea, moral?, age_group, scene_count}
  -> a whole animated story: title, moral, scenes (layout with moving
     stickers, a background search query for the free image library,
     narration with pauses, a mood effect, an optional interaction) and
     closing questions («وش تعلمنا؟»).
- POST /api/v1/stories/{id}/closing-questions/suggest
  -> closing questions for an existing story (animated or video).

Backgrounds are never drawn by AI (no image tokens): the model writes an
English search query; the app fetches a free Pixabay picture for it.
Only the teacher's idea and the story's own text are sent to the model.
"""

import logging
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.ai import prompts
from app.modules.ai.client import AiReplyFormatError
from app.modules.ai.deps import AiRateLimiter, get_ai_limiter
from app.modules.pages.layout import CHARACTERS, Layout
from app.modules.slides.ai import clean_slide
from app.modules.slides.design_prompts import design_rules
from app.modules.slides.narration import PAUSE, clean_pauses
from app.modules.stories.schemas import EFFECTS, ClosingQuestion, Interaction

CAMERAS = ("none", "zoom_in", "zoom_out", "pan_left", "pan_right")
TRANSITIONS_STAGE = ("none", "fade", "page_turn", "slide")
from app.modules.stories.story_prompts import (
    PLAN_SCHEMA,
        StoryOptions,
    StoryPlan,
    clamp_narration,
    personalisation,
    plan_prompt,
    scene_count_for,
    scenes_prompt,
)
from app.modules.stories.writer import StoryWriter, get_story_writer
from app.shared.errors.exceptions import AiFailedError, NotFoundError

logger = logging.getLogger("app.ai")

router = APIRouter(prefix="/api/v1/stories", tags=["stories (AI)"])

Idea = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
MoralIn = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GenerateStory(_Strict):
    idea: Idea
    moral: MoralIn | None = None
    age_group: Literal["age_3_4", "age_4_5", "age_5_6", "mixed_3_6"] = "mixed_3_6"
    scene_count: int = Field(default=6, ge=4, le=10)
    options: StoryOptions | None = None
    # J-8: the plan the teacher reviewed (from POST /plan); without it the story is written in one step.
    plan: StoryPlan | None = None


class PlanRequest(_Strict):
    idea: Idea
    moral: MoralIn | None = None
    age_group: Literal["age_3_4", "age_4_5", "age_5_6", "mixed_3_6"] = "mixed_3_6"
    scene_count: int = Field(default=6, ge=4, le=10)
    options: StoryOptions | None = None


class SceneDraft(BaseModel):
    layout: Layout
    narration: str | None
    effect: str
    interaction: Interaction | None
    camera: str = "none"
    transition: str = "fade"
    background_query: str | None  # English words for the free image search


class StoryDraft(BaseModel):
    title: str
    moral: str | None
    scenes: list[SceneDraft]
    closing_questions: list[ClosingQuestion]
    requested: int


class SuggestedQuestions(BaseModel):
    closing_questions: list[ClosingQuestion]


def story_prompt(data: GenerateStory) -> str:
    return (
        f"فكرة المعلمة للحكاية: <<<{data.idea}>>>\n"
        + (f"القيمة التربوية: <<<{data.moral}>>>\n" if data.moral else "")
        + personalisation(data.age_group, data.options)
        + f"اكتب حكاية تفاعلية من {data.scene_count} مشاهد بالضبط، لها بداية وعقدة لطيفة ونهاية سعيدة.\n"
        "قواعد الحكاية:\n"
        "- بطل أو بطلان من الحيوانات أو الأشياء، بأسماء عربية لطيفة، وتبقى الشخصيات نفسها في كل المشاهد.\n"
        "- كل مشهد: layout بنفس قواعد التصميم، الشخصيات ملصقات (sticker) كبيرة عليها animation مناسبة "
        "(bounce أو wiggle للكلام، slide_left أو slide_right للدخول)، ونص قصير جداً أو بدون نص.\n"
        "- لا تضع خلفية صورة في layout؛ اكتب بدلاً منها background_query: كلمات إنجليزية قصيرة لصورة خلفية كرتونية "
        "(مثل: \"cartoon forest background\"، \"cartoon river illustration\").\n"
        f"- effect لجو المشهد واحد من: {', '.join(EFFECTS)}.\n"
        f"- narration: ما يحكيه الروبوت في المشهد كحكواتي (حتى 600 حرف)، ويضع {PAUSE} حيث ينتظر الأطفال "
        "بعد سؤال أو «قولوا معي».\n"
        '- interaction اختياري في آخر المشهد: {"kind": "question|chant|action", "prompt": "...", '
        '"expected_answers": [...], "hint": "..."} — مثل: «وش تتوقعون يصير؟»، «قولوا معي: الصدق منجاة»، «صفّقوا ثلاث مرات».\n'
        "- اجعل في نصف المشاهد تقريباً تفاعلاً، ونوّع بين السؤال والترديد والحركة.\n"
        "- closing_questions: من 2 إلى 4 أسئلة بعد نهاية الحكاية: ماذا تعلمنا؟ ماذا فعل البطل؟ ماذا نفعل نحن لو كنا مكانه؟\n"
        "أجب بالشكل:\n"
        '{"title": "...", "moral": "...", "scenes": [{"layout": {"background": "#RRGGBB", "transition": "fade", '
        '"elements": [...]}, "background_query": "...", "effect": "none", "narration": "...", "interaction": null}], '
        '"closing_questions": [{"question": "...", "expected_answers": ["..."], "hint": "..."}]}'
    )


def clean_ask_extras(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    """J-10: question type and picture choices from the model; anything broken is dropped (never the question)."""
    if kind != "question":
        return {}
    qtype = raw.get("type") if raw.get("type") in ("prediction", "comprehension", "reflection") else None
    choices = []
    for c in (raw.get("choices") or [])[:4] if isinstance(raw.get("choices"), list) else []:
        if isinstance(c, dict) and str(c.get("label") or "").strip():
            choices.append({
                "label": str(c["label"]).strip()[:40],
                "emoji": (str(c["emoji"]).strip()[:8] or None) if c.get("emoji") else None,
                "character": c.get("character") if c.get("character") in CHARACTERS else None,
                "correct": bool(c.get("correct", False)),
            })
    out: dict[str, Any] = {"type": qtype} if qtype else {}
    open_q = qtype in ("prediction", "reflection")
    if len(choices) >= 2 and (open_q or any(c["correct"] for c in choices)):
        out["choices"] = choices
    return out


def _clean_questions(raw: Any) -> list[ClosingQuestion]:
    out: list[ClosingQuestion] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            out.append(
                ClosingQuestion.model_validate(
                    {
                        "question": str(item.get("question") or "")[:300],
                        "expected_answers": [str(a)[:100] for a in (item.get("expected_answers") or [])[:10] if str(a).strip()],
                        "hint": (str(item["hint"])[:300] if item.get("hint") else None),
                        **clean_ask_extras(item, "question"),
                    }
                )
            )
        except ValidationError:
            continue
    return out[:5]


def clean_scene(raw: Any) -> SceneDraft | None:
    if not isinstance(raw, dict):
        return None
    slide = clean_slide({"layout": raw.get("layout") or {"elements": []}})
    layout = slide.layout if slide else Layout()
    narration = clean_pauses(str(raw.get("narration") or ""))[:2000].strip() or None
    if not narration and not layout.elements:
        return None
    interaction = None
    if isinstance(raw.get("interaction"), dict):
        i = raw["interaction"]
        kind = i.get("kind") if i.get("kind") in ("question", "chant", "action") else "question"
        try:
            interaction = Interaction.model_validate(
                {
                    "kind": kind,
                    "prompt": str(i.get("prompt") or "")[:300],
                    "expected_answers": [str(a)[:100] for a in (i.get("expected_answers") or [])[:10] if str(a).strip()],
                    "hint": (str(i["hint"])[:300] if i.get("hint") else None),
                    **clean_ask_extras(i, kind),
                }
            )
        except ValidationError:
            interaction = None
    query = str(raw.get("background_query") or "").strip()[:80] or None
    effect = raw.get("effect") if raw.get("effect") in EFFECTS else "none"
    camera = raw.get("camera") if raw.get("camera") in CAMERAS else "none"
    transition = raw.get("transition") if raw.get("transition") in TRANSITIONS_STAGE else "fade"
    return SceneDraft(
        layout=layout, narration=narration, effect=effect, interaction=interaction, background_query=query,
        camera=camera, transition=transition,
    )


def clean_plan(raw: Any, scenes: int) -> StoryPlan | None:
    """Keeps a usable plan: trims to the asked number of beats, drops broken characters."""
    if not isinstance(raw, dict):
        return None
    beats = [{"summary": str(b.get("summary") or "")[:300]} for b in (raw.get("beats") or []) if isinstance(b, dict)]
    beats = [b for b in beats if b["summary"].strip()][:scenes]
    cast = []
    for c in (raw.get("characters") or [])[:4]:
        if isinstance(c, dict) and str(c.get("name") or "").strip():
            cast.append({
                "name": str(c["name"])[:120],
                "kind": c.get("kind") if c.get("kind") in ("animal", "child", "object", "fantasy") else "animal",
                **{k: (str(c.get(k) or "").strip()[:300] or "—") for k in ("look", "traits", "speech_style")},
            })
    try:
        return StoryPlan.model_validate({
            "title": str(raw.get("title") or "").strip()[:150],
            "moral": str(raw.get("moral") or "").strip()[:80],
            "summary": str(raw.get("summary") or "").strip()[:600],
            "learning_goals": [str(g)[:300] for g in (raw.get("learning_goals") or [])[:4] if str(g).strip()],
            "setting": str(raw.get("setting") or "").strip()[:120],
            "characters": cast,
            "beats": beats,
        })
    except ValidationError:
        return None


@router.post("/plan", response_model=StoryPlan, summary="AI drafts a story plan for the teacher to review (not saved)")
async def plan_story(
    data: PlanRequest,
    db: TeacherDatabase = Depends(get_teacher_database),
    writer: StoryWriter = Depends(get_story_writer),
    limiter: AiRateLimiter = Depends(get_ai_limiter),
) -> StoryPlan:
    limiter.check(db.teacher.id)
    scenes = scene_count_for(data.options, data.scene_count)
    prompt = plan_prompt(data.idea, data.moral, data.age_group, scenes, data.options)
    for attempt in range(2):
        try:
            raw = await writer.json(
                prompts.system_prompt(data.age_group), prompt + (prompts.retry_note("الخطة ناقصة") if attempt else ""),
                task="plan", schema=PLAN_SCHEMA, name="story_plan",
            )
        except AiReplyFormatError:
            continue
        plan = clean_plan(raw, scenes)
        if plan and plan.title:
            if not plan.moral and data.moral:
                plan = plan.model_copy(update={"moral": data.moral})
            return plan
    raise AiFailedError()


@router.post("/generate", response_model=StoryDraft, summary="AI writes an animated story (draft, not saved)")
async def generate_story(
    data: GenerateStory,
    db: TeacherDatabase = Depends(get_teacher_database),
    writer: StoryWriter = Depends(get_story_writer),
    limiter: AiRateLimiter = Depends(get_ai_limiter),
) -> StoryDraft:
    limiter.check(db.teacher.id)
    system = prompts.system_prompt(data.age_group) + design_rules()
    if data.plan:
        wanted = len(data.plan.beats)
        prompt = scenes_prompt(data.plan, data.age_group, data.options)
    else:
        wanted = scene_count_for(data.options, data.scene_count)
        prompt = story_prompt(data.model_copy(update={"scene_count": wanted}))
    for attempt in range(2):
        try:
            raw = await writer.json(system, prompt + (prompts.retry_note("لا توجد مشاهد صالحة") if attempt else ""), task="scenes")
        except AiReplyFormatError:
            continue
        if not isinstance(raw, dict):
            continue
        scenes = [s for r in (raw.get("scenes") or [])[:wanted] if (s := clean_scene(r))]
        scenes = [s.model_copy(update={"narration": clamp_narration(s.narration, data.age_group)}) for s in scenes]
        title = str(raw.get("title") or (data.plan.title if data.plan else "")).strip()[:150]
        if scenes and title:
            if len(scenes) < wanted:
                logger.info("ai story kept %s of %s scenes", len(scenes), wanted)
            moral = str(raw.get("moral") or (data.plan.moral if data.plan else "") or data.moral or "").strip()[:80] or None
            return StoryDraft(
                title=title,
                moral=moral,
                scenes=scenes,
                closing_questions=_clean_questions(raw.get("closing_questions")),
                requested=wanted,
            )
    raise AiFailedError()


@router.post(
    "/{story_id}/closing-questions/suggest",
    response_model=SuggestedQuestions,
    summary="AI suggests «وش تعلمنا؟» questions (draft, not saved)",
)
async def suggest_closing_questions(
    story_id: UUID,
    db: TeacherDatabase = Depends(get_teacher_database),
    writer: StoryWriter = Depends(get_story_writer),
    limiter: AiRateLimiter = Depends(get_ai_limiter),
) -> SuggestedQuestions:
    async with db.transaction() as conn:
        story = await conn.fetchrow(
            "select title, moral, age_group::text as age_group from public.stories where id = $1 and teacher_id = $2",
            story_id,
            db.teacher.id,
        )
        if story is None:
            raise NotFoundError("الحكاية غير موجودة")
        texts = [
            r["narration"]
            for r in await conn.fetch(
                "select narration from public.story_scenes where story_id = $1 and narration is not null order by order_index",
                story_id,
            )
        ] + [r["prompt"] for r in await conn.fetch("select prompt from public.story_cues where story_id = $1 order by at_seconds", story_id)]
    limiter.check(db.teacher.id)
    body = "\n".join(t.replace(PAUSE, " ") for t in texts)[:6000]
    prompt = (
        f"عنوان الحكاية: <<<{story['title']}>>>\n"
        + (f"القيمة: <<<{story['moral']}>>>\n" if story["moral"] else "")
        + (f"نص الحكاية: <<<{body}>>>\n" if body else "")
        + "اكتب من 2 إلى 4 أسئلة للأطفال بعد نهاية الحكاية: ماذا تعلمنا؟ ماذا استفدنا؟ ماذا نفعل لو كنا مكان البطل؟\n"
        'أجب بالشكل: {"closing_questions": [{"question": "...", "expected_answers": ["..."], "hint": "..."}]}'
    )
    for _ in range(2):
        try:
            raw = await writer.json(prompts.system_prompt(story["age_group"]), prompt, task="closing")
        except AiReplyFormatError:
            continue
        questions = _clean_questions(raw.get("closing_questions") if isinstance(raw, dict) else None)
        if questions:
            return SuggestedQuestions(closing_questions=questions)
    raise AiFailedError()


# ------------------------------------------------------------------ J-13
ActivityKind = Literal["art", "movement", "talk", "game", "craft", "music"]


class Activity(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    kind: ActivityKind
    minutes: int = Field(ge=3, le=30)
    materials: list[str] = Field(default_factory=list, max_length=6)
    steps: list[str] = Field(min_length=1, max_length=5)


class SuggestedActivities(BaseModel):
    activities: list[Activity]


ACTIVITIES_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["activities"],
    "properties": {"activities": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["title", "kind", "minutes", "materials", "steps"],
        "properties": {
            "title": {"type": "string"}, "kind": {"type": "string", "enum": list(ActivityKind.__args__)},  # type: ignore[attr-defined]
            "minutes": {"type": "integer"}, "materials": {"type": "array", "items": {"type": "string"}},
            "steps": {"type": "array", "items": {"type": "string"}},
        },
    }}},
}


def clean_activities(raw: Any) -> list[Activity]:
    out: list[Activity] = []
    for a in (raw.get("activities") if isinstance(raw, dict) else None) or []:
        if not isinstance(a, dict):
            continue
        try:
            out.append(Activity(
                title=str(a.get("title") or "").strip()[:80],
                kind=a.get("kind") if a.get("kind") in ActivityKind.__args__ else "talk",  # type: ignore[attr-defined]
                minutes=min(30, max(3, int(a.get("minutes") or 10))),
                materials=[str(m).strip()[:60] for m in (a.get("materials") or [])[:6] if str(m).strip()],
                steps=[str(x).strip()[:200] for x in (a.get("steps") or [])[:5] if str(x).strip()],
            ))
        except (ValidationError, ValueError, TypeError):
            continue
    return out[:4]


@router.post(
    "/{story_id}/activities/suggest",
    response_model=SuggestedActivities,
    summary="AI suggests classroom activities linked to the story (draft, not saved)",
)
async def suggest_activities(
    story_id: UUID,
    db: TeacherDatabase = Depends(get_teacher_database),
    writer: StoryWriter = Depends(get_story_writer),
    limiter: AiRateLimiter = Depends(get_ai_limiter),
) -> SuggestedActivities:
    async with db.transaction() as conn:
        story = await conn.fetchrow(
            "select title, moral, age_group::text as age_group, bible from public.stories where id = $1 and teacher_id = $2",
            story_id, db.teacher.id,
        )
    if story is None:
        raise NotFoundError("الحكاية غير موجودة")
    limiter.check(db.teacher.id)
    bible = story["bible"] if isinstance(story["bible"], dict) else {}
    goals = "، ".join(str(g) for g in bible.get("learning_goals") or [])
    cast = "، ".join(str(c.get("name")) for c in bible.get("characters") or [] if isinstance(c, dict))
    prompt = (
        f"حكاية للأطفال بعنوان <<<{story['title']}>>>"
        + (f"، قيمتها <<<{story['moral']}>>>" if story["moral"] else "")
        + (f"، أهدافها: <<<{goals}>>>" if goals else "")
        + (f"، شخصياتها: <<<{cast}>>>" if cast else "")
        + ".\nاقترح 3 أنشطة صفية قصيرة بعد الحكاية تربط القيمة بحياة الطفل، متنوعة بين: art (رسم وتلوين)، movement (حركة)، "
        "talk (حوار)، game (لعبة)، craft (عمل يدوي)، music (أنشودة). مواد بسيطة موجودة في الروضة، وخطوات قصيرة جداً، "
        "وآمنة (بدون أدوات حادة أو أشياء صغيرة تنبلع).\n"
        'أجب بالشكل: {"activities": [{"title": "...", "kind": "art", "minutes": 10, "materials": ["..."], "steps": ["..."]}]}'
    )
    for _ in range(2):
        try:
            raw = await writer.json(prompts.system_prompt(story["age_group"]), prompt, task="activities", schema=ACTIVITIES_SCHEMA, name="activities")
        except AiReplyFormatError:
            continue
        activities = clean_activities(raw)
        if activities:
            return SuggestedActivities(activities=activities)
    raise AiFailedError()
