"""One OpenAI-compatible client for every model endpoint (ADR-029). The only module that imports openai.

Hosted vs local is data in ENDPOINTS, not profile machinery: core code only sees the LlmTarget literal."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final

import openai
from openai.lib._pydantic import to_strict_json_schema  # pyright: ignore[reportPrivateUsage]
from pydantic import BaseModel, ValidationError

from mkb.core.config import Secrets, Settings
from mkb.core.errors import ModelError, NetworkError, ProviderUnavailable, RateLimited, ValidationFailed
from mkb.core.models import Completion, LlmRequest, Usage
from mkb.core.types import DataPolicy, Lane, LlmTarget
from mkb.runtime.net import retry_after_seconds, retrying

logging.getLogger("openai").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)


@dataclass(frozen=True, slots=True)
class Endpoint:
    base_url: str
    data_policy: DataPolicy
    lane: Lane
    needs_key: bool
    extra_body: Mapping[str, Any] = field(default_factory=dict[str, Any])


LOCAL_PORT: Final = 8765
ENDPOINTS: Final[Mapping[LlmTarget, Endpoint]] = {
    "local": Endpoint(f"http://127.0.0.1:{LOCAL_PORT}/v1", DataPolicy.LOCAL, Lane.GPU, needs_key=False),
    # ZDR is always on; it is not a config toggle or left to account settings.
    "openrouter": Endpoint(
        "https://openrouter.ai/api/v1",
        DataPolicy.ZDR,
        Lane.NET,
        needs_key=True,
        extra_body={
            "provider": {"zdr": True, "data_collection": "deny"},
            "reasoning": {"effort": "low"},
            "usage": {"include": True},
        },
    ),
}


# USD per million tokens (input, output), used when the endpoint reports no cost.
PRICES: Final[Mapping[str, tuple[float, float]]] = {
    "anthropic/claude-haiku-5.5": (0.10, 0.50),
    "deepseek/deepseek-v4.1-flash": (0.05, 0.20),
}


class OpenAICompatLlm:
    name: ClassVar[str] = "openai-compat"

    def __init__(
        self,
        settings: Settings,
        secrets: Secrets,
        *,
        target: LlmTarget,
        base_url: str | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.endpoint = target
        self._ep = ENDPOINTS[target]
        self.model = settings.llm.local_model if target == "local" else settings.llm.openrouter_model
        key = secrets.openrouter_api_key.get_secret_value() if secrets.openrouter_api_key else None
        if self._ep.needs_key and not key:
            raise ProviderUnavailable(f"llm target {target!r} needs MKB_OPENROUTER_API_KEY (in .env)")
        # SDK retries are off: transient failures go through mkb.runtime.net.retrying only.
        self._client = openai.OpenAI(
            base_url=base_url or self._ep.base_url, api_key=key or "local", max_retries=0, timeout=timeout_s
        )

    @property
    def lane(self) -> Lane:
        return self._ep.lane

    @property
    def data_policy(self) -> DataPolicy:
        return self._ep.data_policy

    def version(self) -> str:
        return f"{self.endpoint}/{self.model}"

    def complete[T: BaseModel](
        self, req: LlmRequest, schema: type[T], *, context: Mapping[str, object] | None = None
    ) -> Completion[T]:
        json_schema = to_strict_json_schema(schema)
        system = req.system + "\n\nJSON Schema:\n" + json.dumps(json_schema, separators=(",", ":"))
        user: list[dict[str, Any]] = [{"type": "text", "text": req.user}]
        for img in req.images:
            url = f"data:{img.media_type};base64,{base64.b64encode(img.data).decode()}"
            user.append({"type": "image_url", "image_url": {"url": url}})
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user if req.images else req.user},
        ]
        fmt = {
            "type": "json_schema",
            "json_schema": {"name": schema.__name__, "strict": True, "schema": json_schema},
        }
        usage = Usage()
        for attempt in (0, 1):
            raw, u = self._call(messages, fmt, req)
            usage = Usage(
                input_tokens=usage.input_tokens + u.input_tokens,
                output_tokens=usage.output_tokens + u.output_tokens,
                cost_usd=(usage.cost_usd or 0.0) + (u.cost_usd or 0.0),
            )
            try:
                value = schema.model_validate_json(_strip_fences(raw), context=dict(context or {}))
                return Completion[T](value=value, model=self.model, usage=usage, repaired=attempt == 1)
            except ValidationError as e:
                if attempt == 1:
                    raise ValidationFailed(f"{schema.__name__} invalid after repair: {_errors(e)}") from e
                messages += [
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"Your JSON failed validation:\n{_errors(e)}\n"
                        "Return only the corrected JSON.",
                    },
                ]
        raise AssertionError("unreachable")

    def _call(
        self, messages: list[dict[str, Any]], fmt: dict[str, Any], req: LlmRequest
    ) -> tuple[str, Usage]:
        def once() -> Any:
            try:
                return self._client.chat.completions.create(
                    model=self.model,
                    messages=messages,  # pyright: ignore[reportArgumentType]
                    response_format=fmt,  # pyright: ignore[reportArgumentType]
                    max_tokens=req.max_tokens,
                    temperature=req.temperature,
                    extra_body=dict(self._ep.extra_body) or None,
                )
            except openai.RateLimitError as e:
                raise RateLimited(f"{self.endpoint}: 429", retry_after=retry_after_seconds(e)) from e
            except (openai.APIConnectionError, openai.APITimeoutError) as e:
                raise NetworkError(f"{self.endpoint}: {type(e).__name__}") from e
            except openai.APIStatusError as e:
                if e.status_code == 429:
                    raise RateLimited(f"{self.endpoint}: 429", retry_after=retry_after_seconds(e)) from e
                if e.status_code >= 500 or e.status_code == 408:
                    raise NetworkError(f"{self.endpoint}: HTTP {e.status_code}") from e
                raise ModelError(f"{self.endpoint}: HTTP {e.status_code}") from e

        resp = retrying(once)()
        content = resp.choices[0].message.content if resp.choices else None
        if not content:
            raise ModelError(f"{self.endpoint}: empty reply")
        u = resp.usage
        tin, tout = (u.prompt_tokens, u.completion_tokens) if u else (0, 0)
        reported = getattr(u, "cost", None) if u else None
        price = PRICES.get(self.model)
        cost = (
            float(reported)
            if isinstance(reported, int | float)
            else (
                (tin * price[0] + tout * price[1]) / 1e6
                if price
                else (0.0 if self.endpoint == "local" else None)
            )
        )
        return content, Usage(input_tokens=tin, output_tokens=tout, cost_usd=cost)


def _strip_fences(raw: str) -> str:
    s = raw.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else s
        s = s.rsplit("```", 1)[0]
    return s.strip()


def _errors(e: ValidationError) -> str:
    return "\n".join(
        f"- {'.'.join(str(x) for x in err['loc']) or 'root'}: {err['msg']}" for err in e.errors()
    )
