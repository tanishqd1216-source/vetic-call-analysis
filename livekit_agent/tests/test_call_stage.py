"""What report_dashboard_state answers (call_stage.py)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from call_stage import ASK_FOR_CATEGORY, NOTED, THEN_WAIT, StageReports, needs_reply, told_to_wait  # noqa: E402


def test_the_usual_order_is_just_noted():
    stage = StageReports()
    assert stage.answer("Listening") == NOTED
    assert stage.answer("Resolution Lookup", "Pet got a cut or injury during grooming session") == NOTED
    assert stage.answer("Offering Resolution") == NOTED
    assert stage.answer("Wrapping Up") == NOTED
    assert stage.category == "Pet got a cut or injury during grooming session"


def test_a_call_that_skipped_the_lookup_report_is_asked_for_its_category():
    """The live outbound call of 2026-12-05: Listening, then straight to
    Offering Resolution with no category."""
    stage = StageReports()
    assert stage.answer("Listening") == NOTED
    answer = stage.answer("Offering Resolution")
    assert answer == ASK_FOR_CATEGORY
    assert "category" in answer and "Say nothing to the customer" in answer
    assert stage.answer("Offering Resolution", "Pet got a cut or injury during grooming session") == NOTED
    assert stage.answer("Wrapping Up") == NOTED


def test_it_asks_only_once():
    stage = StageReports()
    assert stage.answer("Offering Resolution") == ASK_FOR_CATEGORY
    assert stage.answer("Offering Resolution") == NOTED
    assert stage.answer("Wrapping Up") == NOTED
    assert stage.category == ""


def test_it_does_not_ask_before_the_category_could_be_known():
    stage = StageReports()
    assert stage.answer("Introduction") == NOTED
    assert stage.answer("Listening") == NOTED
    assert stage.answer("Resolution Lookup") == NOTED


def test_a_category_given_with_any_report_counts():
    stage = StageReports()
    assert stage.answer("Listening", "Grooming") == NOTED
    assert stage.answer("Offering Resolution") == NOTED


def test_the_stage_name_is_read_loosely_and_a_blank_category_is_no_category():
    stage = StageReports()
    assert stage.answer("  wrapping up ", "   ") == ASK_FOR_CATEGORY


def test_a_noted_report_after_the_agent_has_spoken_needs_no_reply():
    """The live outbound call of 2026-12-05: "could you share what happened?",
    a Listening report, and then the model, sent round again, offered a
    resolution before the customer had said anything."""
    assert needs_reply(NOTED, already_spoke=True) is False


def test_a_report_made_before_any_words_still_needs_a_reply():
    # The model reported first and has yet to say anything: it must carry on,
    # or the customer would get silence.
    assert needs_reply(NOTED, already_spoke=False) is True


def test_a_request_for_the_category_always_needs_a_reply():
    stage = StageReports()
    answer = stage.answer("Offering Resolution", already_spoke=True)
    assert answer == ASK_FOR_CATEGORY + THEN_WAIT
    assert "say nothing more and wait for the customer" in answer
    assert needs_reply(answer, already_spoke=True) is True
    assert needs_reply(ASK_FOR_CATEGORY, already_spoke=False) is True


def test_only_a_request_made_after_words_tells_the_agent_to_wait():
    assert told_to_wait(StageReports().answer("Offering Resolution", already_spoke=True)) is True
    assert told_to_wait(StageReports().answer("Offering Resolution")) is False
    assert told_to_wait(NOTED) is False
