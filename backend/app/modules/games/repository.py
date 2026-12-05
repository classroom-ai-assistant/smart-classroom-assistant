"""SQL for the shared games library (RLS: active games only)."""

from typing import Any
from uuid import UUID

from app.database.rls_session import TeacherDatabase

COLUMNS = "g.id, g.title, g.category, g.provider, g.embed_key, g.template_id, g.theme_id, g.thumb_suffix"


class GameRepository:
    def __init__(self, db: TeacherDatabase) -> None:
        self._db = db

    async def list_active(self) -> list[dict[str, Any]]:
        async with self._db.transaction() as conn:
            rows = await conn.fetch(
                f"""select {COLUMNS} from public.games g
                    where g.is_active order by g.sort_order, g.id"""
            )
        return [dict(r) for r in rows]

    async def get(self, game_id: UUID) -> dict[str, Any] | None:
        async with self._db.transaction() as conn:
            row = await conn.fetchrow(
                f"select {COLUMNS} from public.games g where g.id = $1 and g.is_active", game_id
            )
        return dict(row) if row else None
