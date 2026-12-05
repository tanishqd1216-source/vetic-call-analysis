"""The booking check: one specific time on one specific day, or nothing is booked."""

import pytest

from booking import BookingDesk, check_slot


# ── What counts as one specific time ──────────────────────────────────────────

@pytest.mark.parametrize("day, time, spoken", [
    ("tomorrow", "6 PM", "6 PM tomorrow"),
    ("Tomorrow", "6pm", "6 PM tomorrow"),
    ("tomorrow", "6 p.m.", "6 PM tomorrow"),
    ("tomorrow", "10:30 AM", "10:30 AM tomorrow"),
    ("tomorrow", "10.30 am", "10:30 AM tomorrow"),
    ("today", "18:30", "6:30 PM today"),
    ("today", "18", "6 PM today"),
    ("day after tomorrow", "9 AM", "9 AM the day after tomorrow"),
    ("Saturday", "11 AM", "11 AM on Saturday"),
    ("next sat", "11 AM", "11 AM on next Saturday"),
    ("12 December", "4 PM", "4 PM on 12 December"),
    ("Dec 12th", "4 PM", "4 PM on 12 December"),
    ("Saturday 12th of December", "4 PM", "4 PM on Saturday, 12 December"),
    ("12/12/2026", "4 PM", "4 PM on 12/12/2026"),
    ("tomorrow", "six PM", "6 PM tomorrow"),
    ("tomorrow", "six in the evening", "6 PM tomorrow"),
    ("tomorrow", "ten in the morning", "10 AM tomorrow"),
    ("tomorrow", "half past six in the evening", "6:30 PM tomorrow"),
    ("tomorrow", "six thirty PM", "6:30 PM tomorrow"),
    ("tomorrow", "quarter to seven PM", "6:45 PM tomorrow"),
    ("tomorrow", "6 o'clock in the evening", "6 PM tomorrow"),
    ("tomorrow", "at 6 PM sharp", "6 PM tomorrow"),
    ("tomorrow", "noon", "12 PM tomorrow"),
    ("tomorrow", "12 noon", "12 PM tomorrow"),
    ("tomorrow", "12:30", "12:30 PM tomorrow"),
    # The day given with the time, not on its own.
    ("", "6 PM tomorrow", "6 PM tomorrow"),
    ("", "Saturday at 11 AM", "11 AM on Saturday"),
    ("", "4 PM on 12 December", "4 PM on 12 December"),
    ("tomorrow", "tomorrow at 6 PM", "6 PM tomorrow"),
    ("today", "10 this morning", "10 AM today"),
])
def test_one_specific_time_is_accepted(day, time, spoken):
    check = check_slot(day, time)
    assert check.ok, check
    assert check.slot.spoken == spoken


@pytest.mark.parametrize("day, time, problem, suggestion", [
    # Windows: the product rule this exists for.
    ("tomorrow", "between 6 and 9 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "6 to 9 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "6-9 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "6 PM to 9 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "anywhere between 6 and 9 PM", "window", "6 PM tomorrow"),
    ("Saturday", "10 or 11 AM", "window", "10 AM on Saturday"),
    ("tomorrow", "around five or six", "window", ""),
    ("tomorrow", "around 6 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "after 6 PM", "window", "6 PM tomorrow"),
    ("tomorrow", "before 11 AM", "window", "11 AM tomorrow"),
    ("tomorrow", "6ish", "window", ""),
    ("tomorrow", "any time", "unclear_time", ""),
    # Parts of the day.
    ("tomorrow", "morning", "part_of_day", "10 AM tomorrow"),
    ("", "tomorrow morning", "part_of_day", "10 AM tomorrow"),
    ("tomorrow", "in the evening", "part_of_day", "6 PM tomorrow"),
    ("Saturday", "afternoon", "part_of_day", "3 PM on Saturday"),
    ("today", "tonight", "part_of_day", "8 PM today"),
    # A clock time that could be either half of the day.
    ("tomorrow", "6", "am_or_pm", ""),
    ("tomorrow", "10:30", "am_or_pm", ""),
    # Nothing usable.
    ("tomorrow", "", "no_time", ""),
    ("tomorrow", "whenever suits the doctor", "unclear_time", ""),
    ("tomorrow", "25 PM", "unclear_time", ""),
    ("tomorrow", "6:75 PM", "unclear_time", ""),
])
def test_anything_else_is_refused(day, time, problem, suggestion):
    check = check_slot(day, time)
    assert not check.ok and check.slot is None
    assert (check.problem, check.suggestion) == (problem, suggestion)


@pytest.mark.parametrize("day, problem", [
    ("", "no_day"),
    ("this week", "unclear_day"),
    ("next week sometime", "unclear_day"),
    ("the weekend", "unclear_day"),
    ("Monday or Tuesday", "unclear_day"),
    ("tomorrow or the day after", "unclear_day"),
    ("soon", "unclear_day"),
])
def test_a_time_needs_one_day(day, problem):
    check = check_slot(day, "6 PM")
    assert not check.ok and check.problem == problem


def test_the_numbers_in_a_date_are_not_read_as_times():
    assert check_slot("", "12 December at 4 PM").slot.spoken == "4 PM on 12 December"
    assert check_slot("", "12/12 at 4 PM").slot.spoken == "4 PM on 12/12"


# ── One call's bookings ───────────────────────────────────────────────────────

def test_a_specific_time_is_booked_and_the_agent_is_told_what_to_say():
    desk = BookingDesk()
    booked, message = desk.request("clinic visit", "tomorrow", "6 PM")
    assert booked is True
    assert message.startswith("BOOKED: clinic visit, 6 PM tomorrow.")
    assert "confirmed for 6 PM tomorrow" in message
    assert desk.booked.spoken == "6 PM tomorrow" and desk.appointment_type == "clinic visit"
    assert desk.pending is False


def test_a_window_is_not_booked_and_the_agent_is_told_what_to_propose():
    desk = BookingDesk()
    booked, message = desk.request("clinic visit", "tomorrow", "between 6 and 9 PM")
    assert booked is False
    assert message.startswith('NOT BOOKED: "between 6 and 9 PM" is a window')
    assert 'Would 6 PM tomorrow work for you?' in message
    assert "do not tell the caller" in message
    assert desk.booked is None and desk.pending is True


def test_every_refusal_says_nothing_is_booked():
    for day, time in [("tomorrow", "morning"), ("tomorrow", "6"), ("tomorrow", ""), ("", "6 PM"),
                      ("this week", "6 PM"), ("tomorrow", "whenever")]:
        booked, message = BookingDesk().request("clinic visit", day, time)
        assert booked is False
        assert message.startswith("NOT BOOKED:") and "Nothing is booked" in message


def test_an_appointment_with_no_label_is_still_booked():
    desk = BookingDesk()
    assert desk.request("  ", "tomorrow", "6 PM")[0] is True
    assert desk.appointment_type == "appointment"


# ── Ending the call ───────────────────────────────────────────────────────────

def test_a_call_with_no_booking_ends_freely():
    desk = BookingDesk()
    desk.caller_spoke()
    assert desk.end_call_blocker() is None


def test_the_call_cannot_end_in_the_turn_the_booking_was_made():
    """The agent booked and tried to hang up at once: the caller would never
    hear the confirmation or the closing question."""
    desk = BookingDesk()
    desk.caller_spoke()
    desk.request("clinic visit", "tomorrow", "6 PM")
    blocker = desk.end_call_blocker()
    assert blocker.startswith("NOT ENDED:") and "6 PM tomorrow" in blocker
    assert desk.end_call_blocker() is not None      # still the same turn
    desk.caller_spoke()                             # they heard it and answered
    assert desk.end_call_blocker() is None


def test_the_call_cannot_end_while_a_booking_is_half_done():
    """The caller offered a window, the agent proposed a time, the caller said
    yes, and the agent hung up instead of booking (seen on a test conversation)."""
    desk = BookingDesk()
    desk.caller_spoke()
    desk.request("clinic visit", "tomorrow", "between 6 and 9 PM")   # refused; the agent proposes 6 PM
    desk.caller_spoke()                                              # "Yes, that works."
    blocker = desk.end_call_blocker()
    assert blocker.startswith("NOT ENDED:") and "book_appointment" in blocker
    assert desk.end_call_blocker() is not None                       # same turn: still refused

    desk.request("clinic visit", "tomorrow", "6 PM")                 # the agent books it
    assert desk.pending is False
    assert desk.end_call_blocker() is not None                       # booked this turn: tell them first
    desk.caller_spoke()
    assert desk.end_call_blocker() is None


def test_a_caller_who_gives_up_on_the_booking_is_not_trapped():
    desk = BookingDesk()
    desk.caller_spoke()
    desk.request("clinic visit", "tomorrow", "morning")              # refused
    desk.caller_spoke()                                              # "Forget it, I have to go."
    assert desk.end_call_blocker() is not None                       # the agent says nothing is booked
    desk.caller_spoke()                                              # "Bye."
    assert desk.end_call_blocker() is None


def test_a_booking_can_be_changed():
    desk = BookingDesk()
    desk.caller_spoke()
    desk.request("clinic visit", "tomorrow", "6 PM")
    desk.caller_spoke()
    booked, message = desk.request("clinic visit", "tomorrow", "7 PM")
    assert booked is True and desk.booked.spoken == "7 PM tomorrow"
    assert desk.end_call_blocker() is not None
    desk.caller_spoke()
    assert desk.end_call_blocker() is None


# ── The caller has to have said the time, or agreed to it ────────────────────

from booking import times_said  # noqa: E402


@pytest.mark.parametrize("speech, times", [
    ("Yes, sure, 6 PM, that will do.", [(6, 0, "PM")]),
    ("Can I come at six tomorrow?", [(6, 0, "")]),
    ("Half past ten in the morning works.", [(10, 30, "AM")]),
    ("Seven o'clock is fine.", [(7, 0, "")]),
    ("18:30 would be best.", [(6, 30, "PM")]),
    ("Book anytime between 6 AM to 9 PM.", [(6, 0, "AM"), (9, 0, "PM")]),
    ("Would 6 PM tomorrow work for you?", [(6, 0, "PM")]),
    # Numbers that are not times.
    ("I have two dogs and one cat.", []),
    ("My number is 9876543210.", []),
    ("His last grooming was on 20 November 2026.", []),
    ("Yes, that works.", []),
    ("", []),
])
def test_the_times_in_a_sentence(speech, times):
    assert times_said(speech) == times


def heard(desk, *lines):
    """Plays lines of a call to the desk: ("caller", text) or ("agent", text)."""
    for who, text in lines:
        desk.caller_spoke(text) if who == "caller" else desk.agent_spoke(text)


def test_a_time_the_agent_picked_out_of_a_window_is_not_booked():
    """The live call of 2026-12-05: the agent offered 10 AM, the caller said
    "anytime between 6 AM to 9 PM", and the agent booked 6 PM unasked."""
    desk = BookingDesk()
    heard(desk,
          ("caller", "Book me for tomorrow morning"),
          ("agent", "I cannot book for a window or a part of the day. Would 10 AM tomorrow work for you?"),
          ("caller", "Book anytime between 6 AM to 9 PM."))

    booked, message = desk.request("grooming", "tomorrow", "6 PM")
    assert booked is False and desk.booked is None and desk.pending is True
    assert message.startswith("NOT BOOKED: the caller has not said 6 PM and has not agreed to it.")
    assert 'Ask them "Would 6 PM tomorrow work for you?"' in message
    assert "do not tell the caller that anything is" in message
    assert desk.end_call_blocker() is not None      # and the call cannot end on that

    heard(desk, ("agent", "Would 6 PM tomorrow work for you?"), ("caller", "Yes, that works."))
    booked, message = desk.request("grooming", "tomorrow", "6 PM")
    assert booked is True and message.startswith("BOOKED: grooming, 6 PM tomorrow.")


def test_a_time_the_caller_said_is_booked_straight_away():
    desk = BookingDesk()
    heard(desk, ("agent", "What time works best for you?"), ("caller", "Tomorrow at 10 AM please."))
    assert desk.request("clinic visit", "tomorrow", "10 AM")[0] is True


def test_a_time_said_without_am_or_pm_matches_the_half_of_the_day_the_agent_books():
    desk = BookingDesk()
    heard(desk, ("caller", "Can I come at six tomorrow?"))
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is True


def test_a_time_the_agent_offered_and_the_caller_accepted_is_booked():
    """Also when the transcriber mangles the reply ("10 mm was for me")."""
    desk = BookingDesk()
    heard(desk,
          ("caller", "Anytime tomorrow morning works."),
          ("agent", "Would 10 AM tomorrow work for you?"),
          ("caller", "Uh yeah, 10 mm was for me."))
    assert desk.request("clinic visit", "tomorrow", "10 AM")[0] is True


def test_an_offer_is_not_agreed_to_until_the_caller_has_answered():
    desk = BookingDesk()
    heard(desk, ("caller", "Anytime tomorrow evening works for me."))
    assert desk.request("clinic visit", "tomorrow", "evening")[0] is False   # the tool suggests 6 PM
    # The agent tries to book its own suggestion in the same turn, before asking.
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is False
    heard(desk, ("caller", "Yes sure."))
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is True


def test_a_caller_who_turns_the_offer_down_is_asked_again_not_booked():
    desk = BookingDesk()
    heard(desk,
          ("caller", "Sometime tomorrow evening."),
          ("agent", "Would 6 PM tomorrow work for you?"),
          ("caller", "No, that is too early for me."))
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is False


def test_a_caller_who_names_another_time_gets_that_time():
    desk = BookingDesk()
    heard(desk,
          ("caller", "Sometime tomorrow evening."),
          ("agent", "Would 6 PM tomorrow work for you?"),
          ("caller", "No, make it 7:30 PM."))
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is False
    assert desk.request("clinic visit", "tomorrow", "7:30 PM")[0] is True


def test_a_loose_time_from_the_caller_is_not_a_time_they_chose():
    desk = BookingDesk()
    heard(desk, ("caller", "Around 6 PM tomorrow I guess."))
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is False


def test_without_the_callers_words_the_agreement_check_is_not_applied():
    """A runtime that only counts turns still gets the first check."""
    desk = BookingDesk()
    desk.caller_spoke()
    assert desk.request("clinic visit", "tomorrow", "6 PM")[0] is True
