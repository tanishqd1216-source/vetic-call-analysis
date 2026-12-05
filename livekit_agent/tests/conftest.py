"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def _openai_unless_a_test_says_otherwise(monkeypatch):
    """The tests describe the default provider, OpenAI: they assert its model
    names. A developer's own .env may select Groq (LLM_PROVIDER=groq), and the
    agent modules load that file, so pin the provider for every test. Tests of
    the switch itself (test_llm_provider.py) set what they need."""
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    for name in ("JUDGE_LLM_PROVIDER", "GROQ_LLM_MODEL", "GROQ_STRONG_MODEL", "GROQ_BASE_URL",
                 "GEMINI_LLM_MODEL", "GEMINI_STRONG_MODEL", "GEMINI_BASE_URL",
                 "BEDROCK_LLM_MODEL", "BEDROCK_STRONG_MODEL", "BEDROCK_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
