"""Usage log and monthly budget guard for paid AI calls (J-3).

Every paid OpenAI call checks the guard first and adds one row afterwards.
Rows are written with the teacher's own session (RLS); the guard reads the
all-teachers total through ai_spend_this_month(), which returns one number.

Logging never breaks the call it describes: a failed insert is only warned
about. Without a database (unit tests) a no-op ledger is used.
"""

import logging
from typing import Any, Protocol

from fastapi import Depends, Request

from app.core.security import CurrentTeacher, get_current_teacher
from app.database.rls_session import TeacherDatabase
from app.modules.usage.prices import Prices
from app.shared.errors.exceptions import AiBudgetExceededError

logger = logging.getLogger("app.usage")


class UsageLedger(Protocol):
    prices: Prices

    async def within_budget(self) -> bool: ...

    async def check(self) -> None: ...

    async def record(self, feature: str, provider: str, model: str, units: dict[str, Any], cost_usd: float) -> None: ...


class DbLedger:
    def __init__(self, db: TeacherDatabase, budget_usd: float, prices: Prices) -> None:
        self._db = db
        self._budget = budget_usd
        self.prices = prices

    async def spent(self) -> float:
        async with self._db.transaction() as conn:
            return float(await conn.fetchval("select public.ai_spend_this_month('openai')") or 0)

    async def within_budget(self) -> bool:
        return await self.spent() < self._budget

    async def check(self) -> None:
        if not await self.within_budget():
            raise AiBudgetExceededError()

    async def record(self, feature: str, provider: str, model: str, units: dict[str, Any], cost_usd: float) -> None:
        try:
            async with self._db.transaction() as conn:
                await conn.execute(
                    "insert into public.ai_usage (teacher_id, feature, provider, model, units, cost_usd) "
                    "values ($1, $2, $3, $4, $5::jsonb, $6)",
                    self._db.teacher.id, feature, provider, model[:80], units, round(max(0.0, cost_usd), 5),
                )
        except Exception as exc:  # noqa: BLE001 - the call already happened; never fail it because of the log
            logger.warning("usage record failed feature=%s: %s", feature, type(exc).__name__)
        else:
            logger.info("ai usage feature=%s provider=%s cost_usd=%.5f", feature, provider, cost_usd)


class NullLedger:
    """No database (unit tests): unlimited budget, nothing recorded."""

    def __init__(self, prices: Prices) -> None:
        self.prices = prices

    async def within_budget(self) -> bool:
        return True

    async def check(self) -> None:
        return None

    async def record(self, feature: str, provider: str, model: str, units: dict[str, Any], cost_usd: float) -> None:
        return None


def get_usage_ledger(request: Request, teacher: CurrentTeacher = Depends(get_current_teacher)) -> UsageLedger:
    settings = request.app.state.settings
    prices = Prices.from_settings(settings)
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return NullLedger(prices)
    return DbLedger(TeacherDatabase(pool, teacher), settings.ai_budget_usd, prices)
