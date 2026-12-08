"""SQL for stories, scenes and video cues (RLS applies; teacher_id filters
are a second guard). Scene positions stay contiguous 0..n-1."""

from typing import Any
from uuid import UUID

from app.database.rls_session import TeacherDatabase

SUMMARY = """
  s.id, s.title, s.moral, s.age_group::text as age_group, s.kind::text as kind,
  s.approval_status::text as approval_status, s.origin::text as origin, s.approved_at,
  s.cover_asset_id, (select a.storage_path from public.assets a where a.id = s.cover_asset_id) as cover_path,
  s.video_asset_id, (select a.storage_path from public.assets a where a.id = s.video_asset_id) as video_path,
  (select count(*) from public.story_scenes sc where sc.story_id = s.id)::int as scene_count,
  (select count(*) from public.story_cues c where c.story_id = s.id)::int as cue_count,
  s.archived_at, s.created_at, s.updated_at
"""
SCENE_COLUMNS = (
    "sc.id, sc.story_id, sc.order_index, sc.layout, sc.narration, sc.effect, sc.interaction, "
    "sc.camera, sc.transition, sc.beats, sc.next_scene_id, sc.ends_story, sc.created_at, sc.updated_at"
)
CUE_COLUMNS = "c.id, c.story_id, c.at_seconds::float8 as at_seconds, c.kind, c.prompt, c.expected_answers, c.hint"

_COMPACT = """
update public.story_scenes s set order_index = r.pos
from (select id, row_number() over (order by order_index) - 1 as pos
      from public.story_scenes where story_id = $1) r
where s.id = r.id and s.order_index <> r.pos
"""

STORY_COLUMNS = frozenset({"title", "moral", "age_group", "video_asset_id", "cover_asset_id", "closing_questions", "bible"})
SCENE_UPDATABLE = frozenset(
    {"layout", "narration", "effect", "interaction", "camera", "transition", "beats", "next_scene_id", "ends_story"}
)
CUE_UPDATABLE = frozenset({"at_seconds", "kind", "prompt", "expected_answers", "hint"})


class StoryRepository:
    def __init__(self, db: TeacherDatabase) -> None:
        self._db = db
        self._teacher_id = db.teacher.id

    @property
    def db(self) -> TeacherDatabase:
        return self._db

    # ------------------------------------------------------------- stories
    async def search(
        self, search: str | None, limit: int, offset: int, archived: bool = False
    ) -> tuple[list[dict[str, Any]], int]:
        pattern = f"%{search.replace(chr(92), chr(92) * 2).replace('%', chr(92) + '%').replace('_', chr(92) + '_')}%" if search else None
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                f"""select {SUMMARY} from public.stories s
                    where s.teacher_id = $1 and ($2::text is null or s.title ilike $2 escape '\\')
                      and (s.archived_at is not null) = $5
                    order by s.updated_at desc, s.id limit $3 offset $4""",
                self._teacher_id, pattern, limit, offset, archived,
            )
            total = await conn.fetchval(
                "select count(*) from public.stories s where s.teacher_id = $1 "
                "and ($2::text is null or s.title ilike $2 escape '\\') and (s.archived_at is not null) = $3",
                self._teacher_id, pattern, archived,
            )
        return [dict(r) for r in rows], int(total)

    async def get(self, story_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                f"select {SUMMARY}, s.closing_questions, s.bible from public.stories s where s.id = $1 and s.teacher_id = $2",
                story_id, self._teacher_id,
            )
            if row is None:
                return None
            story = dict(row)
            story["scenes"] = [
                dict(r) for r in await conn.fetch(
                    f"select {SCENE_COLUMNS} from public.story_scenes sc where sc.story_id = $1 order by sc.order_index",
                    story_id,
                )
            ]
            story["cues"] = [
                dict(r) for r in await conn.fetch(
                    f"select {CUE_COLUMNS} from public.story_cues c where c.story_id = $1 order by c.at_seconds", story_id
                )
            ]
        return story

    async def create(self, values: dict[str, Any]) -> UUID:
        async with self._db.transaction() as conn:
            return await conn.fetchval(
                """insert into public.stories (teacher_id, title, moral, age_group, kind, origin, closing_questions, bible)
                   values ($1, $2, $3, $4::public.age_group, $5::public.story_kind, $6::public.content_origin, $7, $8)
                   returning id""",
                self._teacher_id, values["title"], values.get("moral"), values["age_group"], values["kind"],
                values["origin"], values["closing_questions"], values.get("bible"),
            )

    async def update(self, story_id: UUID, values: dict[str, Any]) -> bool:
        unknown = set(values) - STORY_COLUMNS
        if unknown or not values:
            raise ValueError(f"invalid story columns: {sorted(unknown)}")
        cols = sorted(values)
        sets = ", ".join(f"{c} = ${i}" + ("::public.age_group" if c == "age_group" else "") for i, c in enumerate(cols, start=3))
        async with self._db.transaction() as conn:
            result = await conn.execute(
                f"update public.stories set {sets} where id = $1 and teacher_id = $2",
                story_id, self._teacher_id, *(values[c] for c in cols),
            )
        return result == "UPDATE 1"

    async def set_status(self, story_id: UUID, status: str) -> bool:
        async with self._db.transaction() as conn:
            result = await conn.execute(
                """update public.stories set approval_status = $3::public.approval_status,
                       approved_at = case when $3 = 'approved' then now() else null end
                   where id = $1 and teacher_id = $2""",
                story_id, self._teacher_id, status,
            )
        return result == "UPDATE 1"

    async def set_archived(self, story_id: UUID, archived: bool) -> bool:
        """Archive keeps the story and its status; it is hidden from the library and cannot be played."""
        async with self._db.transaction() as conn:
            result = await conn.execute(
                """update public.stories set archived_at = case when $3 then coalesce(archived_at, now()) else null end
                   where id = $1 and teacher_id = $2""",
                story_id, self._teacher_id, archived,
            )
        return result == "UPDATE 1"

    async def delete(self, story_id: UUID) -> bool:
        async with self._db.transaction() as conn:
            result = await conn.execute(
                "delete from public.stories where id = $1 and teacher_id = $2", story_id, self._teacher_id
            )
        return result == "DELETE 1"

    async def _lock(self, conn: Any, story_id: UUID) -> str | None:
        return await conn.fetchval(
            "select kind::text from public.stories where id = $1 and teacher_id = $2 for update", story_id, self._teacher_id
        )

    async def _touch(self, conn: Any, story_id: UUID) -> None:
        await conn.execute("update public.stories set updated_at = now() where id = $1", story_id)

    async def kind(self, story_id: UUID) -> str | None:
        async with self._db.transaction() as conn:
            return await conn.fetchval(
                "select kind::text from public.stories where id = $1 and teacher_id = $2", story_id, self._teacher_id
            )

    # ------------------------------------------------------------- scenes
    async def scene_count(self, story_id: UUID) -> int:
        async with self._db.transaction() as conn:
            return await conn.fetchval("select count(*) from public.story_scenes where story_id = $1", story_id)

    async def insert_scene(self, story_id: UUID, position: int | None, values: dict[str, Any]) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            if await self._lock(conn, story_id) is None:
                return None
            await conn.execute("set constraints public.story_scenes_order_key deferred")
            count = await conn.fetchval("select count(*) from public.story_scenes where story_id = $1", story_id)
            pos = count if position is None else min(position, count)
            await conn.execute(
                "update public.story_scenes set order_index = order_index + 1 where story_id = $1 and order_index >= $2",
                story_id, pos,
            )
            row = await conn.fetchrow(
                f"""insert into public.story_scenes as sc
                      (story_id, teacher_id, order_index, layout, narration, effect, interaction, camera, transition, beats,
                       next_scene_id, ends_story)
                    values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) returning {SCENE_COLUMNS}""",
                story_id, self._teacher_id, pos, values["layout"], values.get("narration"), values["effect"],
                values.get("interaction"), values.get("camera", "none"), values.get("transition", "fade"), values.get("beats") or [],
                values.get("next_scene_id"), values.get("ends_story", False),
            )
            await self._touch(conn, story_id)
        return dict(row)

    async def get_scene(self, story_id: UUID, scene_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                f"select {SCENE_COLUMNS} from public.story_scenes sc where sc.id = $1 and sc.story_id = $2 and sc.teacher_id = $3",
                scene_id, story_id, self._teacher_id,
            )
        return dict(row) if row else None

    async def update_scene(self, story_id: UUID, scene_id: UUID, values: dict[str, Any]) -> dict[str, Any] | None:
        unknown = set(values) - SCENE_UPDATABLE
        if unknown or not values:
            raise ValueError(f"invalid scene columns: {sorted(unknown)}")
        cols = sorted(values)
        sets = ", ".join(f"{c} = ${i}" for i, c in enumerate(cols, start=4))
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                f"update public.story_scenes sc set {sets} where sc.id = $1 and sc.story_id = $2 and sc.teacher_id = $3 "
                f"returning {SCENE_COLUMNS}",
                scene_id, story_id, self._teacher_id, *(values[c] for c in cols),
            )
            if row is not None:
                await self._touch(conn, story_id)
        return dict(row) if row else None

    async def delete_scene(self, story_id: UUID, scene_id: UUID) -> bool:
        async with self._db.transaction() as conn:
            if await self._lock(conn, story_id) is None:
                return False
            result = await conn.execute(
                "delete from public.story_scenes where id = $1 and story_id = $2 and teacher_id = $3",
                scene_id, story_id, self._teacher_id,
            )
            if result != "DELETE 1":
                return False
            await conn.execute("set constraints public.story_scenes_order_key deferred")
            await conn.execute(_COMPACT, story_id)
            await self._touch(conn, story_id)
        return True

    async def reorder(self, story_id: UUID, scene_ids: list[UUID]) -> list[dict[str, Any]] | None:
        """None: no such story. []: the ids are not exactly this story's scenes."""
        async with self._db.transaction() as conn:
            if await self._lock(conn, story_id) is None:
                return None
            current = {r["id"] for r in await conn.fetch("select id from public.story_scenes where story_id = $1", story_id)}
            if current != set(scene_ids) or len(scene_ids) != len(current):
                return []
            await conn.execute("set constraints public.story_scenes_order_key deferred")
            await conn.execute(
                "update public.story_scenes s set order_index = n.pos - 1 "
                "from unnest($2::uuid[]) with ordinality as n(id, pos) where s.id = n.id and s.story_id = $1",
                story_id, scene_ids,
            )
            await self._touch(conn, story_id)
            return [
                dict(r) for r in await conn.fetch(
                    f"select {SCENE_COLUMNS} from public.story_scenes sc where sc.story_id = $1 order by sc.order_index",
                    story_id,
                )
            ]

    async def foreign_scenes(self, story_id: UUID, ids: set[UUID]) -> set[UUID]:
        """J-11: which of these scene ids are not scenes of this story."""
        if not ids:
            return set()
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                "select id from public.story_scenes where story_id = $1 and id = any($2::uuid[])", story_id, list(ids)
            )
        return ids - {r["id"] for r in rows}

    # ------------------------------------------------------------- cues
    async def cue_count(self, story_id: UUID) -> int:
        async with self._db.transaction() as conn:
            return await conn.fetchval("select count(*) from public.story_cues where story_id = $1", story_id)

    async def insert_cue(self, story_id: UUID, values: dict[str, Any]) -> dict[str, Any] | None:
        """None: no such story. Raises asyncpg.UniqueViolationError on a taken second."""
        async with self._db.transaction() as conn:
            if await self._lock(conn, story_id) is None:
                return None
            row = await conn.fetchrow(
                f"""insert into public.story_cues as c (story_id, teacher_id, at_seconds, kind, prompt, expected_answers, hint)
                    values ($1, $2, $3::float8, $4, $5, $6, $7) returning {CUE_COLUMNS}""",
                story_id, self._teacher_id, values["at_seconds"], values["kind"], values["prompt"],
                values["expected_answers"], values.get("hint"),
            )
            await self._touch(conn, story_id)
        return dict(row)

    async def update_cue(self, story_id: UUID, cue_id: UUID, values: dict[str, Any]) -> dict[str, Any] | None:
        unknown = set(values) - CUE_UPDATABLE
        if unknown or not values:
            raise ValueError(f"invalid cue columns: {sorted(unknown)}")
        cols = sorted(values)
        sets = ", ".join(f"{c} = ${i}" + ("::float8" if c == "at_seconds" else "") for i, c in enumerate(cols, start=4))
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                f"update public.story_cues c set {sets} where c.id = $1 and c.story_id = $2 and c.teacher_id = $3 "
                f"returning {CUE_COLUMNS}",
                cue_id, story_id, self._teacher_id, *(values[c] for c in cols),
            )
            if row is not None:
                await self._touch(conn, story_id)
        return dict(row) if row else None

    async def delete_cue(self, story_id: UUID, cue_id: UUID) -> bool:
        async with self._db.transaction() as conn:
            result = await conn.execute(
                "delete from public.story_cues where id = $1 and story_id = $2 and teacher_id = $3",
                cue_id, story_id, self._teacher_id,
            )
            if result == "DELETE 1":
                await self._touch(conn, story_id)
        return result == "DELETE 1"




async def missing_stories(db: TeacherDatabase, ids: set[UUID]) -> set[UUID]:
    """J-13: stories a slide points at that are not this teacher's (RLS + teacher filter)."""
    if not ids:
        return set()
    async with db.transaction() as conn:
        rows = await conn.fetch(
            "select id from public.stories where id = any($1::uuid[]) and teacher_id = $2", list(ids), db.teacher.id
        )
    return ids - {r["id"] for r in rows}
