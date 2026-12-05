"""OpenAI text generation over the Responses API (J-8, decision Q-2: gpt-6-luna).

Used for writing and editing stories. Only the teacher's own text is sent
(her idea, the story's plan and scenes); never anything about children.

Two reply formats:
- `schema`: Structured Outputs with a strict JSON Schema (the reply is
  guaranteed to match it), for small fixed shapes such as a story plan.
- no schema: JSON mode (a single JSON object), for larger shapes that the
  existing cleaners already validate (scene layouts).

Every call returns its token usage so the caller can log the cost.
"""

import json
import logging
from typing import Any

import httpx
from pydantic import BaseModel

from app.modules.ai.client import AiReplyFormatError, parse_json_reply
from app.shared.errors.exceptions import (
    AiBusyError,
    AiFailedError,
    AiRateLimitedError,
    AiRejectedError,
)

logger = logging.getLogger("app.ai")

API_URL = "https://api.openai.com/v1/responses"


class TextUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class OpenAiTextClient:
    def __init__(self, api_key: str, model: str, http: httpx.AsyncClient, max_output_tokens: int = 12_000) -> None:
        self._api_key = api_key
        self.model = model
        self._http = http
        self._max_output = max_output_tokens

    async def generate_json(self, system: str, prompt: str) -> Any:
        """Same contract as GeminiClient.generate_json (JSON mode, usage dropped)."""
        return (await self.generate(system, prompt))[0]

    async def generate(
        self, system: str, prompt: str, schema: dict[str, Any] | None = None, name: str = "reply"
    ) -> tuple[Any, TextUsage]:
        fmt: dict[str, Any] = (
            {"type": "json_schema", "name": name, "schema": schema, "strict": True} if schema else {"type": "json_object"}
        )
        body = {
            "model": self.model,
            "instructions": system,
            "input": prompt,
            "text": {"format": fmt},
            "max_output_tokens": self._max_output,
            "store": False,  # nothing kept on OpenAI's side
        }
        try:
            response = await self._http.post(API_URL, json=body, headers={"Authorization": f"Bearer {self._api_key}"})
        except httpx.HTTPError as exc:
            logger.warning("openai text request failed: %s", type(exc).__name__)
            raise AiBusyError() from exc
        if response.status_code == 429:
            self._log(response)
            raise AiRateLimitedError("خدمة الذكاء وصلت حدّها، حاولي بعد قليل")
        if response.status_code >= 500:
            self._log(response)
            raise AiBusyError()
        if response.status_code != 200:
            self._log(response)
            raise AiFailedError()
        data = response.json()
        usage = TextUsage(**{k: int((data.get("usage") or {}).get(k) or 0) for k in ("input_tokens", "output_tokens")})
        text, refused = _output_text(data)
        if refused:
            raise AiRejectedError()
        if data.get("status") == "incomplete" or not text:
            logger.warning("openai text incomplete reason=%s", (data.get("incomplete_details") or {}).get("reason"))
            raise AiReplyFormatError("incomplete reply")
        logger.info("openai text ok model=%s in=%s out=%s", self.model, usage.input_tokens, usage.output_tokens)
        try:
            return (json.loads(text) if schema else parse_json_reply(text)), usage
        except json.JSONDecodeError as exc:
            raise AiReplyFormatError("invalid JSON") from exc

    @staticmethod
    def _log(response: httpx.Response) -> None:
        try:
            error = response.json().get("error") or {}
        except ValueError:
            error = {}
        logger.warning(
            "openai text returned HTTP %s type=%s code=%s message=%s",
            response.status_code, error.get("type"), error.get("code"), str(error.get("message", ""))[:200],
        )


def _output_text(data: dict[str, Any]) -> tuple[str, bool]:
    """The reply text from a Responses API result, and whether the model refused."""
    parts: list[str] = []
    for item in data.get("output") or []:
        if item.get("type") != "message":
            continue
        for content in item.get("content") or []:
            if content.get("type") == "refusal":
                return "", True
            if content.get("type") == "output_text":
                parts.append(str(content.get("text") or ""))
    return "".join(parts), False
