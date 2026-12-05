"""Which language-model service this project talks to.

One setting, LLM_PROVIDER, moves everything that asks a model something: the
live voice agent, the call reviewer, and the test conversations.

  LLM_PROVIDER=openai   (the default) OpenAI, with OPENAI_API_KEY
  LLM_PROVIDER=groq     Groq, with GROQ_API_KEY
  LLM_PROVIDER=gemini   Google Gemini, with GEMINI_API_KEY (or GOOGLE_API_KEY),
                        a key from Google AI Studio
  LLM_PROVIDER=bedrock  Amazon Bedrock (Amazon's Ergo model by default), with
                        AWS_BEARER_TOKEN_BEDROCK, a Bedrock API key, and
                        BEDROCK_REGION, the region the key was made in

Groq, Gemini and Bedrock all answer the same API as OpenAI at a different
address, so the reviewer and the test conversations use one client for all of
them; only the key, the address and the model names change. The live voice
agent uses that same client for OpenAI, Groq and Bedrock, and LiveKit's own
Google plugin for Gemini (see build_llm in agent_shared.py).

Agent definitions and the tools name OpenAI models ("gpt-4o-mini", "gpt-5").
With another provider those names are swapped for that provider's models, set
with its own prefix (GROQ_, GEMINI_ or BEDROCK_):

  <PREFIX>_LLM_MODEL
      the everyday model: the agent itself, the simulated caller, call
      summaries. Defaults: openai/gpt-oss-120b, gemini-3.5-flash-lite,
      global.amazon.ergo-1.0.
  <PREFIX>_STRONG_MODEL
      the careful model that grades calls against the rules. Same defaults.
  <PREFIX>_REASONING_EFFORT
      how long the everyday model thinks before it answers: low (the default),
      medium or high. A caller is waiting, so the agent answers on "low";
      grading is left to think.
  <PREFIX>_BASE_URL
      the API address, if not the usual one.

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

The Bedrock settings come from Amazon's model card for Ergo-1.0 (launched
2026-12-01) and have NOT been run: no key. Ergo is reached only through an
inference profile, global.amazon.ergo-1.0 or us.amazon.ergo-1.0, never the bare
model id. Its thinking cannot be switched off ("none" is refused), and the
thinking is taken out of the reply's token allowance, which the card says to
keep at 8,192 or more.

A model name that is not an OpenAI one is used as it is, so a definition can
name another provider's model directly.

One thing can be moved on its own: grading against the rules. That is the
grader of test conversations (tests/eval/rubric.py) and the rule-grading step
of the call reviewer (tools/call_reviewer.py). JUDGE_LLM_PROVIDER names the
provider that grades, with that provider's own key and its
<PREFIX>_STRONG_MODEL; left unset, grading follows LLM_PROVIDER like
everything else. It exists because an agent should not mark its own work: on
Gemini's free plan the only model that carries a call is the lite one, and as
a grader it gave the same sentence a pass one day and a fail the next. A
grading request is small next to the agent's 9,000-token turns (1,100 to 1,900
tokens for a test conversation, which is graded on its own rules; about 5,000
for a short real call, which is graded on all of them), so it fits a free plan
the agent does not, such as Groq's. Call summaries stay on LLM_PROVIDER.

Speech (hearing and speaking) is Sarvam either way and is not affected.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
DEFAULT_GROQ_REASONING_EFFORT = "low"
DEFAULT_GROQ_STRONG_MODEL = "openai/gpt-oss-120b"

# Gemini's OpenAI-compatible address, used by the reviewer and the tests.
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_REASONING_EFFORT = "low"
DEFAULT_GEMINI_STRONG_MODEL = "gemini-3.5-flash-lite"

# Bedrock's OpenAI-compatible address is per region.
BEDROCK_BASE_URL = "https://bedrock-runtime.{region}.amazonaws.com/openai/v1"
DEFAULT_BEDROCK_REGION = "us-east-1"
DEFAULT_BEDROCK_MODEL = "global.amazon.ergo-1.0"
DEFAULT_BEDROCK_REASONING_EFFORT = "low"
DEFAULT_BEDROCK_STRONG_MODEL = "global.amazon.ergo-1.0"


@dataclass(frozen=True)
class _Service:
    """A provider other than OpenAI."""

    prefix: str                  # of its settings: GROQ_LLM_MODEL and so on
    key_names: tuple[str, ...]   # where its key is read from, first one that is set
    model: str
    strong_model: str
    effort: str
    thinks: tuple[str, ...]      # a model whose name contains one of these thinks before answering
    # The smallest reply allowance a thinking model should be given, where the
    # provider takes the thinking out of that allowance.
    min_thinking_tokens: int = 0


_SERVICES = {
    # GROK is the name an earlier .env used for the same Groq key.
    "groq": _Service("GROQ", ("GROQ_API_KEY", "GROK"), DEFAULT_GROQ_MODEL, DEFAULT_GROQ_STRONG_MODEL,
                     DEFAULT_GROQ_REASONING_EFFORT, ("gpt-oss",)),
    # GOOGLE_API_KEY is the name Google's own tools and LiveKit's plugin use.
    "gemini": _Service("GEMINI", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), DEFAULT_GEMINI_MODEL,
                       DEFAULT_GEMINI_STRONG_MODEL, DEFAULT_GEMINI_REASONING_EFFORT, ("gemini-",)),
    "bedrock": _Service("BEDROCK", ("AWS_BEARER_TOKEN_BEDROCK",), DEFAULT_BEDROCK_MODEL,
                        DEFAULT_BEDROCK_STRONG_MODEL, DEFAULT_BEDROCK_REASONING_EFFORT, ("ergo",),
                        min_thinking_tokens=8192),
}
PROVIDERS = ("openai", *_SERVICES)

# OpenAI's reasoning models. They are the ones this project uses for grading,
# and they refuse a temperature other than the default.
_OPENAI_REASONING_PREFIXES = ("gpt-5", "o1", "o3", "o4")
_OPENAI_PREFIXES = ("gpt-", "chatgpt-") + _OPENAI_REASONING_PREFIXES


def provider() -> str:
    value = (os.environ.get("LLM_PROVIDER") or "openai").strip().lower()
    if value not in PROVIDERS:
        raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}; got {value!r}")
    return value


def judge_provider() -> str:
    """The provider that grades test conversations: JUDGE_LLM_PROVIDER, or the
    one everything else uses."""
    value = (os.environ.get("JUDGE_LLM_PROVIDER") or "").strip().lower()
    if not value:
        return provider()
    if value not in PROVIDERS:
        raise ValueError(f"JUDGE_LLM_PROVIDER must be one of {', '.join(PROVIDERS)}; got {value!r}")
    return value


def _service(name: str | None = None) -> _Service | None:
    return _SERVICES.get(name or provider())


def _setting(service: _Service, name: str) -> str | None:
    return (os.environ.get(f"{service.prefix}_{name}") or "").strip() or None


def api_key_name() -> str:
    """The setting the key is read from, for messages to the person running this."""
    service = _service()
    return service.key_names[0] if service else "OPENAI_API_KEY"


def api_key(provider_name: str | None = None) -> str | None:
    service = _service(provider_name)
    for name in service.key_names if service else ("OPENAI_API_KEY",):
        key = (os.environ.get(name) or "").strip()
        if key:
            return key
    return None


def bedrock_region() -> str:
    for name in ("BEDROCK_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"):
        region = (os.environ.get(name) or "").strip()
        if region:
            return region
    return DEFAULT_BEDROCK_REGION


def base_url(provider_name: str | None = None) -> str | None:
    """The API address, or None for the client's own default (OpenAI)."""
    service = _service(provider_name)
    if not service:
        return None
    usual = {
        "groq": GROQ_BASE_URL,
        "gemini": GEMINI_BASE_URL,
        "bedrock": BEDROCK_BASE_URL.format(region=bedrock_region()),
    }[provider_name or provider()]
    return (_setting(service, "BASE_URL") or usual).rstrip("/")


def is_openai_model(model: str) -> bool:
    return model.startswith(_OPENAI_PREFIXES)


def is_openai_reasoning_model(model: str) -> bool:
    return model.startswith(_OPENAI_REASONING_PREFIXES)


def resolve_model(model: str, provider_name: str | None = None) -> str:
    """The model to actually ask, given the one a definition or tool names."""
    service = _service(provider_name)
    if not service or not is_openai_model(model):
        return model
    if is_openai_reasoning_model(model):
        return _setting(service, "STRONG_MODEL") or service.strong_model
    return _setting(service, "LLM_MODEL") or service.model


def judge_model(model: str) -> str:
    """The model that grades a test conversation, given the one rubric.py names."""
    return resolve_model(model, judge_provider())


def reasoning_effort(model: str) -> str | None:
    """How long the everyday model should think before answering, or None when
    nothing should be said about it: OpenAI, a grading model, or a model that
    does not think. `model` is named as a definition or tool names it."""
    service = _service()
    if not service or is_openai_reasoning_model(model):
        return None
    resolved = resolve_model(model)
    if not any(marker in resolved for marker in service.thinks):
        return None
    return _setting(service, "REASONING_EFFORT") or service.effort


def request_options(model: str) -> dict:
    """Extra settings for a request through the OpenAI-style client."""
    effort = reasoning_effort(model)
    return {"reasoning_effort": effort} if effort else {}


def reply_allowance(model: str, plain: int) -> int:
    """The token allowance for a reply that needs `plain` tokens of speech. A
    model that thinks first spends part of its allowance on thinking, so it is
    given more; how much more depends on the provider."""
    if not reasoning_effort(model):
        return plain
    return max(plain * 4, _service().min_thinking_tokens)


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


def chat_client(provider_name: str | None = None, **options):
    """A client for the chosen provider. The same class serves all of them."""
    from openai import OpenAI

    url = base_url(provider_name)
    return OpenAI(api_key=api_key(provider_name), **({"base_url": url} if url else {}), **options)


# A grading request that fails marks the whole conversation ERROR, and playing
# it again costs every one of its requests. So the grader waits out a rate
# limit a few more times than the client's default of two.
JUDGE_MAX_RETRIES = 5


def judge_client():
    """A client for the provider that grades test conversations."""
    return chat_client(judge_provider(), max_retries=JUDGE_MAX_RETRIES)
