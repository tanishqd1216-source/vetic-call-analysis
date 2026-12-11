"""An appointment is booked for one specific time, and that is checked in code.

Product rule (2026-12-02): a window ("between 6 and 9 PM") or a part of the
day ("tomorrow morning") is not a booking time. The prompt says so, but a
model does not always follow it. On test conversations it has booked a whole
window, and it has hung up as soon as the caller agreed to a time, without
confirming anything. So the agent books through a tool, and this module is
what the tool runs:

  - check_slot() accepts one day and one clock time and refuses anything else,
    saying what the agent should do next;
  - BookingDesk holds one call's booking state. It hears what the caller and
    the agent say, and books a time only if the caller said that time or was
    offered it and has answered since. It also says whether the call may end:
    not while a booking is half done, and not in the same turn it was made.

The second check was added after a live call on 2026-12-05. The agent offered
10 AM, the caller answered "anytime between 6 AM to 9 PM", and the agent booked
6 PM: one specific time, so check_slot() passed it, but a time the agent had
picked and the caller had never heard.

Standard library only. The live runtime (agent_runtime.py) and the test
runners (tests/eval/) run this same code, so a test conversation is refused
exactly what a call would be.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WEEKDAYS = {
    "monday": "Monday", "mon": "Monday",
    "tuesday": "Tuesday", "tue": "Tuesday", "tues": "Tuesday",
    "wednesday": "Wednesday", "wed": "Wednesday",
    "thursday": "Thursday", "thu": "Thursday", "thur": "Thursday", "thurs": "Thursday",
    "friday": "Friday", "fri": "Friday",
    "saturday": "Saturday", "sat": "Saturday",
    "sunday": "Sunday", "sun": "Sunday",
}
_MONTHS = {
    "jan": "January", "feb": "February", "mar": "March", "apr": "April", "may": "May", "jun": "June",
    "jul": "July", "aug": "August", "sep": "September", "oct": "October", "nov": "November", "dec": "December",
}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_MINUTE_WORDS = {"fifteen": 15, "thirty": 30, "forty five": 45, "forty-five": 45}
# A part of the day, and a time inside it to propose.
_PARTS_OF_DAY = {
    "morning": "10 AM", "afternoon": "3 PM", "evening": "6 PM", "tonight": "8 PM", "night": "8 PM",
}
# Words that make a time a range or a guess, even with a single number in it.
_VAGUE_TIME = re.compile(
    r"\b(between|to|till|until|or|and|around|about|roughly|approximately|approx|after|before|by|"
    r"any ?time|some ?time|whenever|onwards?|flexible)\b|\d\s*ish\b|[-–—]"
)
_VAGUE_DAY = re.compile(
    r"\b(or|either|between|some ?time|some ?day|any ?day|whenever|soon|later|weekend|"
    r"(this|next|coming|the) (week|month)|few days|couple of days)\b"
)
_CLOCK = re.compile(r"(?<![\d:.])(\d{1,2})(?:[:.](\d{2}))?(?!\d)\s*(a\.?m\b\.?|p\.?m\b\.?)?")
# In a caller's sentence, the words that make a time loose. Narrower than
# _VAGUE_TIME, which reads a tool argument: speech is full of "to", "and", "or".
_LOOSE_IN_SPEECH = re.compile(
    r"\b(between|around|about|roughly|approximately|approx|after|before|any ?time|some ?time|"
    r"whenever|onwards?|flexible)\b|\d\s*ish\b|\d\s*[-–—]\s*\d"
)
# A caller's reply that is not a yes to the time they were offered.
_DECLINES = re.compile(
    r"\b(no|nope|nah|not|don'?t|do not|can'?t|cannot|won'?t|another|different|instead|later|earlier|rather)\b"
)
# A two-part date needs a slash: "6-9" in "6-9 PM" is a window, not the 6th of September.
_DATE_NUMERIC = re.compile(r"\b(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{2,4}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b")
_DATE_DAY_FIRST = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+" + _MONTH + r"\b")
_DATE_MONTH_FIRST = re.compile(r"\b" + _MONTH + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b")
_WEEKDAY = re.compile(r"\b(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\b")
_RELATIVE = (
    (re.compile(r"\bday after (tomorrow|tmrw|tomm?orow)\b"), "the day after tomorrow"),
    (re.compile(r"\b(tomorrow|tmrw|tomm?orow)\b"), "tomorrow"),
    (re.compile(r"\b(today|tonight|this (morning|afternoon|evening))\b"), "today"),
)


@dataclass(frozen=True)
class Slot:
    """One day and one clock time, as they are said aloud."""
    day: str    # "tomorrow", "Saturday", "12 December"
    time: str   # "6 PM", "10:30 AM"
    relative: bool = False  # the day is today / tomorrow / the day after tomorrow

    @property
    def spoken(self) -> str:
        return f"{self.time} {self.day}" if self.relative else f"{self.time} on {self.day}"


@dataclass(frozen=True)
class Check:
    """The verdict on what the agent asked to book. `problem` is empty when
    `slot` is set; otherwise it names what is wrong, and `suggestion` may hold
    one specific time the agent can propose."""
    slot: Slot | None = None
    problem: str = ""  # no_time | window | part_of_day | am_or_pm | unclear_time | no_day | unclear_day
    suggestion: str = ""

    @property
    def ok(self) -> bool:
        return self.slot is not None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").replace("’", "'").lower()).strip()


def _read_day(text: str) -> tuple[str, bool] | None:
    """The one day named in `text` as (how to say it, is it relative), or None."""
    for pattern, said in _RELATIVE:
        if pattern.search(text):
            return said, True
    weekdays = {_WEEKDAYS[w] for w in _WEEKDAY.findall(text)}
    if len(weekdays) > 1:
        return None
    weekday = next(iter(weekdays), "")
    date = ""
    match = _DATE_DAY_FIRST.search(text)
    if match:
        date = f"{int(match.group(1))} {_MONTHS[match.group(2)[:3]]}"
    else:
        match = _DATE_MONTH_FIRST.search(text)
        if match:
            date = f"{int(match.group(2))} {_MONTHS[match.group(1)[:3]]}"
        else:
            match = _DATE_NUMERIC.search(text)
            if match:
                date = match.group(1)
    if date:
        return (f"{weekday}, {date}" if weekday else date), False
    if weekday:
        return ("next " + weekday if re.search(r"\bnext\b", text) else weekday), False
    return None


def _without_day_words(text: str) -> str:
    """`text` with dates and day names removed, so the numbers in a date are
    not read as clock times."""
    for pattern in (_DATE_NUMERIC, _DATE_DAY_FIRST, _DATE_MONTH_FIRST, _WEEKDAY):
        text = pattern.sub(" ", text)
    # "this morning" and "tonight" stay: they also say which half of the day.
    text = re.sub(r"(the )?day after (tomorrow|tmrw|tomm?orow)|(tomorrow|tmrw|tomm?orow|today)", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _spell_out_to_digits(text: str) -> str:
    """"half past six" -> "6:30", "six thirty" -> "6:30", "six" -> "6"."""
    number = "(" + "|".join(_NUMBER_WORDS) + r"|\d{1,2})"

    def hour(word: str) -> int:
        return _NUMBER_WORDS.get(word) or int(word)

    text = re.sub(r"\bhalf past " + number + r"\b", lambda m: f"{hour(m.group(1))}:30", text)
    text = re.sub(r"\bquarter past " + number + r"\b", lambda m: f"{hour(m.group(1))}:15", text)
    text = re.sub(r"\bquarter to " + number + r"\b", lambda m: f"{(hour(m.group(1)) - 2) % 12 + 1}:45", text)
    minutes = "(" + "|".join(_MINUTE_WORDS) + ")"
    text = re.sub(r"\b" + number + " " + minutes + r"\b",
                  lambda m: f"{hour(m.group(1))}:{_MINUTE_WORDS[m.group(2)]}", text)
    return re.sub(r"\b(" + "|".join(_NUMBER_WORDS) + r")\b", lambda m: str(_NUMBER_WORDS[m.group(1)]), text)


def _meridiem(marker: str | None, text: str) -> str:
    if marker:
        return "AM" if marker.startswith("a") else "PM"
    if re.search(r"\bmorning\b", text):
        return "AM"
    if re.search(r"\b(afternoon|evening|tonight|night)\b", text):
        return "PM"
    return ""


def _say_time(hour: int, minute: int, meridiem: str) -> str:
    return f"{hour}:{minute:02d} {meridiem}" if minute else f"{hour} {meridiem}"


def _read_time(text: str) -> tuple[str, str, str]:
    """(time, problem, suggestion): the one clock time in `text`, or what is
    wrong with it and, when there is an obvious one, a specific time to propose."""
    text = re.sub(r"\b(o'?clock|sharp|exactly|at)\b", " ", text)
    text = re.sub(r"\s+", " ", _spell_out_to_digits(text)).strip()
    if not text:
        return "", "no_time", ""
    if re.search(r"\b(noon|midday)\b", text) and not _CLOCK.search(text):
        return "12 PM", "", ""

    clocks = _CLOCK.findall(text)
    part = next((p for p in _PARTS_OF_DAY if re.search(r"\b" + p + r"\b", text)), "")
    if not clocks:
        return ("", "part_of_day", _PARTS_OF_DAY[part]) if part else ("", "unclear_time", "")

    def normalise(clock: tuple[str, str, str], fallback: str = "") -> str:
        """One clock token as "6 PM", or "" when it is not a real time or does
        not say which half of the day."""
        hour, minute = int(clock[0]), int(clock[1] or 0)
        meridiem = _meridiem(clock[2], text) or fallback
        if minute > 59:
            return ""
        if not clock[2] and (hour > 12 or hour == 0 or (hour == 12 and not meridiem)):
            # 24-hour clock: "18:30", "18", "00:15"; a bare "12" is noon.
            if hour > 23:
                return ""
            meridiem = "PM" if hour >= 12 else "AM"
            return _say_time(hour % 12 or 12, minute, meridiem)
        if not 1 <= hour <= 12 or not meridiem:
            return ""
        return _say_time(hour, minute, meridiem)

    if len(clocks) > 1 or _VAGUE_TIME.search(text):
        # Propose the first time they named; "6 to 9 PM" says PM once, at the end.
        last = _meridiem(clocks[-1][2], text)
        return "", "window", normalise(clocks[0], last)

    time = normalise(clocks[0])
    if time:
        return time, "", ""
    hour = int(clocks[0][0])
    if 1 <= hour <= 11 and not clocks[0][2] and int(clocks[0][1] or 0) <= 59:
        return "", "am_or_pm", ""
    return "", "unclear_time", ""


def times_said(text: str) -> list[tuple[int, int, str]]:
    """Every clock time in a piece of speech, as (hour, minute, "AM" | "PM" | "").
    Speech has other numbers in it ("I have two dogs"), so a number counts only
    when something marks it as a time: AM or PM, minutes, "o'clock", "at"
    before it, or a part of the day in the same sentence."""
    text = re.sub(r"\bo'? ?clock\b", " oclock ", _without_day_words(_clean(text)))
    text = re.sub(r"\s+", " ", _spell_out_to_digits(text)).strip()
    half = _meridiem(None, text)
    found = []
    for match in _CLOCK.finditer(text):
        hour, minute, marker = int(match.group(1)), int(match.group(2) or 0), match.group(3)
        before, after = text[:match.start()].rstrip(), text[match.end():].lstrip()
        is_a_time = (marker or match.group(2) or half or after.startswith("oclock")
                     or before == "at" or before.endswith(" at"))
        if not is_a_time or minute > 59 or hour > 23:
            continue
        if marker:
            meridiem = "AM" if marker.startswith("a") else "PM"
        elif hour > 12 or hour == 0:
            meridiem, hour = ("PM" if hour >= 12 else "AM"), hour % 12 or 12
        else:
            meridiem = half
        if 1 <= hour <= 12:
            found.append((hour, minute, meridiem))
    return found


def _same_time(said: tuple[int, int, str], wanted: tuple[int, int, str]) -> bool:
    """A time said without AM or PM ("at six") matches either half of the day."""
    return said[:2] == wanted[:2] and said[2] in ("", wanted[2])


def one_time_said(text: str) -> tuple[int, int, str] | None:
    """The single clock time a piece of speech names, or None when it names
    none, several ("between 6 AM and 9 PM") or a loose one ("around 6 PM")."""
    words = _clean(text)
    times = times_said(words)
    return times[0] if len(times) == 1 and not _LOOSE_IN_SPEECH.search(words) else None


def day_said(text: str) -> str:
    """The one day named in a piece of speech, as Slot.day holds it
    ("tomorrow", "Saturday", "12 December"), or "" when none or several are."""
    read = _read_day(_clean(text))
    return read[0] if read else ""


def check_slot(day: str, time: str) -> Check:
    """Is this one specific time on one specific day?"""
    day_text, time_text = _clean(day), _clean(time)
    # The day is sometimes given with the time ("6 PM tomorrow") and not on its own.
    if day_text:
        read = None if _VAGUE_DAY.search(day_text) else _read_day(day_text)
    else:
        read = _read_day(time_text)

    said_time, problem, suggestion = _read_time(_without_day_words(time_text))
    if problem:
        if suggestion and read:
            suggestion = Slot(read[0], suggestion, read[1]).spoken
        return Check(problem=problem, suggestion=suggestion)
    if read is None:
        return Check(problem="unclear_day" if day_text else "no_day")
    return Check(slot=Slot(day=read[0], time=said_time, relative=read[1]))


def _refusal(check: Check, day: str, time: str) -> str:
    said = str(time or "").strip()
    nothing = "Nothing is booked, so do not tell the caller that anything is."
    again = "When they say yes, call book_appointment again with that day and time."
    example = f' (for example "Would {check.suggestion} work for you?")' if check.suggestion else ""
    if check.problem == "window":
        return (f'NOT BOOKED: "{said}" is a window, not one specific time. {nothing} Propose one specific '
                f"time inside what they said and ask them to confirm it{example}. {again}")
    if check.problem == "part_of_day":
        return (f'NOT BOOKED: "{said}" is a part of the day, not one specific time. {nothing} Propose one '
                f"specific time in it and ask them to confirm it{example}. {again}")
    if check.problem == "am_or_pm":
        return (f'NOT BOOKED: "{said}" does not say AM or PM. {nothing} If the caller made it clear, call '
                'book_appointment again with it included (for example "6 PM"); otherwise ask them which they mean.')
    if check.problem == "no_time":
        return (f"NOT BOOKED: no time was given. {nothing} Ask the caller what time works for them, then "
                "call book_appointment again with what they say.")
    if check.problem in ("no_day", "unclear_day"):
        what = "no day was given" if check.problem == "no_day" else f'"{str(day).strip()}" is not one specific day'
        return (f"NOT BOOKED: {what}. {nothing} Ask the caller which day they mean, then call "
                "book_appointment again with that day and the time.")
    return (f'NOT BOOKED: "{said}" could not be read as a clock time. {nothing} If the caller gave one '
            'specific time, call book_appointment again with it written like "6 PM" or "10:30 AM"; '
            "otherwise ask them for one.")


class BookingDesk:
    """One call's bookings. The runtime tells it each time the caller finishes
    speaking, asks it to book, and asks it before hanging up."""

    def __init__(self) -> None:
        self.turn = 0                 # caller turns heard so far
        self.booked: Slot | None = None
        self.appointment_type = ""
        self.pending = False          # a booking was asked for and refused, and not yet made
        self._booked_turn: int | None = None
        self._end_refused_turn: int | None = None
        # What has been said on the call, for the agreement check.
        self._heard = False                                   # the runtime is passing the caller's words
        self._caller_named: list[tuple[int, int, str]] = []   # single times the caller has said
        self._offered: dict[tuple[int, int, str], int] = {}   # times the agent offered -> the turn it was in
        self._last_caller_words = ""

    def caller_spoke(self, text: str = "") -> None:
        """The caller finished a turn. `text` is what they said, when the
        runtime has it; without it the agreement check is not applied."""
        self.turn += 1
        words = _clean(text)
        self._last_caller_words = words
        if not words:
            return
        self._heard = True
        times = times_said(words)
        # "between 6 AM and 9 PM" names two times and "around 6 PM" a loose one: neither is a time they chose.
        if len(times) == 1 and not _LOOSE_IN_SPEECH.search(words):
            self._caller_named.append(times[0])

    def agent_spoke(self, text: str) -> None:
        """The agent said this to the caller. Any time in it has now been offered."""
        for time in times_said(text):
            self._offered.setdefault(time, self.turn)

    def _agreed_to(self, slot: Slot) -> bool:
        """Did the caller say this time, or hear it offered and answer without declining?"""
        if not self._heard:
            return True
        wanted = times_said(slot.time)[0]
        if any(_same_time(said, wanted) for said in self._caller_named):
            return True
        offered_before_they_last_spoke = any(
            _same_time(time, wanted) and turn < self.turn for time, turn in self._offered.items()
        )
        return offered_before_they_last_spoke and not _DECLINES.search(self._last_caller_words)

    def request(self, appointment_type: str, day: str, time: str) -> tuple[bool, str]:
        """Book it if it is one specific time that the caller said or agreed
        to. Returns (booked, what to tell the model)."""
        check = check_slot(day, time)
        if not check.ok:
            self.pending = True
            if check.suggestion:  # the agent is about to offer this
                for suggested in times_said(check.suggestion):
                    self._offered.setdefault(suggested, self.turn)
            return False, _refusal(check, day, time)
        if not self._agreed_to(check.slot):
            self.pending = True
            self._offered.setdefault(times_said(check.slot.time)[0], self.turn)
            spoken = check.slot.spoken
            return False, (
                f"NOT BOOKED: the caller has not said {check.slot.time} and has not agreed to it. Nothing is "
                f'booked, so do not tell the caller that anything is. Ask them "Would {spoken} work for you?" '
                "and wait for their answer. When they say yes, call book_appointment again with that day and "
                "time. If they name another time, use the time they name."
            )
        self.booked = check.slot
        self.appointment_type = re.sub(r"\s+", " ", str(appointment_type or "")).strip() or "appointment"
        self.pending = False
        self._booked_turn = self.turn
        self._end_refused_turn = None
        spoken = check.slot.spoken
        return True, (
            f"BOOKED: {self.appointment_type}, {spoken}. The caller has not been told yet: tell them now "
            f"that it is confirmed for {spoken}, in the words your instructions give, then carry on with "
            "your instructions. Do not end the call in this turn."
        )

    def end_call_blocker(self) -> str | None:
        """Why the call must not end yet, as a message for the model, or None
        when it may. A call is never held for more than the turn it is in: the
        caller can always leave on their next turn."""
        if self.booked is not None and self._booked_turn == self.turn:
            spoken = self.booked.spoken
            return (
                f"NOT ENDED: the appointment for {spoken} was booked a moment ago and the caller has not "
                f"been told. Tell them it is confirmed for {spoken} and carry on with your instructions. "
                "Do not end the call in this turn."
            )
        if self.pending and self._end_refused_turn in (None, self.turn):
            self._end_refused_turn = self.turn
            return (
                "NOT ENDED: an appointment was being arranged on this call and is not booked yet. If the "
                "caller has just agreed to one specific time, call book_appointment with that day and time "
                "now. If they no longer want it or have to go, tell them that nothing has been booked; "
                "you may end the call after their next reply."
            )
        return None
