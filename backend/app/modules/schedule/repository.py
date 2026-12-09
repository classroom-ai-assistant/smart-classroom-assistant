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
  s.alert_lead_minutes, s.kids_alert, s.kids_phrase, s.icon, s.character, s.color, s.series_id, s.created_at, s.updated_at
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

    async def range(self, start: date, end: date) -> list[dict[str, Any]]:
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                f"select {COLUMNS} {FROM} where s.teacher_id = $1 and s.date between $2 and $3 "
                "order by s.date, s.start_time, s.end_time, s.created_at",
                self._teacher_id, start, end,
            )
        return [dict(r) for r in rows]

    async def series_from(self, series_id: UUID, day: date) -> list[dict[str, Any]]:
        """This day and the following ones of a repeating activity."""
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                "select id, date, start_time, end_time from public.schedule_items "
                "where teacher_id = $1 and series_id = $2 and date >= $3 order by date",
                self._teacher_id, series_id, day,
            )
        return [dict(r) for r in rows]

    async def overlaps_many(self, slots: list[tuple[date, time, time]], exclude: list[UUID]) -> list[dict[str, Any]]:
        """FR-059 for several days at once (a repeating activity)."""
        if not slots:
            return []
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                """select s.id, s.title, s.date, s.start_time, s.end_time
                   from public.schedule_items s
                   join unnest($2::date[], $3::time[], $4::time[]) as w(d, st, en)
                     on s.date = w.d and s.start_time < w.en and s.end_time > w.st
                   where s.teacher_id = $1 and not (s.id = any($5::uuid[]))
                   order by s.date, s.start_time limit 20""",
                self._teacher_id, [d for d, _, _ in slots], [a for _, a, _ in slots], [b for _, _, b in slots], exclude,
            )
        return [dict(r) for r in rows]

    async def create_many(self, rows: list[dict[str, Any]]) -> list[UUID]:
        cols = [c for c in (*WRITABLE, "series_id") if c in rows[0]]
        async with self._db.transaction() as conn:
            return [
                await conn.fetchval(
                    f"insert into public.schedule_items (teacher_id, {', '.join(cols)}) "
                    f"values ($1, {', '.join(f'${i}' for i in range(2, len(cols) + 2))}) returning id",
                    self._teacher_id, *(r[c] for c in cols),
                )
                for r in rows
            ]

    async def update_many(self, ids: list[UUID], values: dict[str, Any]) -> None:
        cols = [c for c in WRITABLE if c in values and c != "date"]
        if not cols or not ids:
            return
        sets = ", ".join(f"{c} = ${i}" for i, c in enumerate(cols, start=3))
        async with self._db.transaction() as conn:
            await conn.execute(
                f"update public.schedule_items set {sets} where teacher_id = $1 and id = any($2::uuid[])",
                self._teacher_id, ids, *(values[c] for c in cols),
            )

    async def delete_many(self, ids: list[UUID]) -> int:
        async with self._db.transaction() as conn:
            result = await conn.execute(
                "delete from public.schedule_items where teacher_id = $1 and id = any($2::uuid[])", self._teacher_id, ids
            )
        return int(result.split()[-1])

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
