"""J-9: edit a story by talking to the AI, with undo.

- POST /stories/{id}/assistant {message, scene_id?}
    The AI proposes changes; nothing is saved. Only what the request needs is
    sent: the plan summary plus the chosen scene (and its neighbours' text as
    context), or every scene's text for a whole-story request. Scenes are
    referred to by number, mapped back to ids here.
- POST /stories/{id}/assistant/apply {summary, changes}
    The teacher's accepted changes, applied in one transaction after a
    snapshot is saved (story_revisions, last 20 kept).
- GET  /stories/{id}/revisions
- POST /stories/{id}/revisions/{rev}/restore
    Saves the current state first, so a restore can itself be undone.

An approved story goes back to «مقترحة» through the J-4 triggers; the AI
never approves or publishes anything.
"""

import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.ai import prompts
from app.modules.ai.client import AiReplyFormatError
from app.modules.ai.deps import AiRateLimiter, get_ai_limiter
from app.modules.slides.narration import PAUSE, clean_pauses
from app.modules.stories.repository import CUE_COLUMNS, SCENE_COLUMNS, StoryRepository
from app.modules.stories.schemas import (
    EFFECTS,
    ClosingQuestion,
    Effect,
    Interaction,
    StoryDetail,
)
from app.modules.stories.story_prompts import (
    StoryPlan,
    clamp_narration,
    personalisation,
    plan_text,
)
from app.modules.stories.writer import StoryWriter, get_story_writer
from app.shared.errors.exceptions import (
    AiFailedError,
    NotFoundError,
    ValidationFailedError,
)

router = APIRouter(prefix="/api/v1/stories", tags=["stories (assistant)"])

KEEP_REVISIONS = 20
MAX_CHANGES = 12
STORY_NOT_FOUND = "الحكاية غير موجودة"
DEFAULT_LAYOUT: dict[str, Any] = {"background": "#FAEFE9", "elements": []}

Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Summary = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Op = Literal["title", "moral", "narration", "interaction", "effect", "add_scene", "remove_scene", "closing_questions"]
SCENE_OPS = frozenset({"narration", "interaction", "effect", "remove_scene"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssistantRequest(_Strict):
    message: Message
    scene_id: UUID | None = None  # «هذا المشهد» — otherwise the whole story


class Change(_Strict):
    """One proposed edit. `scene_id` is the scene changed, removed, or the one a new scene goes after (None = first)."""

    op: Op
    scene_id: UUID | None = None
    text: Text | None = None
    effect: Effect | None = None
    interaction: Interaction | None = None
    closing_questions: list[ClosingQuestion] | None = Field(default=None, max_length=5)
    before: str | None = None  # for the before/after card; ignored on apply


class AssistantReply(BaseModel):
    reply: str
    summary: str
    changes: list[Change]


class ApplyRequest(_Strict):
    summary: Summary
    changes: list[Change] = Field(min_length=1, max_length=MAX_CHANGES)


class RevisionOut(BaseModel):
    id: UUID
    source: str
    summary: str
    created_at: datetime


# ---------------------------------------------------------------- AI shape
def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


_S = {"type": "string"}
_Q = {
    "type": "object",
    "additionalProperties": False,
    "required": ["prompt", "expected_answers", "hint"],
    "properties": {"prompt": _S, "expected_answers": {"type": "array", "items": _S}, "hint": _nullable(_S)},
}
CHANGES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reply", "summary", "changes"],
    "properties": {
        "reply": _S,
        "summary": _S,
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["op", "scene", "text", "effect", "interaction", "closing_questions"],
                "properties": {
                    "op": {"type": "string", "enum": list(Op.__args__)},  # type: ignore[attr-defined]
                    "scene": _nullable({"type": "integer"}),
                    "text": _nullable(_S),
                    "effect": _nullable({"type": "string", "enum": list(EFFECTS)}),
                    "interaction": _nullable(
                        {**_Q, "required": ["kind", *_Q["required"]], "properties": {"kind": {"type": "string", "enum": ["question", "chant", "action"]}, **_Q["properties"]}}
                    ),
                    "closing_questions": _nullable({"type": "array", "items": {**_Q, "required": ["question", "expected_answers", "hint"], "properties": {"question": _S, "expected_answers": _Q["properties"]["expected_answers"], "hint": _Q["properties"]["hint"]}}}),
                },
            },
        },
    },
}

_OPS_HELP = (
    "العمليات المتاحة (op):\n"
    "- title / moral: text = العنوان أو القيمة الجديدة.\n"
    "- narration: scene = رقم المشهد، text = السرد الجديد كاملاً.\n"
    "- interaction: scene = رقم المشهد، interaction = {kind: question|chant|action, prompt, expected_answers, hint} أو null للحذف.\n"
    f"- effect: scene = رقم المشهد، effect واحد من: {', '.join(EFFECTS)}.\n"
    "- add_scene: scene = رقم المشهد اللي يجي بعده (0 = في البداية)، text = سرد المشهد الجديد، effect اختياري.\n"
    "- remove_scene: scene = رقم المشهد.\n"
    "- closing_questions: closing_questions = القائمة الجديدة كاملة (2 إلى 4).\n"
    "اترك الحقول غير المستخدمة null."
)


def _scene_line(n: int, scene: dict[str, Any]) -> str:
    inter = scene.get("interaction")
    extra = f" | تفاعل: {inter['kind']}: {inter['prompt']}" if isinstance(inter, dict) and inter.get("prompt") else ""
    return f"[{n}] ({scene.get('effect') or 'none'}) {(scene.get('narration') or '').replace(PAUSE, ' [وقفة] ')}{extra}"


def assistant_prompt(story: dict[str, Any], message: str, focus: int | None) -> str:
    """Only what the request needs. `focus` is the chosen scene's 0-based index."""
    plan = None
    if story.get("bible"):
        try:
            plan = StoryPlan.model_validate(story["bible"])
        except ValidationError:
            plan = None
    scenes = story.get("scenes") or []
    head = plan_text(plan) if plan else f"العنوان: <<<{story['title']}>>>\n" + (f"القيمة: <<<{story['moral']}>>>\n" if story.get("moral") else "")
    if focus is not None:
        around = [i for i in (focus - 1, focus + 1) if 0 <= i < len(scenes)]
        context = "\n".join(f"(للسياق فقط) {_scene_line(i + 1, scenes[i])[:300]}" for i in around)
        body = f"المشهد المطلوب:\n{_scene_line(focus + 1, scenes[focus])}\n{context}\n" + "عدّل هذا المشهد فقط.\n"
    else:
        lines = "\n".join(_scene_line(i + 1, s) for i, s in enumerate(scenes))[:7000]
        questions = "؛ ".join(q.get("question", "") for q in story.get("closing_questions") or [])
        body = f"المشاهد ({len(scenes)}):\n{lines}\n" + (f"أسئلة الختام: {questions}\n" if questions else "")
    return (
        head
        + body
        + personalisation(story["age_group"], None)
        + f"طلب المعلمة: <<<{message}>>>\n"
        + "اقترح أقل عدد من التعديلات يحقق الطلب، بنفس الشخصيات وأسمائها وأسلوب الحكاية. "
        + f"لا تزيد عن {MAX_CHANGES} تعديلاً. إذا الطلب غير واضح أو غير مناسب للأطفال، لا تقترح تعديلات واشرح في reply.\n"
        + _OPS_HELP
        + "\nreply: جملة أو جملتين للمعلمة باللهجة الخليجية عن اللي غيرته. summary: وصف قصير جداً للتعديل (يظهر في سجل التراجع).\n"
        + 'أجب بالشكل: {"reply": "...", "summary": "...", "changes": [{"op": "...", "scene": 1, "text": "...", "effect": null, "interaction": null, "closing_questions": null}]}'
    )


def _before(story: dict[str, Any], op: str, scene: dict[str, Any] | None) -> str | None:
    if op in ("title", "moral"):
        return story.get(op)
    if op == "closing_questions":
        return "؛ ".join(q.get("question", "") for q in story.get("closing_questions") or []) or None
    if scene is None:
        return None
    if op in ("narration", "remove_scene"):
        return scene.get("narration")
    if op == "effect":
        return scene.get("effect")
    if op == "interaction":
        inter = scene.get("interaction")
        return inter.get("prompt") if isinstance(inter, dict) else None
    return None


def clean_changes(raw: Any, story: dict[str, Any], focus: int | None) -> list[Change]:
    """Drops anything invalid, unknown scene numbers, and edits outside the chosen scene."""
    scenes = story.get("scenes") or []
    out: list[Change] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or len(out) >= MAX_CHANGES:
            continue
        op = item.get("op")
        n = item.get("scene")
        scene = None
        if op in SCENE_OPS or op == "add_scene":
            if not isinstance(n, int):
                continue
            if op == "add_scene":
                if not 0 <= n <= len(scenes) or focus is not None:
                    continue
            elif not 1 <= n <= len(scenes) or (focus is not None and n - 1 != focus):
                continue
            scene = scenes[n - 1] if n >= 1 else None
        elif focus is not None:
            continue  # a scene request never changes the whole story
        text = item.get("text")
        if op in ("narration", "add_scene") and isinstance(text, str):
            text = clamp_narration(clean_pauses(text), story["age_group"])
        inter = item.get("interaction")
        if isinstance(inter, dict) and not inter.get("hint"):
            inter = {k: v for k, v in inter.items() if k != "hint"}
        cq = item.get("closing_questions")
        if isinstance(cq, list):
            cq = [{k: v for k, v in q.items() if k != "hint" or v} for q in cq if isinstance(q, dict)]
        try:
            change = Change(
                op=op, scene_id=scene["id"] if scene else None, text=text or None, effect=item.get("effect"),
                interaction=inter, closing_questions=cq, before=_before(story, op, scene),
            )
            _check_payload(change)
        except (ValidationError, ValueError):
            continue
        out.append(change)
    return out


def _check_payload(c: Change) -> None:
    if c.op in ("title", "moral", "narration", "add_scene") and not c.text:
        raise ValueError("text required")
    if c.op == "title" and len(c.text or "") > 150 or c.op == "moral" and len(c.text or "") > 80:
        raise ValueError("too long")
    if c.op == "effect" and c.effect is None:
        raise ValueError("effect required")
    if c.op == "closing_questions" and not c.closing_questions:
        raise ValueError("questions required")
    if c.op in SCENE_OPS and c.scene_id is None:
        raise ValueError("scene required")


# ---------------------------------------------------------------- SQL
def _snapshot(story: dict[str, Any]) -> dict[str, Any]:
    def plain(v: Any) -> Any:
        return json.loads(json.dumps(v, default=str))

    return {
        "title": story["title"], "moral": story.get("moral"), "age_group": story["age_group"],
        "closing_questions": plain(story.get("closing_questions") or []), "bible": plain(story.get("bible")),
        "scenes": [{k: plain(s.get(k)) for k in ("id", "layout", "narration", "effect", "interaction", "camera", "transition", "beats", "next_scene_id", "ends_story")} for s in story.get("scenes") or []],
        "cues": [{k: plain(c.get(k)) for k in ("at_seconds", "kind", "prompt", "expected_answers", "hint")} for c in story.get("cues") or []],
    }


async def _save_revision(conn: Any, teacher_id: UUID, story_id: UUID, source: str, summary: str, snap: dict[str, Any]) -> None:
    await conn.execute(
        "insert into public.story_revisions (story_id, teacher_id, source, summary, snapshot) values ($1, $2, $3, $4, $5)",
        story_id, teacher_id, source, summary[:300], snap,
    )
    await conn.execute(
        """delete from public.story_revisions where story_id = $1 and id not in (
             select id from public.story_revisions where story_id = $1 order by created_at desc, id limit $2)""",
        story_id, KEEP_REVISIONS,
    )


async def _apply(conn: Any, teacher_id: UUID, story_id: UUID, changes: list[Change], age_group: str) -> None:
    await conn.execute("set constraints public.story_scenes_order_key deferred")
    for c in changes:
        if c.op in ("title", "moral"):
            await conn.execute(f"update public.stories set {c.op} = $2 where id = $1", story_id, c.text)
        elif c.op == "closing_questions":
            await conn.execute(
                "update public.stories set closing_questions = $2 where id = $1",
                story_id, [q.model_dump(mode="json", exclude_none=True) for q in c.closing_questions or []],
            )
        elif c.op == "narration":
            await conn.execute("update public.story_scenes set narration = $2 where id = $1", c.scene_id, clamp_narration(c.text, age_group))
        elif c.op == "effect":
            await conn.execute("update public.story_scenes set effect = $2 where id = $1", c.scene_id, c.effect)
        elif c.op == "interaction":
            await conn.execute(
                "update public.story_scenes set interaction = $2 where id = $1",
                c.scene_id, c.interaction.model_dump(mode="json", exclude_none=True) if c.interaction else None,
            )
        elif c.op == "remove_scene":
            await conn.execute("delete from public.story_scenes where id = $1", c.scene_id)
        elif c.op == "add_scene":
            prev = None
            if c.scene_id is not None:
                prev = await conn.fetchrow("select order_index, layout from public.story_scenes where id = $1", c.scene_id)
            pos = prev["order_index"] + 1 if prev else 0
            layout = {"background": (prev["layout"] or {}).get("background", DEFAULT_LAYOUT["background"]), "elements": []} if prev else DEFAULT_LAYOUT
            await conn.execute("update public.story_scenes set order_index = order_index + 1 where story_id = $1 and order_index >= $2", story_id, pos)
            await conn.execute(
                "insert into public.story_scenes (story_id, teacher_id, order_index, layout, narration, effect) values ($1, $2, $3, $4, $5, $6)",
                story_id, teacher_id, pos, layout, clamp_narration(c.text, age_group), c.effect or "none",
            )
    await conn.execute(
        """update public.story_scenes s set order_index = r.pos
           from (select id, row_number() over (order by order_index) - 1 as pos from public.story_scenes where story_id = $1) r
           where s.id = r.id and s.order_index <> r.pos""",
        story_id,
    )
    await conn.execute("update public.stories set updated_at = now() where id = $1", story_id)


async def _restore(conn: Any, teacher_id: UUID, story_id: UUID, snap: dict[str, Any]) -> None:
    await conn.execute(
        """update public.stories set title = $2, moral = $3, age_group = $4::public.age_group, closing_questions = $5,
               bible = $6, updated_at = now() where id = $1""",
        story_id, snap["title"], snap.get("moral"), snap["age_group"], snap.get("closing_questions") or [], snap.get("bible"),
    )
    await conn.execute("delete from public.story_scenes where story_id = $1", story_id)
    new_ids: dict[str, str] = {}
    scenes = snap.get("scenes") or []
    for i, s in enumerate(scenes):
        new_id = await conn.fetchval(
            """insert into public.story_scenes (story_id, teacher_id, order_index, layout, narration, effect, interaction, camera, transition, beats, ends_story)
               values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) returning id""",
            story_id, teacher_id, i, s.get("layout") or DEFAULT_LAYOUT, s.get("narration"), s.get("effect") or "none", s.get("interaction"),
            s.get("camera") or "none", s.get("transition") or "fade", s.get("beats") or [], bool(s.get("ends_story")),
        )
        if s.get("id"):
            new_ids[str(s["id"])] = str(new_id)
    # J-11: paths point at the restored scenes (ids change on restore)
    for i, s in enumerate(scenes):
        nxt = new_ids.get(str(s.get("next_scene_id")))
        inter = s.get("interaction")
        if isinstance(inter, dict) and inter.get("choices"):
            inter = {**inter, "choices": [
                {**c, "goto": new_ids.get(str(c.get("goto")))} if isinstance(c, dict) and c.get("goto") else c for c in inter["choices"]
            ]}
        if nxt or inter is not s.get("interaction"):
            await conn.execute(
                "update public.story_scenes set next_scene_id = $3, interaction = $4 where story_id = $1 and order_index = $2",
                story_id, i, nxt, inter,
            )
    await conn.execute("delete from public.story_cues where story_id = $1", story_id)
    for c in snap.get("cues") or []:
        await conn.execute(
            "insert into public.story_cues (story_id, teacher_id, at_seconds, kind, prompt, expected_answers, hint) values ($1, $2, $3::float8, $4, $5, $6, $7)",
            story_id, teacher_id, c["at_seconds"], c["kind"], c["prompt"], c.get("expected_answers") or [], c.get("hint"),
        )


async def _load(repo: StoryRepository, story_id: UUID) -> dict[str, Any]:
    story = await repo.get(story_id)
    if story is None:
        raise NotFoundError(STORY_NOT_FOUND)
    return story


# ---------------------------------------------------------------- routes
@router.post("/{story_id}/assistant", response_model=AssistantReply, summary="AI proposes edits from the teacher's request (not saved)")
async def propose(
    story_id: UUID,
    data: AssistantRequest,
    db: TeacherDatabase = Depends(get_teacher_database),
    writer: StoryWriter = Depends(get_story_writer),
    limiter: AiRateLimiter = Depends(get_ai_limiter),
) -> AssistantReply:
    story = await _load(StoryRepository(db), story_id)
    focus = None
    if data.scene_id is not None:
        ids = [s["id"] for s in story["scenes"]]
        if data.scene_id not in ids:
            raise NotFoundError("المشهد غير موجود")
        focus = ids.index(data.scene_id)
    limiter.check(db.teacher.id)
    prompt = assistant_prompt(story, data.message, focus)
    for _ in range(2):
        try:
            raw = await writer.json(prompts.system_prompt(story["age_group"]), prompt, task="assistant", schema=CHANGES_SCHEMA, name="story_edit")
        except AiReplyFormatError:
            continue
        if not isinstance(raw, dict):
            continue
        reply = str(raw.get("reply") or "").strip()[:600]
        changes = clean_changes(raw.get("changes"), story, focus)
        if changes or reply:
            return AssistantReply(
                reply=reply or "جهزت التعديل، راجعيه قبل الحفظ.",
                summary=(str(raw.get("summary") or "").strip() or data.message)[:300],
                changes=changes,
            )
    raise AiFailedError()


@router.post("/{story_id}/assistant/apply", response_model=StoryDetail, summary="Save the accepted edits (a revision is kept first)")
async def apply_changes(story_id: UUID, data: ApplyRequest, db: TeacherDatabase = Depends(get_teacher_database)) -> StoryDetail:
    repo = StoryRepository(db)
    for c in data.changes:
        try:
            _check_payload(c)
        except ValueError as exc:
            raise ValidationFailedError("تعديل غير صالح", details=[{"field": "changes", "type": str(exc)}]) from exc
    async with db.transaction() as conn:
        kind = await conn.fetchval(
            "select kind::text from public.stories where id = $1 and teacher_id = $2 for update", story_id, db.teacher.id
        )
        if kind is None:
            raise NotFoundError(STORY_NOT_FOUND)
        story = await _current(conn, story_id)
        ids = {s["id"] for s in story["scenes"]}
        for c in data.changes:
            if (c.op in SCENE_OPS or (c.op == "add_scene" and c.scene_id is not None)) and c.scene_id not in ids:
                raise ValidationFailedError("تغيّر المشهد أو حُذف، اطلبي التعديل من جديد", details=[{"field": "changes", "type": "stale_scene"}])
        if len(story["scenes"]) - sum(c.op == "remove_scene" for c in data.changes) < 1 and kind == "animated":
            raise ValidationFailedError("يجب أن يبقى مشهد واحد على الأقل", details=[{"field": "changes", "type": "empty"}])
        await _save_revision(conn, db.teacher.id, story_id, "assistant", data.summary, _snapshot(story))
        await _apply(conn, db.teacher.id, story_id, data.changes, story["age_group"])
    return StoryDetail(**await _load(repo, story_id))


@router.get("/{story_id}/revisions", response_model=list[RevisionOut], summary="Saved versions (newest first)")
async def list_revisions(story_id: UUID, db: TeacherDatabase = Depends(get_teacher_database)) -> list[RevisionOut]:
    async with db.transaction() as conn:
        if await conn.fetchval("select 1 from public.stories where id = $1 and teacher_id = $2", story_id, db.teacher.id) is None:
            raise NotFoundError(STORY_NOT_FOUND)
        rows = await conn.fetch(
            "select id, source, summary, created_at from public.story_revisions where story_id = $1 order by created_at desc, id",
            story_id,
        )
    return [RevisionOut(**dict(r)) for r in rows]


@router.post(
    "/{story_id}/revisions/{revision_id}/restore",
    response_model=StoryDetail,
    status_code=status.HTTP_200_OK,
    summary="Go back to a saved version (the current one is saved first)",
)
async def restore_revision(story_id: UUID, revision_id: UUID, db: TeacherDatabase = Depends(get_teacher_database)) -> StoryDetail:
    async with db.transaction() as conn:
        if await conn.fetchval(
            "select 1 from public.stories where id = $1 and teacher_id = $2 for update", story_id, db.teacher.id
        ) is None:
            raise NotFoundError(STORY_NOT_FOUND)
        rev = await conn.fetchrow(
            "select summary, snapshot from public.story_revisions where id = $1 and story_id = $2", revision_id, story_id
        )
        if rev is None:
            raise NotFoundError("النسخة غير موجودة")
        current = await _current(conn, story_id)
        await _save_revision(conn, db.teacher.id, story_id, "restore", f"قبل الرجوع إلى: {rev['summary']}", _snapshot(current))
        await conn.execute("set constraints public.story_scenes_order_key deferred")
        await _restore(conn, db.teacher.id, story_id, rev["snapshot"])
    return StoryDetail(**await _load(StoryRepository(db), story_id))


async def _current(conn: Any, story_id: UUID) -> dict[str, Any]:
    row = await conn.fetchrow(
        "select title, moral, age_group::text as age_group, closing_questions, bible from public.stories where id = $1", story_id
    )
    story = dict(row)
    story["scenes"] = [dict(r) for r in await conn.fetch(f"select {SCENE_COLUMNS} from public.story_scenes sc where sc.story_id = $1 order by sc.order_index", story_id)]
    story["cues"] = [dict(r) for r in await conn.fetch(f"select {CUE_COLUMNS} from public.story_cues c where c.story_id = $1 order by c.at_seconds", story_id)]
    return story
