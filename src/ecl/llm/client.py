"""Provider-agnostic client: ``complete(prompt, schema)`` returns a validated model.

Every call is logged with provider, model, a hash of the prompt and token counts; prompt and
reply text are never logged. Credentials come from the environment, never from the config.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from ecl.audit.hashing import sha256_bytes
from ecl.config.models import LlmConfig
from ecl.errors import ConfigError, EclError
from ecl.logging import get_logger

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)
TIMEOUT_S = 120
MAX_TOKENS = 16_000


class LlmError(EclError):
    """The provider failed, declined, or returned something unusable."""


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int
    output_tokens: int


class Provider(Protocol):
    name: str

    def send(self, model: str, prompt: str, schema: dict[str, Any]) -> Reply: ...


def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            out: dict[str, Any] = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise LlmError(f"{url} returned HTTP {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise LlmError(f"Could not reach {url}: {exc}") from exc
    return out


class OllamaProvider:
    """A model on this machine; data does not leave it (default provider)."""

    name = "ollama"

    def send(self, model: str, prompt: str, schema: dict[str, Any]) -> Reply:
        base = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        if "://" not in base:
            base = f"http://{base}"
        r = _post(
            f"{base}/api/chat",
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "format": schema,
                "stream": False,
            },
            {},
        )
        return Reply(
            str(r.get("message", {}).get("content", "")),
            int(r.get("prompt_eval_count", 0)),
            int(r.get("eval_count", 0)),
        )


class AnthropicProvider:
    """Claude through the official SDK (``uv sync --extra llm``)."""

    name = "anthropic"

    def send(self, model: str, prompt: str, schema: dict[str, Any]) -> Reply:
        try:
            import anthropic
        except ImportError as exc:
            raise ConfigError("Install the Anthropic SDK first: uv sync --extra llm") from exc
        try:
            r = anthropic.Anthropic(timeout=TIMEOUT_S).messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.APIStatusError as exc:
            raise LlmError(f"Anthropic API returned HTTP {exc.status_code}") from exc
        except anthropic.AnthropicError as exc:
            raise LlmError(f"Anthropic API call failed: {type(exc).__name__}") from exc
        if r.stop_reason != "end_turn":
            raise LlmError(f"The model stopped early ({r.stop_reason}); nothing was used")
        text = "".join(b.text for b in r.content if b.type == "text")
        return Reply(text, r.usage.input_tokens, r.usage.output_tokens)


class OpenAIProvider:
    name = "openai"

    def send(self, model: str, prompt: str, schema: dict[str, Any]) -> Reply:
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ConfigError("Set OPENAI_API_KEY to use llm.provider: openai")
        r = _post(
            "https://api.openai.com/v1/chat/completions",
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "reply", "strict": True, "schema": schema},
                },
            },
            {"Authorization": f"Bearer {key}"},
        )
        try:
            text = str(r["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError("OpenAI reply had no message content") from exc
        u = r.get("usage", {})
        return Reply(text, int(u.get("prompt_tokens", 0)), int(u.get("completion_tokens", 0)))


PROVIDERS: dict[str, type[Provider]] = {
    "ollama": OllamaProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
}


@dataclass(frozen=True)
class LLMClient:
    provider: Provider
    model: str

    def complete(self, prompt: str, schema: type[T]) -> T:
        r = self.provider.send(self.model, prompt, schema.model_json_schema())
        log.info(
            "llm.call",
            provider=self.provider.name,
            model=self.model,
            prompt_sha256=sha256_bytes(prompt.encode()),
            input_tokens=r.input_tokens,
            output_tokens=r.output_tokens,
        )
        try:
            return schema.model_validate_json(r.text)
        except ValidationError as exc:
            raise LlmError(
                f"The model's reply did not match the expected format ({exc.error_count()} errors)"
            ) from exc


def make_client(cfg: LlmConfig) -> LLMClient:
    """Client from config; refuses unless the client config switches the module on."""
    if not cfg.enabled:
        raise ConfigError("The LLM module is off. Set llm.enabled: true in the client config.")
    if not cfg.model:
        raise ConfigError(f"Set llm.model to the {cfg.provider} model to use")
    return LLMClient(PROVIDERS[cfg.provider](), cfg.model)
