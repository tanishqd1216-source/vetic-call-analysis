"""What the agent promises on a call is written down (commitments.py).

The sentences are the ones the agents' instructions tell them to say, and the
ones heard on the calls of 1 to 9 December 2026.
"""
import datetime
import os
import sys

import pytest

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, AGENT_DIR)

from booking import Slot  # noqa: E402
from commitments import CommitmentLog, call_timezone, resolve_day, resolve_due  # noqa: E402

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
# A Friday afternoon.
NOW = datetime.datetime(2026, 12, 11, 15, 0, tzinfo=IST)
TODAY = NOW.date()


def log(now=NOW):
    return CommitmentLog(now=lambda: now)


# ── Days and times ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("day, expected", [
    ("today", datetime.date(2026, 12, 11)),
    ("tomorrow", datetime.date(2026, 12, 12)),
    ("the day after tomorrow", datetime.date(2026, 12, 13)),
    ("Saturday", datetime.date(2026, 12, 12)),
    ("next Monday", datetime.date(2026, 12, 14)),
    ("Friday", datetime.date(2026, 12, 11)),            # a weekday can be today
    ("15 December", datetime.date(2026, 12, 15)),
    ("Tuesday, 15 December", datetime.date(2026, 12, 15)),
    ("3 January", datetime.date(2027, 1, 3)),            # already past this year
    ("15/12", datetime.date(2026, 12, 15)),              # day first
    ("15/12/2026", datetime.date(2026, 12, 15)),
    ("2026-12-15", datetime.date(2026, 12, 15)),
])
def test_a_day_becomes_a_date(day, expected):
    assert resolve_day(day, TODAY) == expected


@pytest.mark.parametrize("day", ["", "soon", "31 February", "sometime"])
def test_a_day_that_is_not_one_day_is_no_date(day):
    assert resolve_day(day, TODAY) is None


def test_a_time_on_a_day_becomes_a_moment():
    assert resolve_due("tomorrow", "6 PM", NOW) == datetime.datetime(2026, 12, 12, 18, 0, tzinfo=IST)
    assert resolve_due("15 December", "10:30 AM", NOW) == datetime.datetime(2026, 12, 15, 10, 30, tzinfo=IST)
    assert resolve_due("tomorrow", "12 PM", NOW).hour == 12
    assert resolve_due("tomorrow", "12 AM", NOW).hour == 0


def test_a_time_with_no_day_is_the_next_time_the_clock_shows_it():
    assert resolve_due("", "6 PM", NOW) == datetime.datetime(2026, 12, 11, 18, 0, tzinfo=IST)
    assert resolve_due("", "10 AM", NOW) == datetime.datetime(2026, 12, 12, 10, 0, tzinfo=IST)
    # No AM or PM: whichever half of the day comes next.
    assert resolve_due("", "at 6", NOW) == datetime.datetime(2026, 12, 11, 18, 0, tzinfo=IST)


def test_a_weekday_whose_time_has_passed_today_is_next_week():
    assert resolve_due("Friday", "10 AM", NOW) == datetime.datetime(2026, 12, 18, 10, 0, tzinfo=IST)
    assert resolve_due("Friday", "6 PM", NOW) == datetime.datetime(2026, 12, 11, 18, 0, tzinfo=IST)


def test_without_one_clock_time_there_is_no_moment():
    assert resolve_due("tomorrow", "morning", NOW) is None
    assert resolve_due("tomorrow", "6 AM to 9 PM", NOW) is None
    assert resolve_due("sometime", "6 PM", NOW) is None


def test_the_call_time_zone_defaults_to_india(monkeypatch):
    monkeypatch.delenv("CALL_TIMEZONE", raising=False)
    offset = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=call_timezone()).utcoffset()
    assert offset == datetime.timedelta(hours=5, minutes=30)
    monkeypatch.setenv("CALL_TIMEZONE", "UTC")
    assert datetime.datetime(2026, 12, 11, 12, 0, tzinfo=call_timezone()).utcoffset() == datetime.timedelta(0)


# ── Appointments ──────────────────────────────────────────────────────────────

def test_a_tool_booking_is_a_promise_with_a_due_moment():
    made = log().booked("clinic visit", Slot("tomorrow", "6 PM", relative=True))
    assert len(made) == 1
    assert made[0].payload() == {
        "key": "appointment:clinic visit",
        "kind": "appointment",
        "what": "clinic visit",
        "assignee": "clinic",
        "dueAt": "2026-12-12T18:00+05:30",
        "dueText": "6 PM tomorrow",
        "said": "",
        "source": "tool",
    }


def test_the_spoken_confirmation_of_a_tool_booking_is_not_a_second_promise():
    calls = log()
    calls.booked("clinic visit", Slot("tomorrow", "6 PM", relative=True))
    assert calls.agent_spoke(
        "Your appointment has been confirmed for 6 PM tomorrow. Is that all you were looking for "
        "or is there anything I can help you with?"
    ) == []
    assert calls.agent_spoke("Your clinic appointment has been booked.") == []
    assert len(calls.all) == 1


def test_booking_the_same_appointment_again_moves_it():
    calls = log()
    calls.booked("clinic visit", Slot("tomorrow", "6 PM", relative=True))
    moved = calls.booked("clinic visit", Slot("tomorrow", "5 PM", relative=True))
    assert [c.due_at for c in moved] == ["2026-12-12T17:00+05:30"]
    assert len(calls.all) == 1 and calls.all[0].due_text == "5 PM tomorrow"
    # Booking exactly the same thing twice is nothing new.
    assert calls.booked("clinic visit", Slot("tomorrow", "5 PM", relative=True)) == []
    # Another kind of appointment is a second promise.
    assert len(calls.booked("video consultation", Slot("Saturday", "11 AM"))) == 1
    assert len(calls.all) == 2


def test_an_appointment_said_to_be_booked_without_the_tool_is_still_written_down():
    """Calls before the booking tool, and any reply that skips it: the
    sentence is then the only trace of the appointment."""
    made = log().agent_spoke("Your clinic appointment has been confirmed for 10 AM tomorrow.")
    assert len(made) == 1
    assert (made[0].kind, made[0].source, made[0].assignee) == ("appointment", "speech", "clinic")
    assert made[0].what == "clinic appointment"
    assert log().agent_spoke("Your online appointment has been added.")[0].what == "online appointment"
    assert log().agent_spoke("Your appointment has been confirmed for 6 PM tomorrow.")[0].what == "appointment"
    assert made[0].due_at == "2026-12-12T10:00+05:30" and made[0].due_text == "10 AM tomorrow"
    assert made[0].said == "Your clinic appointment has been confirmed for 10 AM tomorrow."


def test_an_appointment_said_with_no_clock_time_has_no_due_moment():
    """Live call of 2026-12-01: "booked for tomorrow morning"."""
    made = log().agent_spoke("Your clinic appointment has been booked for tomorrow morning.")
    assert len(made) == 1 and made[0].due_at == "" and made[0].due_text == "tomorrow"
    # A window is not a time either.
    made = log().agent_spoke("Your appointment has been confirmed for between 6 and 9 PM tomorrow.")
    assert len(made) == 1 and made[0].due_at == "" and made[0].due_text == "tomorrow"


def test_a_time_the_tool_did_not_book_is_a_separate_promise():
    calls = log()
    calls.booked("clinic visit", Slot("tomorrow", "6 PM", relative=True))
    made = calls.agent_spoke("Your appointment has been confirmed for 9 PM tomorrow.")
    assert len(made) == 1 and made[0].source == "speech" and made[0].due_text == "9 PM tomorrow"


@pytest.mark.parametrize("line", [
    "Nothing has been booked yet.",
    "Your appointment has not been booked.",
    "Would 6 PM tomorrow work for you?",
    "I can certainly assist you with booking a grooming appointment for Bruno.",
    "Your last appointment was a grooming session on November 20, 2026. Is that right?",
])
def test_talk_about_appointments_that_books_nothing(line):
    assert log().agent_spoke(line) == []


# ── Callbacks ─────────────────────────────────────────────────────────────────

def test_a_callback_at_a_time_is_due_at_that_time():
    made = log().agent_spoke("I understand. Just to confirm, I will call you back at 6 PM.")
    assert len(made) == 1
    assert (made[0].kind, made[0].assignee, made[0].key) == ("callback", "agent", "callback")
    assert made[0].due_at == "2026-12-11T18:00+05:30" and made[0].due_text == "6 PM"


def test_a_callback_time_that_has_passed_today_means_tomorrow():
    made = log().agent_spoke("I'll call you back at 11 AM.")
    assert made[0].due_at == "2026-12-12T11:00+05:30"
    made = log().agent_spoke("I will call you back tomorrow at 4:30 PM.")
    assert made[0].due_at == "2026-12-12T16:30+05:30" and made[0].due_text == "4:30 PM tomorrow"


def test_the_goodbye_after_silence_is_a_callback_with_no_time():
    """Live call of 2026-12-09."""
    made = log().agent_spoke(
        "I'm sorry, I did not hear anything from you, Rahul. I will call you back after some time. Thank you, Goodbye."
    )
    assert len(made) == 1
    assert made[0].kind == "callback" and made[0].due_at == "" and made[0].said == "I will call you back after some time."
    made = log().agent_spoke("I'm sorry, I did not hear anything from you. We will try again later. Goodbye.")
    assert [c.kind for c in made] == ["callback"]


def test_a_callback_by_someone_else_names_them():
    made = log().agent_spoke("The clinic manager will call you tomorrow at 11 AM.")
    assert (made[0].kind, made[0].assignee, made[0].due_at) == ("callback", "clinic manager", "2026-12-12T11:00+05:30")


def test_a_new_callback_time_replaces_the_old_one():
    calls = log()
    calls.agent_spoke("I will call you back at 6 PM.")
    calls.agent_spoke("Just to confirm, I will call you back at 7 PM.")
    assert [c.due_text for c in calls.all] == ["7 PM"]


@pytest.mark.parametrize("line", [
    "Would you like me to call you back at a specific time today, or tomorrow?",
    "I'm sorry, I did not hear anything from you. Please feel free to call us back. Thank you, Goodbye.",
    "Please call back when you are ready. Goodbye.",
    "I can call you back later if you prefer.",
    "I will not call you again about this.",
    # Said at the end of every outbound call, whatever happened on it.
    "Thank you, Rahul. Take care, and we'll be in touch shortly. Goodbye.",
])
def test_lines_that_promise_no_callback(line):
    assert log().agent_spoke(line) == []


# ── Work handed to a team ─────────────────────────────────────────────────────

@pytest.mark.parametrize("line, assignee", [
    ("I am flagging this immediately with our clinical Medex team for an urgent review.", "clinical medex team"),
    ("I am raising an escalation ticket with the clinic team.", "clinic team"),
    ("The clinic manager will follow up with you directly.", "clinic manager"),
    ("Our finance team will review the invoice and follow up shortly.", "finance team"),
    ("I will raise an escalation ticket to the tech team to confirm your remaining sessions.", "tech team"),
    ("I am escalating this to our team right away.", "team"),
    ("I will add your number to the do-not-disturb list.", "team"),
])
def test_an_escalation_is_a_follow_up_for_the_team_named(line, assignee):
    made = log().agent_spoke(line)
    assert len(made) == 1
    assert (made[0].kind, made[0].assignee, made[0].due_at, made[0].said) == ("follow_up", assignee, "", line)


def test_two_teams_are_two_follow_ups_and_the_same_team_twice_is_one():
    calls = log()
    calls.agent_spoke("I am raising an escalation ticket with the clinic team. "
                      "Our finance team will review the invoice and follow up shortly.")
    calls.agent_spoke("As I said, I am escalating this to the clinic team.")
    assert sorted(c.assignee for c in calls.all) == ["clinic team", "finance team"]


@pytest.mark.parametrize("line", [
    "I will not escalate this without your say.",
    "I cannot raise a ticket for that.",
    "Would you like me to escalate this to the clinic team?",
    "I can escalate this to the clinic team if you would like.",
    "I understand that must have been upsetting, and I am very sorry that Bruno experienced this.",
    "I would like to offer a free OPD clinic consultation with a senior vet doctor.",
])
def test_lines_that_hand_nothing_to_a_team(line):
    assert log().agent_spoke(line) == []


def test_an_offer_that_ends_in_a_question_waits_for_the_answer():
    """Live call of 2026-12-05: the agent offered an escalation the caller did
    not want."""
    calls = log()
    offer = ("I am not in a position to confirm the exact hours right now, so I will escalate this to the "
             "clinic team for you. Is that what you would like me to do?")
    assert calls.agent_spoke(offer) == []
    assert calls.caller_spoke("Uh, no, that's not what I was looking for. Actually, I wanted to do a grooming.") == []
    assert calls.all == []

    assert calls.agent_spoke(offer) == []
    assert calls.caller_spoke("Hmm") == []                      # a murmur is not an answer
    made = calls.caller_spoke("Yes, please do that.")
    assert [(c.kind, c.assignee) for c in made] == [("follow_up", "clinic team")]


@pytest.mark.parametrize("answer, promised", [
    ("That's okay.", True),
    ("Yeah, that's it.", True),
    ("No, that's okay.", True),
    ("No.", False),
    ("No, I would rather have a refund.", False),
    ("I don't want that.", False),
])
def test_the_answer_decides_whether_the_offer_becomes_a_promise(answer, promised):
    calls = log()
    calls.agent_spoke("I am raising an escalation ticket with the clinic team. "
                      "Is that okay for you, or would you prefer a different resolution?")
    assert bool(calls.caller_spoke(answer)) is promised


def test_the_closing_question_does_not_hold_a_promise_back():
    made = log().agent_spoke(
        "I am raising an escalation ticket with the clinic team. "
        "Is that all you were looking for or is there anything I can help you with?"
    )
    assert len(made) == 1


def test_a_caller_line_with_nothing_waiting_changes_nothing():
    calls = log()
    assert calls.caller_spoke("Yes, that works.") == []
    assert calls.all == []
