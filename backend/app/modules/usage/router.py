"""Usage endpoints (J-3).

GET  /api/v1/usage            this month's estimated OpenAI spend (all teachers)
                              against the budget, and the teacher's own breakdown
POST /api/v1/usage/live-call  the browser reports how long a «كلّمي» call lasted
                              (the call runs browser↔OpenAI, so only it knows)
"""

from typing import Literal

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.database.rls_session import TeacherDatabase, get_teacher_database
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.modules.usage.prices import Prices, per_minute

router = APIRouter(prefix="/api/v1/usage", tags=["usage"])


class FeatureUsage(BaseModel):
    feature: str
    provider: str
    calls: int
    cost_usd: float


class UsageSummary(BaseModel):
    month_spent_usd: float  # OpenAI, all teachers, estimated
    budget_usd: float
    mine: list[FeatureUsage]
    estimated: bool = True


class LiveCallReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seconds: int = Field(ge=1, le=900)
    context: Literal["lesson", "story"] = "lesson"


@router.get("", response_model=UsageSummary, summary="This month's estimated AI spend and my breakdown")
async def usage_summary(request: Request, db: TeacherDatabase = Depends(get_teacher_database)) -> UsageSummary:
    budget = float(request.app.state.settings.ai_budget_usd)
    async with db.transaction() as conn:
        spent = float(await conn.fetchval("select public.ai_spend_this_month('openai')") or 0)
        rows = await conn.fetch(
            "select feature, provider, count(*)::int as calls, coalesce(sum(cost_usd), 0)::float8 as cost_usd "
            "from public.ai_usage where teacher_id = $1 "
            "and created_at >= (date_trunc('month', now() at time zone 'Asia/Riyadh') at time zone 'Asia/Riyadh') "
            "group by feature, provider order by cost_usd desc",
            db.teacher.id,
        )
    return UsageSummary(month_spent_usd=round(spent, 4), budget_usd=budget, mine=[FeatureUsage(**dict(r)) for r in rows])


@router.post("/live-call", status_code=status.HTTP_204_NO_CONTENT, summary="Report a finished live call's length")
async def report_live_call(data: LiveCallReport, request: Request, ledger: UsageLedger = Depends(get_usage_ledger)) -> None:
    prices: Prices = ledger.prices
    model = str(request.app.state.settings.openai_realtime_model)
    await ledger.record(
        "live_call", "openai", model, {"seconds": data.seconds, "context": data.context}, per_minute(data.seconds, prices.live_per_min)
    )

