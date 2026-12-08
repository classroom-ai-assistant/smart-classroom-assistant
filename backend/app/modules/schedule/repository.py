"""SQL for the daily schedule (RLS applies; teacher_id filters are a second guard)."""

from datetime import date, time
from typing import Any
from uuid import UUID

from app.database.rls_session import TeacherDatabase

COLUMNS = """
  s.id, s.title, s.date, s.start_time, s.end_time,
  (extract(epoch from (s.end_time - s.start_time)) / 60)::int as duration_minutes,
  s.lesson_id, l.title as lesson_title, case when l.id is null then null else public.lesson_is_ready(l.id) end as lesson_ready,
  s.story_id, st.title as story_title,
  case when st.id is null then null else (st.approval_status = 'approved' and st.archived_at is null) end as story_approved,
  s.alert_lead_minutes, s.kids_alert, s.kids_phrase, s.icon, s.character, s.color, s.created_at, s.updated_at
"""
FROM = """
  from public.schedule_items s
  left join public.lessons l on l.id = s.lesson_id
  left join public.stories st on st.id = s.story_id
"""
WRITABLE = (
    "title", "date", "start_time", "end_time", "lesson_id", "story_id", "alert_lead_minutes",
    "kids_alert", "kids_phrase", "icon", "character", "color",
)


class ScheduleRepository:
    def __init__(self, db: TeacherDatabase) -> None:
        self._db = db
        self._teacher_id = db.teacher.id

    async def day(self, day: date) -> list[dict[str, Any]]:
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                f"select {COLUMNS} {FROM} where s.teacher_id = $1 and s.date = $2 order by s.start_time, s.end_time, s.created_at",
                self._teacher_id, day,
            )
        return [dict(r) for r in rows]

    async def get(self, item_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(f"select {COLUMNS} {FROM} where s.id = $1 and s.teacher_id = $2", item_id, self._teacher_id)
        return dict(row) if row else None

    async def overlaps(self, day: date, start: time, end: time, exclude: UUID | None) -> list[dict[str, Any]]:
        """FR-059: items of that day whose time crosses [start, end)."""
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                """select id, title, start_time, end_time from public.schedule_items
                   where teacher_id = $1 and date = $2 and start_time < $4 and end_time > $3
                     and ($5::uuid is null or id <> $5) order by start_time""",
                self._teacher_id, day, start, end, exclude,
            )
        return [dict(r) for r in rows]

    async def create(self, values: dict[str, Any]) -> UUID:
        cols = [c for c in WRITABLE if c in values]
        async with self._db.transaction() as conn:
            return await conn.fetchval(
                f"insert into public.schedule_items (teacher_id, {', '.join(cols)}) "
                f"values ($1, {', '.join(f'${i}' for i in range(2, len(cols) + 2))}) returning id",
                self._teacher_id, *(values[c] for c in cols),
            )

    async def update(self, item_id: UUID, values: dict[str, Any]) -> bool:
        cols = [c for c in WRITABLE if c in values]
        sets = ", ".join(f"{c} = ${i}" for i, c in enumerate(cols, start=3))
        async with self._db.transaction() as conn:
            result = await conn.execute(
                f"update public.schedule_items set {sets} where id = $1 and teacher_id = $2",
                item_id, self._teacher_id, *(values[c] for c in cols),
            )
        return result == "UPDATE 1"

    async def delete(self, item_id: UUID) -> bool:
        async with self._db.transaction() as conn:
            result = await conn.execute("delete from public.schedule_items where id = $1 and teacher_id = $2", item_id, self._teacher_id)
        return result == "DELETE 1"
