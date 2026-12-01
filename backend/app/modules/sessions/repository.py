"""SQL for sessions (RLS applies; teacher_id filters are a second guard)."""

from typing import Any
from uuid import UUID

from app.database.rls_session import TeacherDatabase

COLUMNS = """s.id, s.lesson_id, l.title as lesson_title, s.run_mode::text as run_mode, s.state::text as state,
s.ai_enabled, s.current_slide_id, s.started_at, s.ended_at, s.updated_at"""
FROM = "from public.sessions s left join public.lessons l on l.id = s.lesson_id"


class SessionRepository:
    def __init__(self, db: TeacherDatabase) -> None:
        self._db = db
        self._teacher_id = db.teacher.id

    async def active(self) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.teacher_id = $1 and s.state <> 'ended'", self._teacher_id)
        return dict(row) if row else None

    async def get(self, session_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.id = $1 and s.teacher_id = $2", session_id, self._teacher_id)
        return dict(row) if row else None

    async def lesson_start_info(self, lesson_id: UUID) -> dict[str, Any] | None:
        """Lesson exists?, its first slide, and whether the teacher has a PIN."""
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                """
                select l.id,
                       (select s.id from public.slides s where s.lesson_id = l.id order by s.order_index limit 1) as first_slide,
                       public.lesson_is_ready(l.id) as ready,
                       (select ts.kids_mode_pin_hash is not null from public.teacher_settings ts where ts.teacher_id = $2) as has_pin
                from public.lessons l where l.id = $1 and l.teacher_id = $2
                """,
                lesson_id,
                self._teacher_id,
            )
        return dict(row) if row else None

    async def start(self, lesson_id: UUID, run_mode: str, first_slide: UUID | None) -> dict[str, Any] | None:
        """None if another session is still open (one per teacher, A-04)."""
        async with self._db.transaction() as conn:
            # DR-13: keep events 90 days; RLS only lets the teacher delete her own old ones.
            await conn.execute(
                "delete from public.session_events where teacher_id = $1 and occurred_at < now() - interval '90 days'",
                self._teacher_id,
            )
            session_id = await conn.fetchval(
                """
                insert into public.sessions (teacher_id, lesson_id, run_mode, current_slide_id)
                values ($1, $2, $3::public.run_mode, $4)
                on conflict (teacher_id) where state <> 'ended' do nothing
                returning id
                """,
                self._teacher_id,
                lesson_id,
                run_mode,
                first_slide,
            )
            if session_id is None:
                return None
            await self._event(conn, session_id, "started")
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.id = $1", session_id)
        return dict(row)

    async def slide_in_lesson(self, slide_id: UUID, lesson_id: UUID | None) -> bool:
        async with self._db.transaction() as conn:
            found = await conn.fetchval(
                "select 1 from public.slides where id = $1 and lesson_id = $2 and teacher_id = $3",
                slide_id,
                lesson_id,
                self._teacher_id,
            )
        return found is not None

    async def update(self, session_id: UUID, values: dict[str, Any], events: list[str]) -> dict[str, Any] | None:
        """Change an open session and log its events in one transaction."""
        async with self._db.transaction() as conn:
            sets = ", ".join(
                f"{col} = ${i}::public.session_state" if col == "state" else f"{col} = ${i}"
                for i, col in enumerate(values, start=3)
            )
            found = await conn.fetchval(
                f"update public.sessions set {sets or 'updated_at = updated_at'} "
                "where id = $1 and teacher_id = $2 and state <> 'ended' returning id",
                session_id,
                self._teacher_id,
                *values.values(),
            )
            if found is None:
                return None
            for event in events:
                await self._event(conn, session_id, event)
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.id = $1", session_id)
        return dict(row)

    async def end(self, session_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            ended = await conn.fetchval(
                "update public.sessions set state = 'ended', ended_at = now() "
                "where id = $1 and teacher_id = $2 and state <> 'ended' returning id",
                session_id,
                self._teacher_id,
            )
            if ended is not None:
                await self._event(conn, session_id, "ended")
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.id = $1 and s.teacher_id = $2", session_id, self._teacher_id)
        return dict(row) if row else None

    async def log_error(self, session_id: UUID, code: str) -> bool:
        async with self._db.transaction() as conn:
            exists = await conn.fetchval(
                "select 1 from public.sessions where id = $1 and teacher_id = $2", session_id, self._teacher_id
            )
            if exists is None:
                return False
            await self._event(conn, session_id, "error", code)
        return True

    async def pin_hash(self) -> str | None:
        async with self._db.transaction() as conn:
            return await conn.fetchval(
                "select kids_mode_pin_hash from public.teacher_settings where teacher_id = $1", self._teacher_id
            )

    async def _event(self, conn: Any, session_id: UUID, event_type: str, code: str | None = None) -> None:
        await conn.execute(
            "insert into public.session_events (session_id, teacher_id, event_type, code) "
            "values ($1, $2, $3::public.session_event_type, $4)",
            session_id,
            self._teacher_id,
            event_type,
            code,
        )
