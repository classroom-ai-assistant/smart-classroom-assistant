"""Who writes a story's text (J-8, decision Q-2).

OpenAI gpt-6-luna while the month's budget lasts (every call logged with its
token cost); Gemini as the fallback when OpenAI is not configured, busy, or
past the budget. No background calls: only when the teacher presses a button.
"""

from typing import Any

from fastapi import Depends, Request

from app.modules.ai.client import AiClient
from app.modules.ai.openai_text import OpenAiTextClient
from app.modules.usage.ledger import UsageLedger, get_usage_ledger
from app.shared.errors.exceptions import (
    AiBudgetExceededError,
    AiBusyError,
    AiUnavailableError,
)


class StoryWriter:
    def __init__(self, openai: OpenAiTextClient | None, gemini: AiClient | None, gemini_model: str, ledger: UsageLedger) -> None:
        self._openai = openai
        self._gemini = gemini
        self._gemini_model = gemini_model
        self._ledger = ledger

    async def json(self, system: str, prompt: str, *, task: str, schema: dict[str, Any] | None = None, name: str = "reply") -> Any:
        """One JSON reply. `schema` asks OpenAI for a strict shape; the prompt must still describe it for Gemini."""
        if self._openai is not None and await self._ledger.within_budget():
            try:
                data, usage = await self._openai.generate(system, prompt, schema, name)
            except AiBusyError:
                if self._gemini is None:
                    raise
            else:
                cost = self._ledger.prices.text(usage.input_tokens, usage.output_tokens)
                await self._ledger.record("story_ai", "openai", self._openai.model, {"task": task, **usage.model_dump()}, cost)
                return data
        if self._gemini is not None:
            data = await self._gemini.generate_json(system, prompt)
            await self._ledger.record("story_ai", "gemini", self._gemini_model, {"task": task}, 0.0)
            return data
        if self._openai is not None:
            raise AiBudgetExceededError()
        raise AiUnavailableError()


def get_story_writer(request: Request, ledger: UsageLedger = Depends(get_usage_ledger)) -> StoryWriter:
    state = request.app.state
    return StoryWriter(getattr(state, "openai_text", None), getattr(state, "ai_client", None), state.settings.gemini_model, ledger)
