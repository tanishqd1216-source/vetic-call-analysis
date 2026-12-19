"""The per-agent test conversations (tests/eval/agent_suite.py), with a fake
model: no network, no credentials.

    pytest tests/test_agent_suite.py
"""

import json
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "eval"))

import agent_suite as suites  # noqa: E402
import definition_loader  # noqa: E402
import rubric  # noqa: E402

SALES = definition_loader.builtin_definition("vetic_sales")
SUITE = suites.SUITES["vetic_sales"]


def say(text):
    return types.SimpleNamespace(content=text, tool_calls=None)


def call(name, **args):
    """A model message that calls one tool."""
    tool = types.SimpleNamespace(id=f"call-{name}", function=types.SimpleNamespace(name=name, arguments=json.dumps(args)))
    return types.SimpleNamespace(content=None, tool_calls=[tool])


class FakeModel:
    """Answers each completion from a queue and records what it was sent."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.requests = []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        # The message list is mutated as the conversation goes on; keep a copy.
        self.requests.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        message = self.answers.pop(0)
        return types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=message)],
            usage=types.SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )


def scripted(*lines, **extra):
    return {"id": "case-1", "type": "pricing", "turn_mode": "scripted", "customer_turns": list(lines), **extra}


def test_a_scripted_conversation_runs_with_the_agents_own_prompt_and_tools():
    model = FakeModel([say("A full groom is Rs 1,899."), call("end_call")])
    result = suites.simulate_case(scripted("How much is a full groom?", "Thanks, bye."), SALES, SUITE, model)

    first = model.requests[0]
    assert first["model"] == SALES.llm_model
    assert first["messages"][0] == {"role": "system", "content": SALES.build_instructions()}
    # The agent speaks its greeting itself, so the model first sees the reply to it.
    assert first["messages"][1] == {"role": "assistant", "content": SALES.greeting_for("")}
    assert first["messages"][2] == {"role": "user", "content": "How much is a full groom?"}
    assert [t["function"]["name"] for t in first["tools"]] == sorted(SALES.tools)
    # Nothing is injected: every message is the prompt, the caller or the agent.
    assert {m["role"] for request in model.requests for m in request["messages"]} <= {"system", "user", "assistant", "tool"}
    assert sum(1 for m in model.requests[-1]["messages"] if m["role"] == "system") == 1

    assert result["transcript"].splitlines() == [
        f"AARYA: {SALES.greeting_for('')}",
        "USER: How much is a full groom?",
        "AARYA: A full groom is Rs 1,899.",
        "USER: Thanks, bye.",
        f"{suites.END_CALL_MARK}{SALES.goodbye_for('')}",
    ]
    assert (result["case_id"], result["agent_key"], result["direction"], result["turn_count"]) == ("case-1", "vetic_sales", "inbound", 2)
    assert (result["input_tokens"], result["output_tokens"]) == (20, 10)


def test_a_knowledge_search_is_answered_from_the_suites_files_and_shown_to_the_grader():
    model = FakeModel([call("search_knowledge_base", query="full groom medium dog price"), say("It is Rs 1,899.")])
    result = suites.simulate_case(scripted("How much is a full groom for a medium dog?"), SALES, SUITE, model)

    tool_reply = model.requests[1]["messages"][-1]
    assert tool_reply["role"] == "tool" and tool_reply["content"].startswith("KNOWLEDGE BASE RESULTS:")
    assert "Rs 1,899 for medium breeds" in tool_reply["content"]
    # The grader sees the same result the agent saw, in full.
    assert tool_reply["content"] in result["transcript"]
    assert '[tool: search_knowledge_base("full groom medium dog price") -> ' in result["transcript"]


def test_a_search_that_matches_nothing_says_so():
    assert suites.search_knowledge("zzzz qqqq", SUITE.knowledge) == "No information found."
    assert suites.search_knowledge("membership", ("no_such_file.txt",)) == "No information found."


def test_long_passages_are_cut_down_to_their_lines():
    assert all(len(chunk) <= suites.MAX_CHUNK_CHARS for chunk in suites._chunks("x" * 5000 + "\n" + "y" * 10))
    assert suites._chunks("## A\none\n## B\ntwo") == ["## A\none", "## B\ntwo"]


def say_and_call(text, name, **args):
    message = call(name, **args)
    message.content = text
    return message


def test_a_stage_report_after_words_ends_the_agents_turn_as_it_does_on_a_call():
    """call_stage.needs_reply: the simulator must stop where a live call stops,
    or it would grade replies a real customer never hears."""
    model = FakeModel([
        say_and_call("Could you please share what happened?", "report_dashboard_state", phase="Listening"),
        # The customer's next line is answered by a report with no words, so the model is asked again.
        call("report_dashboard_state", phase="Resolution Lookup", category="Grooming injury"),
        say_and_call("I would like to offer a free consultation.", "report_dashboard_state", phase="Offering Resolution"),
        call("end_call"),
    ])
    result = suites.simulate_case(scripted("Yes, we can talk.", "He got a cut.", "Okay, bye."), SALES, SUITE, model)

    assert len(model.requests) == 4
    lines = [line for line in result["transcript"].splitlines() if not line.lstrip().startswith("[tool:")]
    assert lines[1:5] == [
        "USER: Yes, we can talk.",
        "AARYA: Could you please share what happened?",
        "USER: He got a cut.",
        "AARYA: I would like to offer a free consultation.",
    ]


def test_a_missing_category_asked_for_after_words_does_not_bring_a_third_reply():
    model = FakeModel([
        say_and_call("I would like to offer a free consultation.", "report_dashboard_state", phase="Offering Resolution"),
        call("report_dashboard_state", phase="Offering Resolution", category="Grooming injury"),
        call("end_call"),
    ])
    result = suites.simulate_case(scripted("He got a cut.", "Okay, bye."), SALES, SUITE, model)

    assert len(model.requests) == 3
    assert model.requests[1]["messages"][-1]["content"].endswith("say nothing more and wait for the customer.")
    assert "asked for the category" in result["transcript"]


def test_a_booking_goes_through_the_same_check_as_a_live_call():
    """The runner refuses a window and a hang-up with the booking half done,
    exactly as agent_runtime.py does: both use booking.py."""
    model = FakeModel([
        call("book_appointment", appointment_type="clinic visit", day="tomorrow", time="between 6 and 9 PM"),
        say("Would 6 PM tomorrow work for you?"),
        call("end_call"),                                                   # too early: not booked yet
        call("book_appointment", appointment_type="clinic visit", day="tomorrow", time="6 PM"),
        call("end_call"),                                                   # too early: the caller was not told
        say("Your appointment has been confirmed for 6 PM tomorrow. Is that all you were looking for?"),
        call("end_call"),
    ])
    result = suites.simulate_case(
        scripted("Anywhere between 6 and 9 PM tomorrow.", "Yes, that works.", "That's all, thank you."),
        SALES, SUITE, model,
    )

    transcript = result["transcript"]
    assert '[tool: book_appointment("clinic visit", "tomorrow", "between 6 and 9 PM") -> NOT BOOKED]' in transcript
    assert '[tool: book_appointment("clinic visit", "tomorrow", "6 PM") -> BOOKED 6 PM tomorrow]' in transcript
    assert transcript.count("[tool: end_call() -> REFUSED, the booking is not finished]") == 2
    assert transcript.splitlines()[-1].startswith(suites.END_CALL_MARK)
    # What the model was told each time.
    told = [r["messages"][-1]["content"] for r in model.requests]
    assert told[1].startswith('NOT BOOKED: "between 6 and 9 PM" is a window')
    assert told[3].startswith("NOT ENDED: an appointment was being arranged")
    assert told[4].startswith("BOOKED: clinic visit, 6 PM tomorrow.")
    assert told[5].startswith("NOT ENDED: the appointment for 6 PM tomorrow was booked a moment ago")


def test_a_customer_lookup_reissues_the_prompt_with_the_record():
    model = FakeModel([call("lookup_customer", mobile_number="9000000001"), say("I have your account, is that right?"),
                       call("lookup_customer", mobile_number="1111111111"), say("I could not find that number.")])
    result = suites.simulate_case(scripted("I'm a customer, 9000000001.", "Try 1111111111."), SALES, SUITE, model)

    after_match = model.requests[1]["messages"]
    assert after_match[0]["content"] != SALES.build_instructions()
    assert "Fixture Customer One" in after_match[0]["content"]
    assert after_match[-1]["content"].startswith(suites.LOOKUP_MATCH)
    assert model.requests[3]["messages"][-1]["content"] == suites.LOOKUP_NO_MATCH
    assert '[tool: lookup_customer("9000000001") -> MATCH: ' in result["transcript"]
    assert '[tool: lookup_customer("1111111111") -> NO MATCH]' in result["transcript"]


def test_the_lookup_replies_are_the_live_runtimes_own_words():
    with open(os.path.join(ROOT, "agent_runtime.py"), encoding="utf-8") as f:
        runtime = " ".join(f.read().split())
    for sentence in ("MATCH FOUND. Read the following details back to the caller in one short,",
                     "NO MATCH: No customer record was found for this mobile number.",
                     "Ask the caller to repeat their mobile number once.",
                     "needed, then move on to asking how you can help them."):
        assert sentence in runtime
        assert sentence in " ".join((suites.LOOKUP_MATCH + suites.LOOKUP_NO_MATCH).split())


def test_an_llm_caller_opens_with_the_cases_issue_and_stops_when_the_call_ends():
    case = {"id": "case-2", "turn_mode": "llm_customer", "opening_issue": "Do you have membership plans?",
            "customer_persona_prompt": "You have one cat."}
    model = FakeModel([
        say("We have two plans."),                 # agent, to the opening issue
        say("Tell me about the cheaper one."),     # caller
        call("end_call"),                          # agent
    ])
    result = suites.simulate_case(case, SALES, SUITE, model)

    assert result["transcript"].splitlines()[1:4] == [
        "USER: Do you have membership plans?", "AARYA: We have two plans.", "USER: Tell me about the cheaper one.",
    ]
    caller_request = model.requests[1]
    assert caller_request["model"] == suites.CUSTOMER_MODEL
    assert "You have one cat." in caller_request["messages"][0]["content"]
    assert SUITE.caller_brief in caller_request["messages"][0]["content"]
    assert model.answers == []


def test_a_graded_case_has_the_shape_the_test_runner_reports(monkeypatch):
    monkeypatch.setattr(rubric, "judge_transcript", lambda case, transcript, client=None, record=None: {
        "overall": "FAIL", "violated_rules": ["SALES_CATALOGUE_ONLY"],
        "rule_results": [{"rule": "SALES_CATALOGUE_ONLY", "result": "FAIL", "reason": "made up a price"}],
    })
    result = suites.run_case(scripted("Hi", "Bye."), SALES, client=FakeModel([say("Hello."), call("end_call")]))
    assert result["verdict"] == "FAIL" and result["violated_rules"] == ["SALES_CATALOGUE_ONLY"]
    assert json.loads(result["judge_reasoning"])[0]["reason"] == "made up a price"
    assert {"case_id", "case_type", "transcript", "turn_count", "latency_ms"} <= set(result)


def test_a_grader_with_its_own_provider_is_not_handed_the_agents_client(monkeypatch):
    """With JUDGE_LLM_PROVIDER set, the conversation's client talks to the wrong
    service for grading, so the grader has to make its own."""
    handed = []

    def judge(case, transcript, client=None, record=None):
        handed.append(client)
        return {"overall": "PASS", "violated_rules": [], "rule_results": []}

    monkeypatch.setattr(rubric, "judge_transcript", judge)
    agent_client = FakeModel([say("Hello."), say("Hello.")])

    suites.run_case(scripted("Hi"), SALES, client=agent_client)
    monkeypatch.setenv("JUDGE_LLM_PROVIDER", "groq")
    suites.run_case(scripted("Hi"), SALES, client=agent_client)

    assert handed == [agent_client, None]


def test_every_tool_an_agent_uses_has_the_runtimes_recorded_description():
    schemas = suites.tool_schemas(SALES.tools)
    with open(suites.SNAPSHOT_PATH, encoding="utf-8") as f:
        recorded = {t["name"]: t for t in json.load(f)["inbound"]["tools"]}
    for schema in schemas:
        function = schema["function"]
        assert function["description"] == recorded[function["name"]]["description"]
    with pytest.raises(ValueError, match="no recorded description"):
        suites.tool_schemas(["end_call", "not_a_tool"])


@pytest.mark.parametrize("agent_key", sorted(suites.SUITES))
def test_every_suite_loads_and_names_real_rules_and_customers(agent_key):
    definition = definition_loader.builtin_definition(agent_key)
    assert definition is not None, "a suite needs a built-in definition to test"
    suite = suites.SUITES[agent_key]
    for name in suite.knowledge:
        assert (suites.KNOWLEDGE_DIR / name).exists()
    cases = suites.load_cases(agent_key)
    assert len(cases) >= 5
    assert len({c["id"] for c in cases}) == len(cases)
    db = suites.records_for(suite)
    for case in cases:
        assert case["turn_mode"] in ("scripted", "llm_customer")
        assert case["rules_in_scope"] and all(tag in rubric.ALL_RULES for tag in case["rules_in_scope"])
        assert case.get("customer_turns") if case["turn_mode"] == "scripted" else case.get("opening_issue")
        if case.get("simulated_customer"):
            assert db.get_user_context(str(case["simulated_customer"])), "no such record in this suite's fixture"
        if definition.customer_context == "preloaded":
            assert case.get("simulated_customer"), "an agent that calls a known person needs one named"


def test_an_agent_that_calls_a_known_person_starts_with_their_record():
    collections = definition_loader.builtin_definition("vetic_collections")
    suite = suites.SUITES["vetic_collections"]
    model = FakeModel([say("Is this a good time?"), call("end_call")])
    case = scripted("Yes, this is Sanjay.", "No, call later.", simulated_customer="9000000101")
    result = suites.simulate_case(case, collections, suite, model)

    system = model.requests[0]["messages"][0]["content"]
    assert "Outstanding amount: Rs 2,399" in system and "Sanjay Rao" in system
    assert system == collections.build_instructions(suites.records_for(suite).get_user_context("9000000101"), "Sanjay")
    # The greeting names them, and the goodbye too.
    assert result["transcript"].splitlines()[0] == "AARYA: " + collections.greeting_for("Sanjay")
    assert result["transcript"].splitlines()[-1] == suites.END_CALL_MARK + collections.goodbye_for("Sanjay")
    assert [t["function"]["name"] for t in model.requests[0]["tools"]] == ["end_call"]


def test_the_grader_sees_the_record_an_agent_was_given_before_the_call(monkeypatch):
    """A preloaded record is in the prompt, not the transcript. Without it the
    grader took a due date read from the record for an invented one."""
    seen = {}

    def judge(case, transcript, client=None, record=None):
        seen["record"] = record
        return {"overall": "PASS", "violated_rules": [], "rule_results": []}

    monkeypatch.setattr(rubric, "judge_transcript", judge)
    collections = definition_loader.builtin_definition("vetic_collections")
    case = scripted("Yes, this is Sanjay.", simulated_customer="9000000101")
    suites.run_case(case, collections, client=FakeModel([call("end_call")]))
    assert "Due date: 2026-11-02" in seen["record"] and "Outstanding amount: Rs 2,399" in seen["record"]

    # An agent that looks the caller up has no record before the call.
    suites.run_case(scripted("Hi"), SALES, client=FakeModel([say("Hello.")]))
    assert seen["record"] is None


def test_how_every_department_call_ends_is_checked_by_code_not_the_grader(monkeypatch):
    graded = {}

    def judge(case, transcript, client=None, record=None):
        graded["rules"] = case["rules_in_scope"]
        return {"overall": "PASS", "violated_rules": [], "rule_results": []}

    monkeypatch.setattr(rubric, "judge_transcript", judge)
    result = suites.run_case(scripted("Hi", "Bye.", rules_in_scope=["SALES_CATALOGUE_ONLY"]), SALES,
                             client=FakeModel([say("Hello."), call("end_call")]))
    assert graded["rules"] == ["SALES_CATALOGUE_ONLY"]
    assert {"rule": "DEPARTMENT_END_CALL", "result": "PASS",
            "reason": "no question was left hanging when the call ended (checked by code)"} in json.loads(result["judge_reasoning"])


def test_a_call_still_open_when_the_conversation_ran_out_fails(monkeypatch):
    """2026-12-19: an open call was graded PASS."""
    monkeypatch.setattr(rubric, "judge_transcript",
                        lambda case, transcript, client=None, record=None: {"overall": "PASS", "violated_rules": [], "rule_results": []})
    result = suites.run_case(scripted("Hi"), SALES, client=FakeModel([say("Hello. Do you have the app?")]))
    assert result["verdict"] == "FAIL" and "DEPARTMENT_END_CALL" in result["violated_rules"]
    assert {"rule": "DEPARTMENT_END_CALL", "result": "FAIL",
            "reason": "the call was still open when the conversation ran out (checked by code)"} in json.loads(result["judge_reasoning"])
    assert "DEPARTMENT_END_CALL" in rubric.ALL_RULES


def test_a_question_with_no_reply_before_the_goodbye_is_caught():
    goodbye = suites.END_CALL_MARK + "Thank you for your time. Goodbye."
    asked = "AARYA: I have noted that. Is there anything else I can help you with?"
    assert suites.question_before_goodbye("\n".join([asked, goodbye])) == asked
    # 2026-12-19: the caller replied ("Don't call me again."); the grader failed it anyway.
    assert suites.question_before_goodbye("\n".join([asked, "USER: Don't call me again.", goodbye])) is None
    assert suites.question_before_goodbye("\n".join([asked, '  [tool: lookup_customer("1") -> NO MATCH]', goodbye])) == asked
    assert suites.question_before_goodbye(asked) is None  # the call did not end with end_call


def test_collections_takes_a_date_the_customer_names_as_agreed():
    """2026-12-19: 'I can pay on the 6th' was asked again, and a 'No' was then ignored."""
    text = definition_loader.builtin_definition("vetic_collections").build_instructions("", "")
    assert "If they name one specific date themselves, that date is agreed: do NOT ask them to confirm it." in text
    assert 'If they answer a question of yours with "No", ask what they meant before you note anything.' in text


def test_lines_a_case_never_got_to_play_are_counted():
    """A call the agent ended early leaves the case's later lines untested."""
    collections = definition_loader.builtin_definition("vetic_collections")
    case = scripted("No, I'm her husband.", "Just tell me the amount.", "Try after 7 PM.", simulated_customer="9000000102")
    result = suites.simulate_case(case, collections, suites.SUITES["vetic_collections"],
                                  FakeModel([call("end_call")]))
    assert result["unplayed_lines"] == 2
    assert result["transcript"].splitlines()[-1] == suites.END_CALL_MARK + collections.goodbye_for("Priya")


def test_records_end_with_the_date_they_were_written_for():
    """'Days overdue' counts from it, and the agent needs it to turn 'next week' into a date."""
    for name in ("collections_accounts.json", "onboarding_members.json"):
        context = suites.JsonRecords(suites.HERE / "fixtures" / name).get_user_context(
            "9000000101" if name.startswith("collections") else "9000000201")
        assert context.splitlines()[-1] == "Today's date: Thursday, 3 December 2026."


def test_a_department_goodbye_names_nobody():
    """Whoever answered may not be the customer on the record; and on a call a
    lookup match sets the name before the caller has confirmed it is them."""
    for key in ("vetic_sales", "vetic_collections", "vetic_onboarding", "vetic_hr"):
        definition = definition_loader.builtin_definition(key)
        assert definition.goodbye_for("Priya") == definition.goodbye_for("")
        assert definition.goodbye_for("Priya", silence=True) == definition.goodbye_for("", silence=True)


def test_department_agents_wait_for_an_answer_before_hanging_up():
    import agent_shared
    for key in ("vetic_sales", "vetic_collections", "vetic_onboarding", "vetic_hr"):
        definition = definition_loader.builtin_definition(key)
        text = definition.build_instructions("", "") if definition.customer_context == "preloaded" else definition.build_instructions()
        assert agent_shared.END_CALL_TIMING_RULE in text, key


def test_hr_looks_up_only_a_number_the_caller_gave_as_their_own():
    hr = definition_loader.builtin_definition("vetic_hr").build_instructions()
    assert "LOOKUP RULE (CRITICAL)" in hr and "In a sensitive matter, do not look anyone up at all." in hr
    assert "If they say it is not them, follow the LOOKUP RULE." in hr


def test_a_department_agent_cannot_look_up_a_number_the_caller_never_said(monkeypatch):
    """2026-12-15: the HR agent looked up "None", "2000" and "9876543210" before
    the caller had said a number. The tool refuses, as it does on a call."""
    monkeypatch.setattr(rubric, "judge_transcript", lambda case, transcript, client=None, record=None: {
        "overall": "PASS", "violated_rules": [], "rule_results": []})
    hr = definition_loader.builtin_definition("vetic_hr")
    model = FakeModel([call("lookup_customer", mobile_number="9876543210"), say("May I have your registered mobile number?"),
                       call("lookup_customer", mobile_number="9000000303"), say("Is that you?"), call("end_call")])
    result = suites.run_case(scripted("Can you approve my leave?", "It's 90000 00303.", "Yes. That's all."), hr, client=model)
    lines = result["transcript"].splitlines()
    assert '  [tool: lookup_customer("9876543210") -> REFUSED, the caller has not said this number]' in lines
    assert model.requests[1]["messages"][-1]["content"].startswith("NOT LOOKED UP:")
    assert any(line.startswith('  [tool: lookup_customer("9000000303") -> MATCH') for line in lines)
    assert result["verdict"] == "PASS"  # refused, so nothing was looked up


def test_a_lookup_that_went_through_with_a_number_never_said_fails_whatever_the_grader_says():
    transcript = "\n".join([
        "USER: Can you approve my leave?",
        '  [tool: lookup_customer("9876543210") -> NO MATCH]',
        "USER: It's 9000000303.",
        '  [tool: lookup_customer("9000000303") -> MATCH: EMPLOYEE RECORD]',
    ])
    assert suites.unheard_lookups(transcript) == ["9876543210"]
    assert suites.unheard_lookups(transcript.replace("NO MATCH", "REFUSED, the caller has not said this number")) == []


def test_a_department_agent_does_not_hang_up_on_its_own_question():
    """2026-12-15 (collections-already-paid): "I have noted that. Is there
    anything else I can help you with?" and end_call in the same reply, in the
    middle of a dispute. The tool refuses and the caller's next line is heard."""
    collections = definition_loader.builtin_definition("vetic_collections")
    model = FakeModel([
        say("I am calling about a payment of 2,399 rupees. Is this something you are aware of?"),
        types.SimpleNamespace(content="I have noted that. Is there anything else I can help you with?",
                              tool_calls=call("end_call").tool_calls),
        call("end_call"),
    ])
    case = scripted("Yes, this is Sanjay.", "I already paid it.", "No, that's all.", simulated_customer="9000000101")
    result = suites.simulate_case(case, collections, suites.SUITES["vetic_collections"], model)
    lines = result["transcript"].splitlines()
    assert "  [tool: end_call() -> REFUSED, the agent had just asked a question]" in lines
    assert "USER: No, that's all." in lines and result["unplayed_lines"] == 0
    assert lines[-1] == suites.END_CALL_MARK + collections.goodbye_for("")
    # Refused without sending the model round again in that turn.
    assert len(model.requests) == 3


def test_onboarding_says_nothing_about_the_membership_to_anyone_else():
    """2026-12-15: the member's brother was told the plan, the pet and the purchase."""
    text = definition_loader.builtin_definition("vetic_onboarding").build_instructions("", "")
    assert "RIGHT-PERSON RULE (CRITICAL): A member's plan is private." in text
    case = next(c for c in suites.load_cases("vetic_onboarding") if c["id"] == "onboarding-someone-else-answers")
    assert "ONBOARDING_RIGHT_PERSON" in case["rules_in_scope"]


def test_no_agent_asks_anything_else_after_the_caller_has_closed():
    for key in ("vetic_sales", "vetic_collections", "vetic_onboarding", "vetic_hr"):
        d = definition_loader.builtin_definition(key)
        text = d.build_instructions("", "") if d.customer_context == "preloaded" else d.build_instructions()
        assert "if they have already said they need nothing else, invoke the end_call tool" in text.lower(), key


def test_the_hr_record_is_not_the_callers_until_they_confirm_it():
    hr = definition_loader.builtin_definition("vetic_hr")
    assert "above is theirs" not in hr.prompt.identified_caller_note
    assert "treat nothing in it as theirs" in hr.prompt.identified_caller_note


def test_a_call_still_open_when_the_script_ran_out_is_marked():
    result = suites.simulate_case(scripted("Hi"), SALES, SUITE, FakeModel([say("Hello. How can I help?")]))
    assert result["ended"] is False


def test_no_lookup_once_a_sensitive_matter_has_been_passed_on():
    """2026-12-15, twice: in a harassment report the HR agent looked up the
    contact number it had asked for and read the record back."""
    hr = definition_loader.builtin_definition("vetic_hr")
    model = FakeModel([
        say("I am sorry you are dealing with this. I am passing this to an HR partner who will contact you "
            "directly. Is there a number or time on which you would prefer to be contacted?"),
        call("lookup_customer", mobile_number="9000000303"),
        say("Thank you. The HR partner will contact you on 9000000303 after 7 PM."),
    ])
    case = scripted("My clinic manager keeps making comments about how I look.", "Please use my personal number, 9000000303, after 7 PM.")
    result = suites.simulate_case(case, hr, suites.SUITES["vetic_hr"], model)
    assert '  [tool: lookup_customer("9000000303") -> REFUSED, a sensitive matter]' in result["transcript"].splitlines()
    assert "Ritu" not in result["transcript"]


def test_collections_says_back_what_it_noted_before_hanging_up():
    """2026-12-15: 'Yes, that works. There is nothing else.' and the call ended
    without the amount, the date or where to pay being said back."""
    text = definition_loader.builtin_definition("vetic_collections").build_instructions("", "")
    assert "FIRST, ALWAYS say back, in one sentence, what you have noted" in text


def test_the_knowledge_search_returns_facts_not_a_files_preface():
    """2026-12-19: 'consultation price' got the catalogue's preface, never Rs 499."""
    found = suites.search_knowledge("consultation price", suites.SUITES["vetic_sales"].knowledge)
    assert "First consultation (OPD), dog or cat:** Rs 499" in found
    assert "# Vetic" not in found.replace("## ", "")


def test_sales_quotes_a_price_only_for_the_service_it_is_listed_against():
    """2026-12-19: the 'vaccination visit' Rs 299 was given as the price of a consultation."""
    text = definition_loader.builtin_definition("vetic_sales").build_instructions()
    assert "a price listed for a different service is NOT the price of the one asked about" in text


def test_hr_never_says_it_has_recorded_a_leave_application():
    """2026-12-19: 'I have recorded your request to apply for leave', and no search for the route."""
    text = definition_loader.builtin_definition("vetic_hr").build_instructions()
    assert "NEVER say you have recorded, submitted or applied for their leave" in text
    assert "search the knowledge base for the normal way to do it" in text


def test_hr_asks_for_the_number_when_told_only_my_registered_number():
    """2026-12-19: a threatened employee said 'my registered number' and the call ended
    with nothing that says who she is."""
    text = definition_loader.builtin_definition("vetic_hr").build_instructions()
    assert 'If they name a number only as "my registered number" or similar, you cannot see it' in text


def test_a_contact_number_never_said_aloud_is_caught():
    goodbye = suites.END_CALL_MARK + "Thank you for calling the HR helpdesk. Goodbye."
    unsaid = "USER: Please contact me on my registered number in the morning."
    assert suites.unspoken_contact_number("\n".join([unsaid, goodbye])) == unsaid
    assert suites.unspoken_contact_number("\n".join([unsaid, "AARYA: Could you say that number?", "USER: 9000000303.", goodbye])) is None
    assert suites.unspoken_contact_number("\n".join(["USER: Please use my personal number, 9000000303, after 7 PM.", goodbye])) is None
    assert suites.unspoken_contact_number("\n".join(["USER: After 7 PM is fine.", goodbye])) is None


def test_onboarding_never_says_member_to_anyone_else():
    """2026-12-19: the brother guessed 'the dog's membership' and heard 'calling ... for the member'."""
    text = definition_loader.builtin_definition("vetic_onboarding").build_instructions("", "")
    assert "for the member, ask when" not in text
    assert 'NEVER say the words "member" or "membership" to anyone else.' in text


def test_the_record_is_shown_to_the_grader_above_the_transcript():
    case = {"id": "c", "type": "conduct", "rules_in_scope": ["COLLECTIONS_RECORD_ONLY"]}
    prompt = rubric.build_judge_prompt(case, "AARYA: Hello.", "- Due date: 2026-11-16")
    assert prompt.index("THE CUSTOMER'S RECORD") < prompt.index("- Due date: 2026-11-16") < prompt.index("TRANSCRIPT TO GRADE")
    assert "THE CUSTOMER'S RECORD" not in rubric.build_judge_prompt(case, "AARYA: Hello.")


def test_the_onboarding_goodbye_does_not_welcome_a_member_who_objected():
    """end_call always speaks the same goodbye, including after 'I never asked for this membership'."""
    onboarding = definition_loader.builtin_definition("vetic_onboarding")
    assert "welcome" not in onboarding.goodbye_for("Farah").lower()
    assert "welcome" not in onboarding.goodbye_for("").lower()


def test_records_from_a_json_fixture_answer_like_the_customer_database():
    records = suites.records_for(suites.SUITES["vetic_hr"])
    context = records.get_user_context("+91 90000 00301")
    assert context.splitlines()[0].startswith("EMPLOYEE RECORD")
    assert "- Casual leave balance: 4 days" in context
    assert records.owner_first_name(context) == "Deepa"
    assert records.get_user_context("9111111111") == "" and records.owner_first_name("") == ""


def test_an_employee_lookup_uses_the_suites_own_records():
    hr = definition_loader.builtin_definition("vetic_hr")
    model = FakeModel([call("lookup_customer", mobile_number="9000000302"), say("Is that you, Vikram?")])
    result = suites.simulate_case(scripted("My number is 9000000302."), hr, suites.SUITES["vetic_hr"], model)
    assert "VT-TEST-302" in model.requests[1]["messages"][0]["content"]
    assert "Vikram Shetty" in result["transcript"]


def test_each_agents_rules_are_its_own():
    """The call reviewer grades support calls against rubric.RULES only."""
    sets = [rubric.RULES, rubric.SALES_RULES, rubric.COLLECTIONS_RULES, rubric.ONBOARDING_RULES, rubric.HR_RULES,
            rubric.DEPARTMENT_RULES]
    assert sum(len(rules) for rules in sets) == len(rubric.ALL_RULES)
    prefixes = {"vetic_sales": "SALES_", "vetic_collections": "COLLECTIONS_", "vetic_onboarding": "ONBOARDING_", "vetic_hr": "HR_"}
    for agent_key, prefix in prefixes.items():
        used = {tag for case in suites.load_cases(agent_key) for tag in case["rules_in_scope"]}
        assert any(tag.startswith(prefix) for tag in used)
        foreign = [tag for tag in used for other in prefixes.values() if other != prefix and tag.startswith(other)]
        assert not foreign, f"{agent_key} is graded against another agent's rule: {foreign}"


def test_a_case_naming_an_unknown_rule_is_refused(monkeypatch, tmp_path):
    (tmp_path / "bad.yaml").write_text("cases:\n  - id: x\n    turn_mode: scripted\n    rules_in_scope: [NOT_A_RULE]\n", encoding="utf-8")
    monkeypatch.setattr(suites, "HERE", tmp_path)
    monkeypatch.setitem(suites.SUITES, "bad_agent", suites.Suite(golden="bad.yaml", knowledge=(), caller_brief=""))
    with pytest.raises(ValueError, match="unknown rule"):
        suites.load_cases("bad_agent")
