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


# ── Stages worked out in code (StageTracker) ─────────────────────────────────

from call_stage import StageTracker  # noqa: E402

CUT = "Pet got a cut or injury during grooming session"


def test_an_outbound_call_moves_through_every_stage():
    """The order of the live outbound call of 2026-12-05 (web-call-cff7349b)."""
    stage = StageTracker()
    assert stage.agent_said("Good morning, am I speaking with Kavita?") is False
    assert stage.agent_said("How is Bruno doing today?") is False
    assert stage.phase == "Introduction"
    assert stage.agent_said("The reason I'm reaching out is your recent grooming visit. Could you share what happened?")
    assert stage.phase == "Listening"
    # The agent acknowledges before the category is known: it stays Listening.
    assert stage.agent_said("I understand, that must have been upsetting.") is False
    assert stage.category_found(CUT) is True
    assert stage.phase == "Resolution Lookup"
    assert stage.agent_said(
        "I am so sorry. I would like to offer a free OPD with a senior vet. Is that okay for you?"
    ) is True
    assert stage.phase == "Offering Resolution"
    assert stage.resolution == "I would like to offer a free OPD with a senior vet."
    assert stage.booked() is True
    assert stage.phase == "Wrapping Up"
    assert stage.agent_said("Is there anything else I can help you with?") is False


def test_an_inbound_call_listens_once_the_caller_is_identified():
    stage = StageTracker()
    # The concern comes first, but nothing moves until the lookup finds them.
    assert stage.category_found(CUT) is True
    assert stage.phase == "Introduction"
    assert stage.agent_said("Can you please confirm your name and mobile number?") is False
    assert stage.identified() is True and stage.phase == "Listening"
    # The read-back of the account is not the acknowledgment, even with an appointment in it
    # (the live inbound call of 2026-12-05 15:59).
    assert stage.agent_said(
        "I have your account here under Rahul Sharma with your pet, Bruno, and I see your last "
        "appointment was a grooming session on 20 November. Is that correct?"
    ) is False
    assert stage.phase == "Listening"
    assert stage.agent_said("I understand how upsetting that must have been.") is True
    assert stage.phase == "Resolution Lookup"


def test_an_acknowledgment_and_offer_in_one_line_go_straight_to_offering():
    stage = StageTracker()
    stage.identified()
    stage.category_found("Rash or allergy after grooming")
    assert stage.agent_said("That must be worrying. I can book a free clinic visit for Bruno.") is True
    assert stage.phase == "Offering Resolution"


def test_stages_never_go_back_and_a_category_is_kept():
    stage = StageTracker()
    stage.identified()
    stage.agent_said("Is there anything else I can help you with?")
    assert stage.phase == "Wrapping Up"
    assert stage.identified() is False and stage.booked() is False
    assert stage.agent_said("Could you share what happened?") is False
    assert stage.phase == "Wrapping Up"
    stage.category_found(CUT)
    assert stage.category_found("Other") is False and stage.category == CUT


def test_a_booking_before_the_customer_is_heard_does_not_wrap_up():
    stage = StageTracker()
    assert stage.booked() is False and stage.phase == "Introduction"


def test_a_long_offer_is_cut_for_the_calling_page():
    stage = StageTracker()
    stage.identified()
    stage.category_found(CUT)
    stage.agent_said("I am raising an escalation ticket " + "about this " * 40 + ".")
    assert stage.phase == "Offering Resolution"
    assert len(stage.resolution) <= 200 and stage.resolution.endswith("…")
