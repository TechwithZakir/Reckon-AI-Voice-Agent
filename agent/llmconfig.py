"""Which language model the agent uses: the provider, its address, the model name and the key, read from the environment (set on the console's Integrations page).

Two kinds of provider are supported:
  anthropic   Anthropic's own API (or anything that speaks the same Messages API). ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL (default https://api.anthropic.com),
              ANTHROPIC_MODEL (default: `llm.model` in the config, else claude-sonnet-5-5).
  openai      Any server that speaks the OpenAI "chat completions" API: OpenAI itself, OpenRouter, Together, Groq, a vLLM or Ollama server of your own, and so on.
              LLM_OPENAI_API_KEY, LLM_OPENAI_BASE_URL (default https://api.openai.com/v1; Ollama: http://localhost:11434/v1), LLM_OPENAI_MODEL (required: there is no safe default).
LLM_PROVIDER picks one (default anthropic). Everything that talks to a model asks this module, so the phone agent, Try the agent, Ask AI and the connection test always agree.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

PROVIDERS = ("anthropic", "openai")
DEFAULT_BASE = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1"}
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"


@dataclass(frozen=True)
class LlmSettings:
    provider: str
    base_url: str
    model: str
    api_key: str

    @property
    def label(self) -> str:
        return ("Anthropic" if self.provider == "anthropic" else "OpenAI-compatible") + f" {self.model}"


def provider(env=None) -> str:
    env = os.environ if env is None else env
    p = (env.get("LLM_PROVIDER") or "anthropic").strip().lower()
    return p if p in PROVIDERS else "anthropic"


def missing(env=None, cfg_llm: dict | None = None) -> list[str]:
    """What is still to be entered, in words a person can act on. Empty when the model can be used."""
    env = os.environ if env is None else env
    out = []
    if provider(env) == "anthropic":
        if not env.get("ANTHROPIC_API_KEY"):
            out.append("the Anthropic API key")
    else:
        if not env.get("LLM_OPENAI_API_KEY"):
            out.append("the API key")
        if not env.get("LLM_OPENAI_MODEL"):
            out.append("the model name")
    return out


def resolve(env=None, cfg_llm: dict | None = None) -> LlmSettings | None:
    """The model settings in force, or None when something needed is missing."""
    env = os.environ if env is None else env
    if missing(env, cfg_llm):
        return None
    if provider(env) == "anthropic":
        return LlmSettings("anthropic", (env.get("ANTHROPIC_BASE_URL") or DEFAULT_BASE["anthropic"]).rstrip("/"),
                           env.get("ANTHROPIC_MODEL") or (cfg_llm or {}).get("model") or DEFAULT_ANTHROPIC_MODEL, env["ANTHROPIC_API_KEY"])
    return LlmSettings("openai", (env.get("LLM_OPENAI_BASE_URL") or DEFAULT_BASE["openai"]).rstrip("/"), env["LLM_OPENAI_MODEL"], env["LLM_OPENAI_API_KEY"])


def not_ready_message(env=None, cfg_llm: dict | None = None) -> str:
    m = missing(env, cfg_llm)
    return ("Add " + " and ".join(m) + " under Language model on the Integrations page") if m else ""
