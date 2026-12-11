"""What the agent promised on a call, written down.

Reading the 18 reviewed calls on the dashboard (2026-12-11): 13 were marked
resolved, and 12 of those rested on the agent saying "your appointment has
been confirmed". None of the 12 appointments was kept anywhere once the call
ended. One more call ended with "I will call you back after some time", and
nothing was going to place that call. A call could pass every rule and still
leave the customer with a promise nobody knew about.

So each promise becomes a record the dashboard keeps (see record() in
agent_runtime.py, which sends it as a "commitment" event):

  appointment  booked through book_appointment, or said to be booked without
               the tool (which is then the only trace of it);
  callback     "I will call you back at 6 PM", or the goodbye after silence;
  follow_up    work handed to a team: an escalation, a ticket, a review.

Appointments come from the booking tool, which is exact. The other two are
heard in what the agent says, the way call_stage.py hears the stage, with no
model request. The phrases are the ones the agents' instructions use; a
promise worded another way is missed, and the dashboard lets a person close
one that should not be there. An offer that ends in a question ("I will
escalate this. Is that what you would like?") is a promise only once the
caller has answered without declining.

Not recorded on purpose: the outbound goodbye "we'll be in touch shortly",
said on every outbound call whatever happened on it.

Standard library only, like booking.py, so tests need no voice stack.
"""

from __future__ import annotations

import datetime
import os
import re
from dataclasses import dataclass

from booking import Slot, day_said, one_time_said, times_said

KINDS = ("appointment", "callback", "follow_up")
DEFAULT_TIMEZONE = "Asia/Kolkata"
_SAID_LIMIT = 300

_MONTH_NUMBERS = {
    name: number for number, name in enumerate(
        ("January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"), start=1)
}
_WEEKDAY_NUMBERS = {
    name: number for number, name in enumerate(
        ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))
}

# "I will call you back", "we'll try again later": the agent, or the company, calls.
_WE_CALL_BACK = re.compile(
    r"\b(i|we)(?:'ll| will| shall| am going to| are going to)\b[^.?!]{0,60}?"
    r"\b(call (?:you )?(?:back|again)|try (?:you |calling )?again|ring you back)\b"
)
# "the clinic manager will call you": someone else in the company calls.
_THEY_CALL = re.compile(r"\b(team|manager|doctor|vet|someone|executive)\b[^.?!]{0,40}?\bwill\b[^.?!]{0,30}?\bcall you\b")
_FOLLOW_UP = re.compile(
    r"\b(escalat\w*|rais(?:e|ing) (?:an? )?(?:escalation )?ticket|flagging (?:this|it)|"
    r"will follow up|follow up with you|follows? up shortly|"
    r"will (?:review|verify|clarify|look into|investigate|update and share|get back to you)|"
    r"arrange a re-?groom|do[- ]not[- ]disturb|dnd list)\b"
)
# "Your appointment has been confirmed for 6 PM tomorrow."
_SAYS_BOOKED = re.compile(
    r"\b((?:(?:clinic|online|video|grooming|opd|follow-up|vet) )?"
    r"(?:appointment|consultation|visit|session|slot))\b[^.?!]{0,40}?\b(?:has been|is|is now)\s+"
    r"(?:successfully )?(confirmed|booked|added|scheduled)\b"
)
# The sentence offers or asks; it does not promise.
_OFFERS = re.compile(
    r"\b(would you like|do you want|shall i|should i|can i|may i|i can|we can|i could|we could|"
    r"if you(?:'d| would)? (?:like|prefer|want))\b"
)
# Just before the promise's words, these turn it round: "I will not escalate this".
_NEGATES = re.compile(r"\b(not|cannot|can't|unable to|won't|never)\b")
_NEGATION_REACH = 20
# A question after the promise that leaves the decision with the caller.
_ASKS_CONSENT = re.compile(
    r"\b(is that (?:okay|ok|alright|all right|fine|what you)|would you prefer|would you like|"
    r"shall i|should i|do you want)\b[^.?!]*\?"
)
_DECLINES = re.compile(
    r"\b(not|don'?t|do not|can'?t|cannot|won'?t|another|different|instead|rather|prefer|refund|no need)\b"
)
_ACCEPTS = re.compile(r"\b(yes|yeah|yep|ok|okay|sure|fine|alright|all right|please do|go ahead|works)\b")
_FILLER = re.compile(r"^(?:\W|\b(?:hmm+|hm+|uh+|um+|mm+|ah+|er+)\b)*$")
_TEAMS = re.compile(
    r"\b(clinical medex team|medex team|clinic operations team|clinic and billing team|medical records team|"
    r"grooming team|clinic team|finance team|billing team|tech team|support team|sales team|hr team|"
    r"clinic manager|management|senior vet|[a-z]+ team)\b"
)


def call_timezone() -> datetime.tzinfo:
    """Where the customers are, for turning "6 PM tomorrow" into a moment.
    CALL_TIMEZONE is an IANA name; the default is India."""
    name = os.environ.get("CALL_TIMEZONE", "").strip() or DEFAULT_TIMEZONE
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # no time zone data on this machine
        if name == DEFAULT_TIMEZONE:
            return datetime.timezone(datetime.timedelta(hours=5, minutes=30), "IST")
        return datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("’", "'").lower()).strip()


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", str(text or "").strip()) if s.strip()]


def _clip(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= _SAID_LIMIT else text[: _SAID_LIMIT - 1].rstrip() + "…"


def resolve_day(day: str, today: datetime.date) -> datetime.date | None:
    """The date a day is, as booking.day_said() and Slot.day word it. A weekday
    is its next occurrence, today included; a date with no year is the next
    time that date comes round."""
    text = str(day or "").strip()
    lowered = text.lower()
    if not lowered:
        return None
    if lowered == "today":
        return today
    if lowered == "tomorrow":
        return today + datetime.timedelta(days=1)
    if lowered == "the day after tomorrow":
        return today + datetime.timedelta(days=2)

    match = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", lowered)
    if match:
        return _date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    # Day first, as dates are written in India: 12/12, 12/12/2026, 12-12-26.
    match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", lowered)
    if match:
        year = int(match.group(3)) if match.group(3) else None
        if year is not None and year < 100:
            year += 2000
        return _date(year, int(match.group(2)), int(match.group(1)), today)
    match = re.search(r"\b(\d{1,2}) ([a-z]+)\b", lowered)
    if match and match.group(2).capitalize() in _MONTH_NUMBERS:
        return _date(None, _MONTH_NUMBERS[match.group(2).capitalize()], int(match.group(1)), today)

    weekday = next((n for name, n in _WEEKDAY_NUMBERS.items() if name.lower() in lowered), None)
    if weekday is not None:
        return today + datetime.timedelta(days=(weekday - today.weekday()) % 7)
    return None


def _date(year: int | None, month: int, day: int, today: datetime.date | None = None) -> datetime.date | None:
    try:
        if year is not None:
            return datetime.date(year, month, day)
        found = datetime.date(today.year, month, day)
        return found if found >= today else datetime.date(today.year + 1, month, day)
    except (ValueError, AttributeError):
        return None


def _is_weekday_name(day: str) -> bool:
    return any(name.lower() in str(day or "").lower() for name in _WEEKDAY_NUMBERS) and not re.search(r"\d", str(day))


def _clock(time: tuple[int, int, str]) -> datetime.time:
    hour, minute, meridiem = time
    if meridiem == "PM" and hour != 12:
        hour += 12
    elif meridiem == "AM" and hour == 12:
        hour = 0
    return datetime.time(hour % 24, minute)


def resolve_due(day: str, time: str, now: datetime.datetime) -> datetime.datetime | None:
    """The moment "6 PM" on "tomorrow" is. With no day, the next time the
    clock shows that time; with no AM or PM, whichever half of the day comes
    next. None when there is no single clock time to go on."""
    times = times_said(time)
    if len(times) != 1:
        return None
    hour, minute, meridiem = times[0]
    halves = (meridiem,) if meridiem else ("AM", "PM")
    date = resolve_day(day, now.date()) if day else None
    if day and date is None:
        return None
    candidates = []
    for half in halves:
        clock = _clock((hour, minute, half))
        if date is not None:
            candidates.append(datetime.datetime.combine(date, clock, tzinfo=now.tzinfo))
        else:
            moment = datetime.datetime.combine(now.date(), clock, tzinfo=now.tzinfo)
            candidates.append(moment if moment > now else moment + datetime.timedelta(days=1))
    ahead = [c for c in candidates if c > now]
    if not ahead and date == now.date() and _is_weekday_name(day):
        return min(candidates) + datetime.timedelta(days=7)
    return min(ahead or candidates)


@dataclass(frozen=True)
class Commitment:
    kind: str          # appointment | callback | follow_up
    what: str          # "clinic visit", "Call the customer back", "Escalation to the clinic team"
    assignee: str      # who has to act: "clinic", "agent", "clinic team"
    due_at: str        # ISO 8601 with offset, or "" when no time was promised
    due_text: str      # the time as it was said: "6 PM tomorrow"
    said: str          # the agent's sentence, or "" for a tool booking
    source: str        # tool | speech
    key: str           # the same promise made again on a call keeps its key

    def payload(self) -> dict:
        """As the dashboard's "commitment" event carries it."""
        return {
            "key": self.key,
            "kind": self.kind,
            "what": self.what,
            "assignee": self.assignee,
            "dueAt": self.due_at or None,
            "dueText": self.due_text,
            "said": self.said,
            "source": self.source,
        }


def _assignee(sentence: str, default: str) -> str:
    match = _TEAMS.search(sentence)
    if not match or match.group(1).split()[0] in ("the", "our", "a", "my", "your", "this", "that"):
        return default
    return match.group(1)


def _promises(pattern: re.Pattern, sentence: str) -> bool:
    """Whether the sentence makes the promise `pattern` finds, and does not
    say the opposite just before it."""
    sentence = re.sub(r"do[- ]not[- ]disturb", "dnd list", sentence)  # its "not" negates nothing
    match = pattern.search(sentence)
    return bool(match) and not _NEGATES.search(sentence[max(0, match.start() - _NEGATION_REACH):match.end()])


def _due(day: str, time_text: str, now: datetime.datetime) -> tuple[str, str]:
    """(ISO moment, how it was said) for a promise heard in speech. Without
    one clock time there is no moment, only the day if one was said."""
    time = one_time_said(time_text)
    if time is None:
        return "", day
    hour, minute, meridiem = time
    said = f"{hour}:{minute:02d}" if minute else str(hour)
    said = f"{said} {meridiem}".strip()
    moment = resolve_due(day, said if meridiem else f"at {said}", now)
    if moment is None:
        return "", day
    return moment.isoformat(timespec="minutes"), (f"{said} {day}".strip() if day else said)


class CommitmentLog:
    """One call's promises. Each method returns the promises that are new, or
    have changed, since it was last asked: those are what the runtime sends."""

    def __init__(self, now=None) -> None:
        self._now = now or (lambda: datetime.datetime.now(call_timezone()))
        self._made: dict[str, Commitment] = {}
        self._pending: list[Commitment] = []      # offered with a question, not yet answered
        self._tool_times: set[tuple[int, int, str]] = set()

    @property
    def all(self) -> list[Commitment]:
        return list(self._made.values())

    def _keep(self, found: list[Commitment]) -> list[Commitment]:
        new = []
        for commitment in found:
            if self._made.get(commitment.key) != commitment:
                self._made[commitment.key] = commitment
                new.append(commitment)
        return new

    def booked(self, appointment_type: str, slot: Slot) -> list[Commitment]:
        """book_appointment booked this. Booking the same kind of appointment
        again on the call moves it; it does not make a second one."""
        what = re.sub(r"\s+", " ", str(appointment_type or "")).strip() or "appointment"
        now = self._now()
        moment = resolve_due(slot.day, slot.time, now)
        self._tool_times.update(times_said(slot.time))
        return self._keep([Commitment(
            kind="appointment",
            what=what,
            assignee="clinic",
            due_at=moment.isoformat(timespec="minutes") if moment else "",
            due_text=slot.spoken,
            said="",
            source="tool",
            key=f"appointment:{what.lower()}",
        )])

    def agent_spoke(self, text: str) -> list[Commitment]:
        """The agent said this. A plain promise counts now; one that ends by
        asking the caller waits for their answer."""
        found = self._heard_in(text)
        if not found:
            return []
        if _ASKS_CONSENT.search(_clean(text)):
            self._pending = found
            return []
        return self._keep(found)

    def caller_spoke(self, text: str) -> list[Commitment]:
        """The caller answered. What was offered with a question is promised
        unless they declined; a murmur leaves it waiting."""
        if not self._pending:
            return []
        words = _clean(text)
        if _FILLER.match(words):
            return []
        pending, self._pending = self._pending, []
        declined = _DECLINES.search(words) or (re.match(r"no\b", words) and not _ACCEPTS.search(words))
        return [] if declined else self._keep(pending)

    def _from_the_tool(self, said: tuple[int, int, str]) -> bool:
        """A time said without AM or PM matches a booking in either half of the day."""
        return any(said[:2] == booked[:2] and said[2] in ("", booked[2]) for booked in self._tool_times)

    def _heard_in(self, text: str) -> list[Commitment]:
        now = self._now()
        found = []
        for sentence in _sentences(text):
            lowered = _clean(sentence)
            if lowered.endswith("?"):
                continue
            said = _clip(sentence)
            booked = _SAYS_BOOKED.search(lowered)
            if booked:
                # The tool's booking is the record. This is for an appointment
                # the agent said was booked without it.
                times = times_said(lowered)
                if self._tool_times and (not times or any(self._from_the_tool(t) for t in times)):
                    continue
                due_at, due_text = _due(day_said(lowered), lowered, now)
                found.append(Commitment(
                    kind="appointment", what=booked.group(1), assignee="clinic",
                    due_at=due_at, due_text=due_text, said=said, source="speech",
                    key=f"appointment:said:{due_at or 'no time'}",
                ))
                continue
            if _OFFERS.search(lowered):
                continue
            if _promises(_WE_CALL_BACK, lowered) or _promises(_THEY_CALL, lowered):
                due_at, due_text = _due(day_said(lowered), lowered, now)
                theirs = not _WE_CALL_BACK.search(lowered)
                found.append(Commitment(
                    kind="callback", what="Call the customer back",
                    assignee=_assignee(lowered, "team") if theirs else "agent",
                    due_at=due_at, due_text=due_text, said=said, source="speech", key="callback",
                ))
                continue
            if _promises(_FOLLOW_UP, lowered):
                assignee = _assignee(lowered, "team")
                found.append(Commitment(
                    kind="follow_up", what=said, assignee=assignee,
                    due_at="", due_text="", said=said, source="speech", key=f"follow_up:{assignee}",
                ))
        return found
