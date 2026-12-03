"""llm_provider: one setting moves every model call between OpenAI and Groq."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_provider  # noqa: E402

SETTINGS = (
    "LLM_PROVIDER", "OPENAI_API_KEY", "GROQ_API_KEY", "GROK", "GROQ_BASE_URL", "GROQ_LLM_MODEL", "GROQ_STRONG_MODEL",
    "GROQ_REASONING_EFFORT",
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


def test_an_unknown_provider_is_refused(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "grok")
    with pytest.raises(ValueError, match="LLM_PROVIDER"):
        llm_provider.provider()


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
