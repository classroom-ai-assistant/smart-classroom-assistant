"""Live voice call during a story (interruptions, FR-026/FR-027).

POST /api/v1/stories/{story_id}/live-session?scene_id=...
Same short-lived OpenAI Realtime secret as the lesson call; the robot gets
the story (title, value, the scenes heard so far or video pause points)
and the scene on screen, answers briefly and goes back to the story.
"""

from typing import Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.ai.deps import AiRateLimiter
from app.modules.ai.prompts import AGE_LABELS
from app.modules.listening.live import (
    SAFETY_RULES,
    LiveConfig,
    LiveSession,
    get_live_config,
    get_live_http,
    get_live_limiter,
    logger,
    mint_live_session,
    with_limits,
)
from app.modules.slides.narration import PAUSE, STYLES
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.shared.errors.exceptions import NotFoundError

router = APIRouter(prefix="/api/v1/stories/{story_id}", tags=["stories"])

MAX_SCENES_IN_CONTEXT = 30


class LiveContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seen: list[UUID] = Field(default_factory=list, max_length=60)


def heard_so_far(scenes: list[dict[str, Any]], current: int | None, seen: list[UUID]) -> list[dict[str, Any]]:
    """The scenes the children have heard, in the order they heard them (no future scenes)."""
    by_id = {s["id"]: s for s in scenes}
    if seen:
        path = [by_id[i] for i in dict.fromkeys(seen) if i in by_id]
        if current is not None and scenes[current] not in path:
            path.append(scenes[current])
        return path[-MAX_SCENES_IN_CONTEXT:]
    return scenes[: (current + 1) if current is not None else 0][-MAX_SCENES_IN_CONTEXT:]


def cast_text(bible: Any) -> str:
    """Who is in the story (from the plan), never what happens next."""
    if not isinstance(bible, dict):
        return ""
    lines = [
        f"- {c.get('name')}: {c.get('traits') or ''}، وطريقة كلامه: {c.get('speech_style') or ''}"
        for c in (bible.get("characters") or [])[:4] if isinstance(c, dict) and c.get("name")
    ]
    where = f"المكان: {bible.get('setting')}\n" if bible.get("setting") else ""
    return where + ("شخصيات الحكاية:\n" + "\n".join(lines) + "\n" if lines else "")


def story_instructions(
    story: dict[str, Any], robot: dict[str, Any], heard: list[dict[str, Any]], cues: list[dict[str, Any]], current_id: Any = None
) -> str:
    age = AGE_LABELS.get(story["age_group"], AGE_LABELS["mixed_3_6"])
    if story["kind"] == "video":
        body = "الحكاية فيديو، وهذه نقاط التوقف فيه:\n" + "\n".join(
            f"- عند الثانية {int(c['at_seconds'])}: {c['prompt']}" for c in cues
        )
    elif heard:
        body = "اللي سمعه الأطفال من الحكاية لين الحين، بالترتيب:\n" + "\n".join(
            f"{'▶ ' if s['id'] == current_id else ''}{i + 1}. {(s.get('narration') or '').replace(PAUSE, ' ')}"
            for i, s in enumerate(heard)
        ) + ("\nالمشهد المعروض الآن عليه العلامة ▶." if current_id is not None else "")
    else:
        body = "الحكاية لسا ما بدأت.\n"
    body = cast_text(story.get("bible")) + body
    return (
        f"أنت روبوت حكواتي لطيف اسمك «{robot['robot_name']}»، تحكي حكاية لأطفال روضة أعمارهم {age} "
        "مع معلمتهم في فصل بالمملكة العربية السعودية، وتتكلم معهم مباشرة بالصوت.\n"
        f"شخصيتك: {STYLES.get(robot['robot_style'], STYLES['storyteller'])}\n"
        f"الحكاية: {story['title']}" + (f" — قيمتها: {story['moral']}" if story.get("moral") else "") + "\n"
        f"{body}\n"
        + "طريقة الكلام:\n"
        "- الحكاية متوقفة الآن لأن أحد الأطفال يريد أن يسأل أو يتكلم. اسمعه وأجب بجملة إلى ثلاث جمل قصيرة دافئة.\n"
        "- إذا كان السؤال عن الحكاية فأجب مما سمعه الأطفال فقط. أنت ما تعرف وش بيصير بعدين: "
        "لو سألوا وش بيصير، قل «وش تتوقعون أنتم؟ خلونا نكمل ونشوف!» ولا تخترع أحداثاً. وإذا كان السؤال بريئاً خارج الحكاية فأجب باختصار ومرح.\n"
        "- بعد الإجابة قل بلطف: «يلا نكمل حكايتنا!» واسكت.\n"
        "- اسمع الكلام للآخر ولا تقاطع، وافهم المقصود من سياق الحكاية حتى لو الجملة قصيرة أو ناقصة، "
        "ولا تطلب الإعادة إلا إذا ما سمعت شيئاً أبداً.\n"
        + SAFETY_RULES
        + "ابدأ بجملة قصيرة: «نعم يا صديقي، أنا أسمعك!»"
    )


@router.post("/live-session", response_model=LiveSession, summary="Live voice call during a story (interruptions)")
async def start_story_live_session(
    story_id: UUID,
    request: Request,
    scene_id: UUID | None = None,
    context: LiveContext | None = Body(default=None),
    db: TeacherDatabase = Depends(get_teacher_database),
    config: LiveConfig = Depends(get_live_config),
    http: httpx.AsyncClient = Depends(get_live_http),
    limiter: AiRateLimiter = Depends(get_live_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> LiveSession:
    async with db.transaction() as conn:
        story = await conn.fetchrow(
            "select title, moral, age_group::text as age_group, kind::text as kind, bible "
            "from public.stories where id = $1 and teacher_id = $2",
            story_id,
            db.teacher.id,
        )
        if story is None:
            raise NotFoundError("الحكاية غير موجودة")
        robot = await conn.fetchrow(
            "select robot_name, robot_style from public.teacher_settings where teacher_id = $1", db.teacher.id
        )
        scenes = await conn.fetch(
            "select id, narration from public.story_scenes where story_id = $1 order by order_index", story_id
        )
        cues = await conn.fetch(
            "select at_seconds::float8 as at_seconds, prompt from public.story_cues where story_id = $1 order by at_seconds",
            story_id,
        )
    current = None
    if scene_id is not None:
        current = next((i for i, s in enumerate(scenes) if s["id"] == scene_id), None)
        if current is None:
            raise NotFoundError("المشهد غير موجود")
    limiter.check(db.teacher.id)
    await ledger.check()
    robot_d = dict(robot) if robot else {"robot_name": "روبو", "robot_style": "storyteller"}
    all_scenes = [dict(s) for s in scenes]
    heard = heard_so_far(all_scenes, current, context.seen if context else [])
    session = with_limits(await mint_live_session(
        config, http, story_instructions(dict(story), robot_d, heard, [dict(c) for c in cues], scene_id)
    ), request)
    logger.info("openai realtime secret ok model=%s story_scenes_heard=%s", config.model, len(heard))
    return session
