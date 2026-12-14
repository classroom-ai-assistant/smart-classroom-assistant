"""Stories API (الحكايات), approved 2026-12-02.

/api/v1/stories                      list (search) / create
/api/v1/stories/{id}                 detail (scenes + cues) / update / delete
/api/v1/stories/{id}/approve|reject  FR-021, FR-023: only approved stories are shown
/api/v1/stories/{id}/scenes[...]     animated stories: add / edit / delete / reorder
/api/v1/stories/{id}/cues[...]       video stories: pause points
"""

from typing import Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import ValidationError as PydanticValidationError

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.assets.repository import missing_assets
from app.modules.pages.layout import Layout, layout_assets, layout_stories
from app.modules.stories.repository import StoryRepository
from app.modules.stories.schemas import (
    MAX_CUES,
    MAX_SCENES,
    CueCreate,
    CueOut,
    CueUpdate,
    SceneCreate,
    SceneOrder,
    SceneOut,
    SceneUpdate,
    StoryCreate,
    StoryDetail,
    StoryList,
    StorySummary,
    StoryUpdate,
)
from app.modules.stories.story_prompts import StoryPlan
from app.shared.errors.exceptions import (
    ConflictError,
    NotFoundError,
    ValidationFailedError,
)

router = APIRouter(prefix="/api/v1/stories", tags=["stories"])

STORY_NOT_FOUND = "الحكاية غير موجودة"
STORY_NOT_APPROVED = "اعتمدي الحكاية أولاً قبل عرضها للأطفال"
STORY_ARCHIVED = "الحكاية في الأرشيف. رجّعيها للمكتبة أولاً"
SCENE_NOT_FOUND = "المشهد غير موجود"
CUE_NOT_FOUND = "نقطة التوقف غير موجودة"


def get_repo(db: TeacherDatabase = Depends(get_teacher_database)) -> StoryRepository:
    return StoryRepository(db)


async def _detail(repo: StoryRepository, story_id: UUID) -> StoryDetail:
    row = await repo.get(story_id)
    if row is None:
        raise NotFoundError(STORY_NOT_FOUND)
    return StoryDetail(**row)


def _no_story_in_story(layout: Layout | None) -> None:
    if layout_stories(layout):
        raise ValidationFailedError("لا يمكن وضع حكاية داخل حكاية", details=[{"field": "layout", "type": "story_in_story"}])


async def _check_assets(repo: StoryRepository, wanted: dict[UUID, str], field: str) -> None:
    if wanted and await missing_assets(repo.db, wanted):
        raise ValidationFailedError("الملف غير موجود في ملفاتك أو نوعه غير مناسب", details=[{"field": field, "type": "not_found"}])


def _dump_layout(layout: Layout) -> dict[str, Any]:
    return layout.model_dump(mode="json", exclude_none=True)


async def _check_paths(repo: StoryRepository, story_id: UUID, next_id: UUID | None, interaction: Any, scene_id: UUID | None) -> None:
    """J-11: a path may only lead to another scene of the same story."""
    targets = {c.goto for c in (getattr(interaction, "choices", None) or []) if c.goto}
    if next_id:
        targets.add(next_id)
    if scene_id is not None and scene_id in targets:
        raise ValidationFailedError("لا يمكن أن ينتقل المشهد إلى نفسه", details=[{"field": "next_scene_id", "type": "self"}])
    if await repo.foreign_scenes(story_id, targets):
        raise ValidationFailedError("المشهد المختار ليس من هذه الحكاية", details=[{"field": "next_scene_id", "type": "not_found"}])


def _bible(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """The story plan (J-8), checked against its shape; nothing else is stored there."""
    if raw is None:
        return None
    try:
        return StoryPlan.model_validate(raw).model_dump(mode="json")
    except PydanticValidationError as exc:
        raise ValidationFailedError("خطة الحكاية غير صالحة", details=[{"field": "bible", "type": "invalid"}]) from exc


def _dump(model: Any) -> Any:
    return None if model is None else model.model_dump(mode="json", exclude_none=True)


# ------------------------------------------------------------------ stories
@router.get("", response_model=StoryList, summary="My stories")
async def list_stories(
    q: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=12, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    archived: bool = Query(default=False, description="true: the archive instead of the library"),
    repo: StoryRepository = Depends(get_repo),
) -> StoryList:
    rows, total = await repo.search(q.strip() if q and q.strip() else None, limit, offset, archived)
    return StoryList(items=[StorySummary(**r) for r in rows], total=total)


@router.post("", response_model=StoryDetail, status_code=status.HTTP_201_CREATED, summary="New story (draft)")
async def create_story(data: StoryCreate, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    story_id = await repo.create(
        {
            **data.model_dump(exclude={"closing_questions", "bible"}),
            "closing_questions": [_dump(q) for q in data.closing_questions],
            "bible": _bible(data.bible),
        }
    )
    return await _detail(repo, story_id)


@router.get("/{story_id}", response_model=StoryDetail, summary="A story with its scenes and cues")
async def get_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    return await _detail(repo, story_id)


@router.patch("/{story_id}", response_model=StoryDetail, summary="Edit a story")
async def update_story(story_id: UUID, data: StoryUpdate, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    kind = await repo.kind(story_id)
    if kind is None:
        raise NotFoundError(STORY_NOT_FOUND)
    values = {name: getattr(data, name) for name in data.model_fields_set}
    if values.get("video_asset_id") is not None:
        if kind != "video":
            raise ValidationFailedError(
                "الفيديو للحكايات من نوع فيديو فقط", details=[{"field": "video_asset_id", "type": "wrong_kind"}]
            )
        await _check_assets(repo, {values["video_asset_id"]: "video"}, "video_asset_id")
    if values.get("cover_asset_id") is not None:
        await _check_assets(repo, {values["cover_asset_id"]: "image"}, "cover_asset_id")
    if "closing_questions" in values:
        values["closing_questions"] = [_dump(q) for q in data.closing_questions or []]
    if "bible" in values:
        values["bible"] = _bible(data.bible)
    await repo.update(story_id, values)
    return await _detail(repo, story_id)


@router.post("/{story_id}/approve", response_model=StoryDetail, summary="Approve: the story can be shown to children")
async def approve_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    story = await _detail(repo, story_id)
    if story.kind == "animated" and story.scene_count == 0:
        raise ValidationFailedError("أضيفي مشهداً واحداً على الأقل قبل الاعتماد", details=[{"field": "scenes", "type": "empty"}])
    if story.kind == "video" and story.video_asset_id is None:
        raise ValidationFailedError("ارفعي الفيديو قبل الاعتماد", details=[{"field": "video_asset_id", "type": "required"}])
    await repo.set_status(story_id, "approved")
    return await _detail(repo, story_id)


@router.post("/{story_id}/reject", response_model=StoryDetail, summary="Reject (not shown to children)")
async def reject_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    if not await repo.set_status(story_id, "rejected"):
        raise NotFoundError(STORY_NOT_FOUND)
    return await _detail(repo, story_id)


@router.get("/{story_id}/play", response_model=StoryDetail, summary="A story for the children (approved and not archived only, FR-025)")
async def play_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    story = await _detail(repo, story_id)
    if story.archived_at is not None:
        raise ConflictError(STORY_ARCHIVED, details=[{"field": "archived_at", "type": "archived"}])
    if story.approval_status != "approved":
        raise ConflictError(STORY_NOT_APPROVED, details=[{"field": "approval_status", "type": "not_approved"}])
    return story


@router.post("/{story_id}/archive", response_model=StoryDetail, summary="Archive: hidden from the library, kept as is")
async def archive_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    if not await repo.set_archived(story_id, True):
        raise NotFoundError(STORY_NOT_FOUND)
    return await _detail(repo, story_id)


@router.post("/{story_id}/unarchive", response_model=StoryDetail, summary="Back to the library")
async def unarchive_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> StoryDetail:
    if not await repo.set_archived(story_id, False):
        raise NotFoundError(STORY_NOT_FOUND)
    return await _detail(repo, story_id)


@router.delete("/{story_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a story")
async def delete_story(story_id: UUID, repo: StoryRepository = Depends(get_repo)) -> Response:
    if not await repo.delete(story_id):
        raise NotFoundError(STORY_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ scenes
async def _animated(repo: StoryRepository, story_id: UUID) -> None:
    kind = await repo.kind(story_id)
    if kind is None:
        raise NotFoundError(STORY_NOT_FOUND)
    if kind != "animated":
        raise ValidationFailedError("المشاهد للحكايات المتحركة فقط", details=[{"field": "kind", "type": "wrong_kind"}])


@router.post("/{story_id}/scenes", response_model=SceneOut, status_code=status.HTTP_201_CREATED, summary="Add a scene")
async def add_scene(story_id: UUID, data: SceneCreate, repo: StoryRepository = Depends(get_repo)) -> SceneOut:
    await _animated(repo, story_id)
    if await repo.scene_count(story_id) >= MAX_SCENES:
        raise ValidationFailedError(f"الحد {MAX_SCENES} مشهداً", details=[{"field": "scenes", "type": "too_many"}])
    _no_story_in_story(data.layout)
    await _check_assets(repo, layout_assets(data.layout), "layout")
    await _check_paths(repo, story_id, data.next_scene_id, data.interaction, None)
    row = await repo.insert_scene(
        story_id,
        data.position,
        {
            "layout": _dump_layout(data.layout),
            "narration": data.narration or None,
            "effect": data.effect,
            "interaction": _dump(data.interaction),
            "camera": data.camera,
            "transition": data.transition,
            "beats": [b.model_dump() for b in data.beats],
            "next_scene_id": data.next_scene_id,
            "ends_story": data.ends_story,
        },
    )
    if row is None:
        raise NotFoundError(STORY_NOT_FOUND)
    return SceneOut(**row)


@router.patch("/{story_id}/scenes/{scene_id}", response_model=SceneOut, summary="Edit a scene")
async def update_scene(
    story_id: UUID, scene_id: UUID, data: SceneUpdate, repo: StoryRepository = Depends(get_repo)
) -> SceneOut:
    values: dict[str, Any] = {}
    fields = data.model_fields_set
    if "layout" in fields and data.layout is not None:
        _no_story_in_story(data.layout)
        await _check_assets(repo, layout_assets(data.layout), "layout")
        values["layout"] = _dump_layout(data.layout)
    if "narration" in fields:
        values["narration"] = data.narration or None
    if "effect" in fields:
        values["effect"] = data.effect
    if "interaction" in fields:
        values["interaction"] = _dump(data.interaction)
    for name in ("camera", "transition"):
        if name in fields:
            values[name] = getattr(data, name)
    if "beats" in fields and data.beats is not None:
        values["beats"] = [b.model_dump() for b in data.beats]
    if "next_scene_id" in fields:
        values["next_scene_id"] = data.next_scene_id
    if "ends_story" in fields:
        values["ends_story"] = data.ends_story
    await _check_paths(repo, story_id, data.next_scene_id if "next_scene_id" in fields else None,
                       data.interaction if "interaction" in fields else None, scene_id)
    row = await repo.update_scene(story_id, scene_id, values)
    if row is None:
        raise NotFoundError(SCENE_NOT_FOUND)
    return SceneOut(**row)


@router.delete("/{story_id}/scenes/{scene_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a scene")
async def delete_scene(story_id: UUID, scene_id: UUID, repo: StoryRepository = Depends(get_repo)) -> Response:
    if not await repo.delete_scene(story_id, scene_id):
        raise NotFoundError(SCENE_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{story_id}/scenes/order", response_model=list[SceneOut], summary="Reorder scenes")
async def reorder_scenes(story_id: UUID, data: SceneOrder, repo: StoryRepository = Depends(get_repo)) -> list[SceneOut]:
    rows = await repo.reorder(story_id, data.scene_ids)
    if rows is None:
        raise NotFoundError(STORY_NOT_FOUND)
    if not rows:
        raise ValidationFailedError(
            "يجب أن تحتوي القائمة على كل مشاهد الحكاية مرة واحدة", details=[{"field": "scene_ids", "type": "mismatch"}]
        )
    return [SceneOut(**r) for r in rows]


# ------------------------------------------------------------------ cues
@router.post("/{story_id}/cues", response_model=CueOut, status_code=status.HTTP_201_CREATED, summary="Add a pause point")
async def add_cue(story_id: UUID, data: CueCreate, repo: StoryRepository = Depends(get_repo)) -> CueOut:
    kind = await repo.kind(story_id)
    if kind is None:
        raise NotFoundError(STORY_NOT_FOUND)
    if kind != "video":
        raise ValidationFailedError("نقاط التوقف لحكايات الفيديو فقط", details=[{"field": "kind", "type": "wrong_kind"}])
    if await repo.cue_count(story_id) >= MAX_CUES:
        raise ValidationFailedError(f"الحد {MAX_CUES} نقطة", details=[{"field": "cues", "type": "too_many"}])
    try:
        row = await repo.insert_cue(story_id, {**data.model_dump(), "at_seconds": round(data.at_seconds, 2)})
    except asyncpg.UniqueViolationError as exc:
        raise ConflictError("توجد نقطة في الثانية نفسها", details=[{"field": "at_seconds", "type": "taken"}]) from exc
    if row is None:
        raise NotFoundError(STORY_NOT_FOUND)
    return CueOut(**row)


@router.patch("/{story_id}/cues/{cue_id}", response_model=CueOut, summary="Edit a pause point")
async def update_cue(story_id: UUID, cue_id: UUID, data: CueUpdate, repo: StoryRepository = Depends(get_repo)) -> CueOut:
    values = {name: getattr(data, name) for name in data.model_fields_set}
    if "at_seconds" in values:
        values["at_seconds"] = round(values["at_seconds"], 2)
    try:
        row = await repo.update_cue(story_id, cue_id, values)
    except asyncpg.UniqueViolationError as exc:
        raise ConflictError("توجد نقطة في الثانية نفسها", details=[{"field": "at_seconds", "type": "taken"}]) from exc
    if row is None:
        raise NotFoundError(CUE_NOT_FOUND)
    return CueOut(**row)


@router.delete("/{story_id}/cues/{cue_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a pause point")
async def delete_cue(story_id: UUID, cue_id: UUID, repo: StoryRepository = Depends(get_repo)) -> Response:
    if not await repo.delete_cue(story_id, cue_id):
        raise NotFoundError(CUE_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
