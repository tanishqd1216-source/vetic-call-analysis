"""Which language-model service this project talks to.

One setting, LLM_PROVIDER, moves everything that asks a model something: the
live voice agent, the call reviewer, and the test conversations.

  LLM_PROVIDER=openai   (the default) OpenAI, with OPENAI_API_KEY
  LLM_PROVIDER=groq     Groq, with GROQ_API_KEY
  LLM_PROVIDER=gemini   Google Gemini, with GEMINI_API_KEY (or GOOGLE_API_KEY),
                        a key from Google AI Studio

Groq and Gemini both answer the same API as OpenAI at a different address, so
the reviewer and the test conversations use one client for all three; only the
key, the address and the model names change. The live voice agent uses that
same client for OpenAI and Groq, and LiveKit's own Google plugin for Gemini
(see build_llm in agent_shared.py).

Agent definitions and the tools name OpenAI models ("gpt-4o-mini", "gpt-5").
With another provider those names are swapped for that provider's models:

  GROQ_LLM_MODEL / GEMINI_LLM_MODEL
      the everyday model: the agent itself, the simulated caller, call
      summaries. Defaults: openai/gpt-oss-120b, gemini-3.5-flash-lite.
  GROQ_STRONG_MODEL / GEMINI_STRONG_MODEL
      the careful model that grades calls against the rules.
      Defaults: openai/gpt-oss-120b, gemini-3.5-flash-lite.
  GROQ_REASONING_EFFORT / GEMINI_REASONING_EFFORT
      how long the everyday model thinks before it answers: low (the default),
      medium or high. A caller is waiting, so the agent answers on "low";
      grading is left to think.

The Groq default was chosen by trying one real turn of the sales agent on each
model a new Groq account has (2026-12-03): gpt-oss-120b and gpt-oss-20b both
looked the answer up with the knowledge tool in under a second, while
qwen/qwen3.8-27b answered from nowhere with invented prices.
llama-3.3-70b-versatile is not open to new accounts.

The Gemini default was chosen the same way on a free AI Studio key
(2026-12-03). gemini-3.5-flash-lite answered a sales turn in 0.9s and the
inbound agent's 9,000-token turn in 2.3s. gemini-3.8-flash took 5.7s on the
small turn and returned 503 on the large one; gemini-4-hydrogen 3.7s and 503;
gemini-3.5-flash took 109s for a short summary. So the lite model also does
the grading for now, which is weaker than the gpt-5 grading it stands in for;
on a paid plan set GEMINI_STRONG_MODEL to a larger model.

A model name that is not an OpenAI one is used as it is, so a definition can
name another provider's model directly.

Speech (hearing and speaking) is Sarvam either way and is not affected.
"""

from __future__ import annotations

import os

PROVIDERS = ("openai", "groq", "gemini")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_GROQ_REASONING_EFFORT = "low"
DEFAULT_GROQ_STRONG_MODEL = "openai/gpt-oss-120b"

# Gemini's OpenAI-compatible address, used by the reviewer and the tests.
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_REASONING_EFFORT = "low"
DEFAULT_GEMINI_STRONG_MODEL = "gemini-3.5-flash-lite"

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
    return {"groq": "GROQ_API_KEY", "gemini": "GEMINI_API_KEY"}.get(provider(), "OPENAI_API_KEY")


def api_key() -> str | None:
    chosen = provider()
    if chosen == "groq":
        # GROK is the name an earlier .env used for the same Groq key.
        key = os.environ.get("GROQ_API_KEY") or os.environ.get("GROK")
    elif chosen == "gemini":
        # GOOGLE_API_KEY is the name Google's own tools and LiveKit's plugin use.
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    else:
        key = os.environ.get("OPENAI_API_KEY")
    return (key or "").strip() or None


def base_url() -> str | None:
    """The API address, or None for the client's own default (OpenAI)."""
    chosen = provider()
    if chosen == "groq":
        return (os.environ.get("GROQ_BASE_URL") or GROQ_BASE_URL).rstrip("/")
    if chosen == "gemini":
        return (os.environ.get("GEMINI_BASE_URL") or GEMINI_BASE_URL).rstrip("/")
    return None


def is_openai_model(model: str) -> bool:
    return model.startswith(_OPENAI_PREFIXES)


def is_openai_reasoning_model(model: str) -> bool:
    return model.startswith(_OPENAI_REASONING_PREFIXES)


def resolve_model(model: str) -> str:
    """The model to actually ask, given the one a definition or tool names."""
    chosen = provider()
    if chosen == "openai" or not is_openai_model(model):
        return model
    strong = is_openai_reasoning_model(model)
    if chosen == "groq":
        if strong:
            return os.environ.get("GROQ_STRONG_MODEL") or DEFAULT_GROQ_STRONG_MODEL
        return os.environ.get("GROQ_LLM_MODEL") or DEFAULT_GROQ_MODEL
    if strong:
        return os.environ.get("GEMINI_STRONG_MODEL") or DEFAULT_GEMINI_STRONG_MODEL
    return os.environ.get("GEMINI_LLM_MODEL") or DEFAULT_GEMINI_MODEL


def reasoning_effort(model: str) -> str | None:
    """How long the everyday model should think before answering, or None when
    nothing should be said about it: OpenAI, a grading model, or a model that
    does not think. `model` is named as a definition or tool names it."""
    chosen = provider()
    if chosen == "openai" or is_openai_reasoning_model(model):
        return None
    resolved = resolve_model(model)
    if chosen == "groq" and "gpt-oss" in resolved:
        return os.environ.get("GROQ_REASONING_EFFORT") or DEFAULT_GROQ_REASONING_EFFORT
    if chosen == "gemini" and resolved.startswith("gemini-"):
        return os.environ.get("GEMINI_REASONING_EFFORT") or DEFAULT_GEMINI_REASONING_EFFORT
    return None


def request_options(model: str) -> dict:
    """Extra settings for a request through the OpenAI-style client."""
    effort = reasoning_effort(model)
    return {"reasoning_effort": effort} if effort else {}


def tool_call_message(call) -> dict:
    """A tool call the model made, as it has to be sent back in the next
    request. Anything extra the provider attached goes back with it: Gemini
    attaches a signature of its thinking (extra_content) and answers 400 if a
    tool call comes back without it."""
    message = {
        "id": call.id,
        "type": "function",
        "function": {"name": call.function.name, "arguments": call.function.arguments},
    }
    extra = getattr(call, "model_extra", None) or {}
    message.update({name: value for name, value in extra.items() if value is not None})
    return message


def accepts_temperature(model: str) -> bool:
    """Whether the model (as resolved) can be given a temperature."""
    return not is_openai_reasoning_model(model)


def chat_client():
    """A client for the chosen provider. The same class serves all three."""
    from openai import OpenAI

    url = base_url()
    return OpenAI(api_key=api_key(), **({"base_url": url} if url else {}))
