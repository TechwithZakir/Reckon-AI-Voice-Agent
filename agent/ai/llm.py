"""Small LLM interface for the admin AI features (Ask AI, summaries, drafts). Separate from the live-call LLM.

AnthropicLlm uses the Messages API over httpx (no SDK). StubLlm is deterministic for tests and offline dev.
"""
from __future__ import annotations

import os
from typing import Protocol

import httpx


class LlmError(Exception):
    pass


class Llm(Protocol):
    async def complete(self, system: str, user: str, *, max_tokens: int = 500) -> str: ...


class StubLlm:
    """Echoes the FACTS block so tests can assert on grounded content without a network call."""

    async def complete(self, system: str, user: str, *, max_tokens: int = 500) -> str:
        return user.split("FACTS", 1)[-1].split("\n", 1)[-1].strip() if "FACTS" in user else "[stub] " + user[:120]


class AnthropicLlm:
    def __init__(self, api_key: str | None = None, model: str | None = None, timeout_s: float = 20.0,
                 client: httpx.AsyncClient | None = None, base_url: str = "https://api.anthropic.com") -> None:
        self.key = api_key or os.environ["ANTHROPIC_API_KEY"]
        self.model = model or os.environ.get("ANTHROPIC_MODEL") or os.environ.get("LLM_MODEL", "claude-sonnet-5-5")
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def complete(self, system: str, user: str, *, max_tokens: int = 500) -> str:
        try:
            r = await self._client.post(
                f"{self.base_url}/v1/messages",
                headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": self.model, "max_tokens": max_tokens, "system": system,
                      "messages": [{"role": "user", "content": user}]},
            )
        except httpx.HTTPError as exc:
            raise LlmError(f"llm transport error: {exc!r}") from exc
        if r.status_code != 200:
            raise LlmError(f"llm http {r.status_code}")
        parts = [b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text"]
        text = "".join(parts).strip()
        if not text:
            raise LlmError("empty llm response")
        return text


class OpenAiCompatLlm:
    """Any server that speaks the OpenAI chat-completions API (OpenAI, OpenRouter, Together, Groq, vLLM, Ollama, ...)."""

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1", timeout_s: float = 30.0, client: httpx.AsyncClient | None = None) -> None:
        self.key, self.model, self.base_url = api_key, model, base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=timeout_s)

    async def complete(self, system: str, user: str, *, max_tokens: int = 500) -> str:
        try:
            r = await self._client.post(f"{self.base_url}/chat/completions", headers={"Authorization": f"Bearer {self.key}", "content-type": "application/json"},
                                        json={"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        except httpx.HTTPError as exc:
            raise LlmError(f"llm transport error: {exc!r}") from exc
        if r.status_code != 200:
            raise LlmError(f"llm http {r.status_code}")
        try:
            text = (r.json()["choices"][0]["message"].get("content") or "").strip()
        except (KeyError, IndexError, ValueError):
            raise LlmError("unexpected llm response") from None
        if not text:
            raise LlmError("empty llm response")
        return text


def make_llm(settings, *, timeout_s: float = 20.0, model: str | None = None) -> Llm:
    """A client for the settings in force (agent.llmconfig.LlmSettings). `model` overrides the model for a small side task, on Anthropic only."""
    if settings.provider == "openai":
        return OpenAiCompatLlm(settings.api_key, settings.model, settings.base_url, timeout_s)
    return AnthropicLlm(api_key=settings.api_key, model=model or settings.model, timeout_s=timeout_s, base_url=settings.base_url)


class AutoLlm:
    """Uses the language model chosen on the Integrations page (Anthropic, or an OpenAI-compatible server) and the offline stand-in when none is set up. It decides on
    every call, so saving a key or switching provider takes effect at once, without restarting the server."""

    def __init__(self, cfg_llm: dict | None = None) -> None:
        self._sig: tuple | None = None
        self._llm: Llm = StubLlm()
        self.cfg_llm = cfg_llm or {}

    @property
    def live(self) -> bool:
        from .. import llmconfig
        return llmconfig.resolve(None, self.cfg_llm) is not None

    async def complete(self, system: str, user: str, *, max_tokens: int = 500) -> str:
        from .. import llmconfig
        st = llmconfig.resolve(None, self.cfg_llm)
        sig = (st.provider, st.base_url, st.model, st.api_key) if st else None
        if sig != self._sig:
            self._sig, self._llm = sig, (make_llm(st) if st else StubLlm())
        return await self._llm.complete(system, user, max_tokens=max_tokens)
