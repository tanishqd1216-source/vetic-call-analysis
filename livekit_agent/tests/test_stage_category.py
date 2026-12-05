"""Finding a live call's complaint category beside the call (stage_category.py)."""
import asyncio
import logging
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import stage_category  # noqa: E402
from stage_category import MAX_ATTEMPTS, CategoryFinder, clean_answer, request_messages, resolution_table  # noqa: E402

LOG = logging.getLogger("test")


def test_the_table_is_the_resolution_lookup_table_of_each_agent():
    import agent_inbound
    import agent_outbound

    for module in (agent_inbound, agent_outbound):
        table = resolution_table(module.CALL_FLOW)
        assert table.startswith("RESOLUTION LOOKUP TABLE")
        assert "CATEGORY: Pet got a cut or injury during grooming session" in table
        assert "=== DEFAULT" in table
        assert "STRICT 5-STEP PATTERN" not in table  # what follows the table is left out
    assert resolution_table("a call flow with no table") == ""


@pytest.mark.parametrize("answer, shown", [
    ("Pet got a cut or injury during grooming session", "Pet got a cut or injury during grooming session"),
    ('"Rash or allergy after grooming"', "Rash or allergy after grooming"),
    ("CATEGORY: Refund request (service not received, advance, pet deceased)",
     "Refund request (service not received, advance, pet deceased)"),
    ("Order marked delivered but not received / wrong product (this category is ONLY for a product ...)",
     "Order marked delivered but not received / wrong product"),
    ("CLINIC OPERATIONS team: Staff rude", "CLINIC OPERATIONS team: Staff rude"),
    ("DEFAULT", "Other"),
    ("NONE", ""), ("none.", ""), ("", ""), ("  ", ""),
])
def test_the_answer_is_cleaned_for_the_calling_page(answer, shown):
    assert clean_answer(answer) == shown


def test_the_request_carries_the_table_and_what_the_customer_said():
    system, user = request_messages("TABLE TEXT", ["My dog got cut", " "])
    assert system["content"].endswith("TABLE TEXT")
    assert user["content"] == "The customer has said:\n- My dog got cut"


def run_finder(lines, answers, *, table="RESOLUTION LOOKUP TABLE\nCATEGORY: X"):
    """Feeds `lines` to a finder whose model answers from `answers` in turn.
    Returns (categories reported, what each request was shown)."""
    found, shown = [], []

    def ask(table_text, customer_lines):
        shown.append(list(customer_lines))
        return answers.pop(0) if answers else ""

    async def run():
        finder = CategoryFinder(table, found.append, LOG, ask=ask)
        for line in lines:
            finder.heard(line)
            await asyncio.sleep(0.05)
        if finder._running:
            await finder._running
        return finder

    return asyncio.run(run()), found, shown


def test_it_looks_after_each_line_until_it_finds_one_then_stops():
    finder, found, shown = run_finder(
        ["Hi", "My dog got a cut at grooming", "Yes", "Thanks"], ["", "Pet got a cut"],
    )
    assert found == ["Pet got a cut"]
    assert shown == [["Hi"], ["Hi", "My dog got a cut at grooming"]]
    assert finder.found == "Pet got a cut" and finder.active is False


def test_it_gives_up_after_a_few_tries():
    finder, found, shown = run_finder([f"line {n}" for n in range(MAX_ATTEMPTS + 3)], [])
    assert found == [] and len(shown) == MAX_ATTEMPTS


def test_without_a_table_it_never_asks():
    finder, found, shown = run_finder(["My dog got cut"], ["X"], table="no table here")
    assert shown == [] and found == []


def test_lines_heard_while_a_request_is_out_are_looked_at_together_after_it():
    release = threading.Event()
    shown, found = [], []

    def ask(table_text, customer_lines):
        shown.append(list(customer_lines))
        if len(shown) == 1:
            release.wait(5)
            return ""
        return "Found"

    async def run():
        finder = CategoryFinder("RESOLUTION LOOKUP TABLE", found.append, LOG, ask=ask)
        finder.heard("one")
        await asyncio.sleep(0.05)
        finder.heard("two")
        finder.heard("three")
        release.set()
        await finder._running

    asyncio.run(run())
    assert shown == [["one"], ["one", "two", "three"]]
    assert found == ["Found"]


def test_a_failed_request_does_not_stop_the_call():
    def ask(table_text, customer_lines):
        raise RuntimeError("429 Too Many Requests")

    async def run():
        finder = CategoryFinder("RESOLUTION LOOKUP TABLE", lambda c: None, LOG, ask=ask)
        finder.heard("My dog got cut")
        await finder._running
        return finder

    assert asyncio.run(run()).found == ""


def test_lines_given_with_look_off_are_remembered_but_not_sent():
    asked = []
    finder = CategoryFinder("RESOLUTION LOOKUP TABLE", lambda c: None, LOG, ask=lambda t, l: asked.append(l) or "")
    finder.heard("Yes, it's a good time", look=False)
    assert asked == [] and finder._lines == ["Yes, it's a good time"]


def test_the_request_uses_the_everyday_model_of_the_chosen_provider(monkeypatch):
    sent = {}

    class Completions:
        def create(self, **kwargs):
            sent.update(kwargs)
            message = type("M", (), {"content": "Rash or allergy after grooming"})
            return type("R", (), {"choices": [type("C", (), {"message": message})]})

    client = type("Client", (), {"chat": type("Chat", (), {"completions": Completions()})()})()
    monkeypatch.setattr(stage_category.llm_provider, "chat_client", lambda *a, **k: client)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("GEMINI_LLM_MODEL", raising=False)
    assert stage_category._ask("TABLE", ["My dog has a rash"]) == "Rash or allergy after grooming"
    assert sent["model"] == stage_category.llm_provider.resolve_model("gpt-4o-mini")
    assert sent["model"].startswith("gemini")
