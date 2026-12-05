"""Live voice call during a story (interruptions, FR-026/FR-027).

POST /api/v1/stories/{story_id}/live-session?scene_id=...
Same short-lived OpenAI Realtime secret as the lesson call; the robot gets
the story (title, value, scenes or video pause points, closing questions)
and the scene on screen, answers briefly and goes back to the story.
"""

from typing import Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Request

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


def story_instructions(
    story: dict[str, Any], robot: dict[str, Any], scenes: list[dict[str, Any]], cues: list[dict[str, Any]], current: int | None
) -> str:
    age = AGE_LABELS.get(story["age_group"], AGE_LABELS["mixed_3_6"])
    if story["kind"] == "video":
        body = "الحكاية فيديو، وهذه نقاط التوقف فيه:\n" + "\n".join(
            f"- عند الثانية {int(c['at_seconds'])}: {c['prompt']}" for c in cues
        )
    else:
        body = "مشاهد الحكاية بالترتيب:\n" + "\n".join(
            f"{'▶ ' if i == current else ''}مشهد {i + 1}: {(s.get('narration') or '').replace(PAUSE, ' ')}"
            for i, s in enumerate(scenes[:MAX_SCENES_IN_CONTEXT])
        )
        if current is not None:
            body += f"\nالمشهد المعروض الآن رقم {current + 1} (عليه العلامة ▶)."
    closing = "\n".join(f"- {q.get('question')}" for q in story.get("closing_questions") or [])
    return (
        f"أنت روبوت حكواتي لطيف اسمك «{robot['robot_name']}»، تحكي حكاية لأطفال روضة أعمارهم {age} "
        "مع معلمتهم في فصل بالمملكة العربية السعودية، وتتكلم معهم مباشرة بالصوت.\n"
        f"شخصيتك: {STYLES.get(robot['robot_style'], STYLES['storyteller'])}\n"
        f"الحكاية: {story['title']}" + (f" — قيمتها: {story['moral']}" if story.get("moral") else "") + "\n"
        f"{body}\n"
        + (f"أسئلة الختام التي ستسألها المعلمة لاحقاً:\n{closing}\n" if closing else "")
        + "طريقة الكلام:\n"
        "- الحكاية متوقفة الآن لأن أحد الأطفال يريد أن يسأل أو يتكلم. اسمعه وأجب بجملة إلى ثلاث جمل قصيرة دافئة.\n"
        "- إذا كان السؤال عن الحكاية فأجب من أحداثها فقط ولا تحرق نهايتها؛ وإذا كان بريئاً خارجها فأجب باختصار ومرح.\n"
        "- بعد الإجابة قل بلطف: «يلا نكمل حكايتنا!» واسكت.\n"
        "- إذا لم تفهم ما قيل فقل: «ما سمعتك زين، تعيدها؟».\n"
        + SAFETY_RULES
        + "ابدأ بجملة قصيرة: «نعم يا صديقي، أنا أسمعك!»"
    )


@router.post("/live-session", response_model=LiveSession, summary="Live voice call during a story (interruptions)")
async def start_story_live_session(
    story_id: UUID,
    request: Request,
    scene_id: UUID | None = None,
    db: TeacherDatabase = Depends(get_teacher_database),
    config: LiveConfig = Depends(get_live_config),
    http: httpx.AsyncClient = Depends(get_live_http),
    limiter: AiRateLimiter = Depends(get_live_limiter),
    ledger: UsageLedger = Depends(get_usage_ledger),
) -> LiveSession:
    async with db.transaction() as conn:
        story = await conn.fetchrow(
            "select title, moral, age_group::text as age_group, kind::text as kind, closing_questions "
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
    session = with_limits(await mint_live_session(
        config, http, story_instructions(dict(story), robot_d, [dict(s) for s in scenes], [dict(c) for c in cues], current)
    ), request)
    logger.info("openai realtime secret ok model=%s story_scenes=%s", config.model, len(scenes))
    return session
