"""Which language-model service this project talks to.

One setting, LLM_PROVIDER, moves everything that asks a model something: the
live voice agent, the call reviewer, and the test conversations.

  LLM_PROVIDER=openai   (the default) OpenAI, with OPENAI_API_KEY
  LLM_PROVIDER=groq     Groq, with GROQ_API_KEY

Groq speaks the same API as OpenAI at a different address, so the same client
code is used for both; only the key, the address and the model names change.

Agent definitions and the tools name OpenAI models ("gpt-4o-mini", "gpt-5").
With Groq those names are swapped for Groq models:

  GROQ_LLM_MODEL      the everyday model: the agent itself, the simulated
                      caller, call summaries. Default llama-3.3-70b-versatile.
  GROQ_STRONG_MODEL   the careful model that grades calls against the rules.
                      Default openai/gpt-oss-120b.

A model name that is not an OpenAI one is used as it is, so a definition can
name a Groq model directly.

Speech (hearing and speaking) is Sarvam either way and is not affected.
"""

from __future__ import annotations

import os

PROVIDERS = ("openai", "groq")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_GROQ_STRONG_MODEL = "openai/gpt-oss-120b"

# OpenAI's reasoning models. They are the ones this project uses for grading,
# and they refuse a temperature other than the default.
_OPENAI_REASONING_PREFIXES = ("gpt-5", "o1", "o3", "o4")
_OPENAI_PREFIXES = ("gpt-", "chatgpt-") + _OPENAI_REASONING_PREFIXES


def provider() -> str:
    value = (os.environ.get("LLM_PROVIDER") or "openai").strip().lower()
    if value not in PROVIDERS:
        raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}; got {value!r}")
    return value


def api_key_name() -> str:
    """The setting the key is read from, for messages to the person running this."""
    return "GROQ_API_KEY" if provider() == "groq" else "OPENAI_API_KEY"


def api_key() -> str | None:
    if provider() == "groq":
        # GROK is the name an earlier .env used for the same Groq key.
        key = os.environ.get("GROQ_API_KEY") or os.environ.get("GROK")
    else:
        key = os.environ.get("OPENAI_API_KEY")
    return (key or "").strip() or None


def base_url() -> str | None:
    """The API address, or None for the client's own default (OpenAI)."""
    if provider() == "groq":
        return (os.environ.get("GROQ_BASE_URL") or GROQ_BASE_URL).rstrip("/")
    return None


def is_openai_model(model: str) -> bool:
    return model.startswith(_OPENAI_PREFIXES)


def is_openai_reasoning_model(model: str) -> bool:
    return model.startswith(_OPENAI_REASONING_PREFIXES)


def resolve_model(model: str) -> str:
    """The model to actually ask, given the one a definition or tool names."""
    if provider() != "groq" or not is_openai_model(model):
        return model
    if is_openai_reasoning_model(model):
        return os.environ.get("GROQ_STRONG_MODEL") or DEFAULT_GROQ_STRONG_MODEL
    return os.environ.get("GROQ_LLM_MODEL") or DEFAULT_GROQ_MODEL


def accepts_temperature(model: str) -> bool:
    """Whether the model (as resolved) can be given a temperature."""
    return not is_openai_reasoning_model(model)


def chat_client():
    """A client for the chosen provider. The same class serves both."""
    from openai import OpenAI

    url = base_url()
    return OpenAI(api_key=api_key(), **({"base_url": url} if url else {}))
