"""llm_provider: one setting moves every model call between OpenAI and Groq."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_provider  # noqa: E402

SETTINGS = (
    "LLM_PROVIDER", "JUDGE_LLM_PROVIDER", "OPENAI_API_KEY", "GROQ_API_KEY", "GROK", "GROQ_BASE_URL", "GROQ_LLM_MODEL", "GROQ_STRONG_MODEL",
    "GROQ_REASONING_EFFORT", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_BASE_URL", "GEMINI_LLM_MODEL",
    "GEMINI_STRONG_MODEL", "GEMINI_REASONING_EFFORT", "AWS_BEARER_TOKEN_BEDROCK", "BEDROCK_REGION", "AWS_REGION",
    "AWS_DEFAULT_REGION", "BEDROCK_BASE_URL", "BEDROCK_LLM_MODEL", "BEDROCK_STRONG_MODEL", "BEDROCK_REASONING_EFFORT",
)


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)


def test_openai_is_the_default_and_changes_nothing(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    assert llm_provider.provider() == "openai"
    assert llm_provider.api_key() == "sk-test"
    assert llm_provider.api_key_name() == "OPENAI_API_KEY"
    assert llm_provider.base_url() is None
    for model in ("gpt-4o-mini", "gpt-5", "llama-3.3-70b-versatile"):
        assert llm_provider.resolve_model(model) == model


def test_groq_swaps_the_key_the_address_and_openai_model_names(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", " Groq ")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    assert llm_provider.provider() == "groq"
    assert llm_provider.api_key() == "gsk_test"
    assert llm_provider.api_key_name() == "GROQ_API_KEY"
    assert llm_provider.base_url() == "https://api.groq.com/openai/v1"
    # Everyday models go to the everyday Groq model, grading models to the strong one.
    assert llm_provider.resolve_model("gpt-4o-mini") == llm_provider.DEFAULT_GROQ_MODEL
    assert llm_provider.resolve_model("gpt-4.1") == llm_provider.DEFAULT_GROQ_MODEL
    assert llm_provider.resolve_model("gpt-5") == llm_provider.DEFAULT_GROQ_STRONG_MODEL
    assert llm_provider.resolve_model("o3") == llm_provider.DEFAULT_GROQ_STRONG_MODEL
    # A definition that already names a Groq model keeps it.
    assert llm_provider.resolve_model("openai/gpt-oss-20b") == "openai/gpt-oss-20b"
    assert llm_provider.resolve_model("llama-3.1-8b-instant") == "llama-3.1-8b-instant"


def test_groq_models_and_address_can_be_set(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_LLM_MODEL", "llama-3.1-8b-instant")
    monkeypatch.setenv("GROQ_STRONG_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_BASE_URL", "http://localhost:9999/v1/")
    assert llm_provider.resolve_model("gpt-4o-mini") == "llama-3.1-8b-instant"
    assert llm_provider.resolve_model("gpt-5") == "llama-3.3-70b-versatile"
    assert llm_provider.base_url() == "http://localhost:9999/v1"


def test_the_older_name_for_the_groq_key_still_works(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    assert llm_provider.api_key() is None
    monkeypatch.setenv("GROK", "gsk_old_name")
    assert llm_provider.api_key() == "gsk_old_name"
    monkeypatch.setenv("GROQ_API_KEY", "gsk_new_name")
    assert llm_provider.api_key() == "gsk_new_name"


def test_gemini_swaps_the_key_the_address_and_openai_model_names(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert llm_provider.api_key() is None
    assert llm_provider.api_key_name() == "GEMINI_API_KEY"
    # Google's own name for the key is accepted, and the project's wins.
    monkeypatch.setenv("GOOGLE_API_KEY", "google-name")
    assert llm_provider.api_key() == "google-name"
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-name")
    assert llm_provider.api_key() == "gemini-name"
    assert llm_provider.base_url() == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert llm_provider.resolve_model("gpt-4o-mini") == llm_provider.DEFAULT_GEMINI_MODEL
    assert llm_provider.resolve_model("gpt-5") == llm_provider.DEFAULT_GEMINI_STRONG_MODEL
    assert llm_provider.resolve_model("gemini-4-hydrogen") == "gemini-4-hydrogen"
    # The agent answers quickly; grading is left to think.
    assert llm_provider.reasoning_effort("gpt-4o-mini") == "low"
    assert llm_provider.request_options("gpt-4o-mini") == {"reasoning_effort": "low"}
    assert llm_provider.reasoning_effort("gpt-5") is None
    monkeypatch.setenv("GEMINI_LLM_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_STRONG_MODEL", "gemini-4-neon")
    monkeypatch.setenv("GEMINI_REASONING_EFFORT", "minimal")
    assert llm_provider.resolve_model("gpt-4o-mini") == "gemini-3.8-flash"
    assert llm_provider.resolve_model("gpt-5") == "gemini-4-neon"
    assert llm_provider.reasoning_effort("gpt-4o-mini") == "minimal"


def test_the_live_agent_uses_the_google_plugin_for_gemini(monkeypatch):
    google = pytest.importorskip("livekit.plugins.google")
    import agent_shared

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    built = agent_shared.build_llm("gpt-4o-mini")
    assert isinstance(built, google.LLM)
    assert built.model == llm_provider.DEFAULT_GEMINI_MODEL


def test_bedrock_points_at_the_region_and_asks_for_ergo(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    assert llm_provider.api_key() is None
    assert llm_provider.api_key_name() == "AWS_BEARER_TOKEN_BEDROCK"
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "bedrock-key")
    assert llm_provider.api_key() == "bedrock-key"
    assert llm_provider.base_url() == "https://bedrock-runtime.us-east-1.amazonaws.com/openai/v1"
    # The project's own setting wins over AWS's general ones.
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    assert llm_provider.base_url() == "https://bedrock-runtime.eu-west-1.amazonaws.com/openai/v1"
    monkeypatch.setenv("BEDROCK_REGION", "ap-south-1")
    assert llm_provider.base_url() == "https://bedrock-runtime.ap-south-1.amazonaws.com/openai/v1"
    # Ergo is reached through an inference profile, never the bare model id.
    assert llm_provider.resolve_model("gpt-4o-mini") == "global.amazon.ergo-1.0"
    assert llm_provider.resolve_model("gpt-5") == "global.amazon.ergo-1.0"
    assert llm_provider.request_options("gpt-4o-mini") == {"reasoning_effort": "low"}
    assert llm_provider.request_options("gpt-5") == {}
    # Its thinking comes out of the reply allowance, which must stay large.
    assert llm_provider.reply_allowance("gpt-4o-mini", 150) == 8192
    monkeypatch.setenv("BEDROCK_LLM_MODEL", "us.amazon.ergo-1.0")
    assert llm_provider.resolve_model("gpt-4o-mini") == "us.amazon.ergo-1.0"


def test_a_thinking_model_gets_a_larger_reply_allowance(monkeypatch):
    assert llm_provider.reply_allowance("gpt-4o-mini", 150) == 150
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    assert llm_provider.reply_allowance("gpt-4o-mini", 150) == 600
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    assert llm_provider.reply_allowance("gpt-4o-mini", 100) == 400
    # A model that does not think keeps the plain allowance.
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_LLM_MODEL", "llama-3.1-8b-instant")
    assert llm_provider.reply_allowance("gpt-4o-mini", 150) == 150


def test_the_live_agent_reaches_bedrock_through_the_openai_style_client(monkeypatch):
    openai_plugin = pytest.importorskip("livekit.plugins.openai")
    import agent_shared

    monkeypatch.setenv("LLM_PROVIDER", "bedrock")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "not-a-real-key")
    built = agent_shared.build_llm("gpt-4o-mini")
    assert isinstance(built, openai_plugin.LLM)
    assert built.model == "global.amazon.ergo-1.0"


def test_an_unknown_provider_is_refused(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "grok")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        llm_provider.provider()


def test_the_grader_follows_the_agent_unless_it_is_given_a_provider_of_its_own(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    assert llm_provider.judge_provider() == "gemini"
    assert llm_provider.judge_model("gpt-5") == llm_provider.DEFAULT_GEMINI_STRONG_MODEL
    assert str(llm_provider.judge_client().base_url).rstrip("/") == llm_provider.GEMINI_BASE_URL

    monkeypatch.setenv("JUDGE_LLM_PROVIDER", " Groq ")
    assert llm_provider.judge_provider() == "groq"
    assert llm_provider.judge_model("gpt-5") == llm_provider.DEFAULT_GROQ_STRONG_MODEL
    grader = llm_provider.judge_client()
    assert str(grader.base_url).rstrip("/") == llm_provider.GROQ_BASE_URL
    assert grader.api_key == "gsk_test"
    assert grader.max_retries == llm_provider.JUDGE_MAX_RETRIES
    # Nothing else moves: the agent, the simulated caller and the reviewer stay on Gemini.
    assert llm_provider.provider() == "gemini"
    assert llm_provider.resolve_model("gpt-5") == llm_provider.DEFAULT_GEMINI_STRONG_MODEL
    assert llm_provider.resolve_model("gpt-4o-mini") == llm_provider.DEFAULT_GEMINI_MODEL
    client = llm_provider.chat_client()
    assert str(client.base_url).rstrip("/") == llm_provider.GEMINI_BASE_URL
    assert client.api_key == "gemini-key"

    monkeypatch.setenv("GROQ_STRONG_MODEL", "openai/gpt-oss-20b")
    assert llm_provider.judge_model("gpt-5") == "openai/gpt-oss-20b"


def test_the_grader_can_be_openai_while_the_agent_is_not(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("JUDGE_LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert llm_provider.judge_model("gpt-5") == "gpt-5"
    assert llm_provider.judge_client().api_key == "sk-test"
    assert "openai.com" in str(llm_provider.judge_client().base_url)


def test_a_misspelt_grader_provider_is_refused(monkeypatch):
    monkeypatch.setenv("JUDGE_LLM_PROVIDER", "grok")
    with pytest.raises(ValueError, match="JUDGE_LLM_PROVIDER"):
        llm_provider.judge_provider()


def test_the_everyday_groq_model_is_told_to_think_briefly(monkeypatch):
    # OpenAI: nothing extra is sent.
    assert llm_provider.request_options("gpt-4o-mini") == {}
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    assert llm_provider.request_options("gpt-4o-mini") == {"reasoning_effort": "low"}
    assert llm_provider.request_options("openai/gpt-oss-20b") == {"reasoning_effort": "low"}
    # Grading is left to think for as long as it wants.
    assert llm_provider.request_options("gpt-5") == {}
    monkeypatch.setenv("GROQ_REASONING_EFFORT", "medium")
    assert llm_provider.request_options("gpt-4o-mini") == {"reasoning_effort": "medium"}
    # A model that does not think is sent nothing.
    monkeypatch.setenv("GROQ_LLM_MODEL", "llama-3.1-8b-instant")
    assert llm_provider.request_options("gpt-4o-mini") == {}


def test_a_tool_call_goes_back_with_whatever_the_provider_attached():
    from types import SimpleNamespace

    function = SimpleNamespace(name="search_knowledge_base", arguments='{"query": "groom"}')
    plain = SimpleNamespace(id="call_1", function=function)
    assert llm_provider.tool_call_message(plain) == {
        "id": "call_1", "type": "function",
        "function": {"name": "search_knowledge_base", "arguments": '{"query": "groom"}'},
    }
    # Gemini: the signature of its thinking has to come back with the call.
    signed = SimpleNamespace(id="call_2", function=function,
                             model_extra={"extra_content": {"google": {"thought_signature": "abc"}}, "index": None})
    assert llm_provider.tool_call_message(signed) == {
        "id": "call_2", "type": "function",
        "function": {"name": "search_knowledge_base", "arguments": '{"query": "groom"}'},
        "extra_content": {"google": {"thought_signature": "abc"}},
    }


def test_temperature_is_withheld_only_from_openai_reasoning_models():
    assert llm_provider.accepts_temperature("gpt-4o-mini")
    assert llm_provider.accepts_temperature("openai/gpt-oss-120b")
    assert llm_provider.accepts_temperature("llama-3.3-70b-versatile")
    assert not llm_provider.accepts_temperature("gpt-5")
    assert not llm_provider.accepts_temperature("o3-mini")


def test_the_client_points_at_the_chosen_service(monkeypatch):
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert "api.openai.com" in str(llm_provider.chat_client().base_url)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_test")
    client = llm_provider.chat_client()
    assert str(client.base_url).rstrip("/") == "https://api.groq.com/openai/v1"
    assert client.api_key == "gsk_test"
