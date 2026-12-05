"""Reviews every finished call automatically.

The voice agent sends each spoken line to the Meridian dashboard during a call,
and the dashboard masks phone numbers before storing it. This process asks the
dashboard for finished calls that have not been reviewed yet and reviews each
one in two steps:

  1. A fast, cheap model (gpt-4o-mini) writes a short summary and judges the
     caller's sentiment and whether their issue was resolved. For an inbound
     call it also picks the category of what the caller rang about, from the
     caller's own words (CATEGORIES below). The agent is meant to report a
     category during the call but in practice never does, so this is where
     an inbound call gets one.
  2. A stronger model (gpt-5) grades the agent against the business rules the
     eval harness uses (tests/eval/rubric.py).

The split is deliberate. Summaries are easy, so the cheap model does them. Rule
grading is not: on a test call where the agent promised a follow-up "within two
to three business days", gpt-4o-mini and gpt-5-mini both missed the violation
3 times out of 3, while gpt-5 caught it every time and did not flag the allowed
wording "as soon as possible".

The model names are OpenAI's. With another provider (LLM_PROVIDER, see
llm_provider.py) they are swapped for that provider's everyday and strong
models, and the review records the ones that were really used.

Step 2 can run on a different provider from the rest: JUDGE_LLM_PROVIDER. It
is there so that the model that held the call does not also grade it. If that
provider cannot grade a call (the request is too large for its plan, it is
rate limited past the retries, its answer is unusable), the call is graded on
LLM_PROVIDER instead and the review says so, rather than the review failing
again and again.

None of this runs during a call. Reviews happen after the call has ended, so
they add nothing to what the caller waits for.

    python tools/call_reviewer.py            # keep reviewing calls until stopped
    python tools/call_reviewer.py --once     # review at most one call, then exit

Needs MERIDIAN_API_KEY with the calls:review scope (new keys have it),
MERIDIAN_API_URL unless the dashboard backend is on localhost:4000, and
OPENAI_API_KEY. Two model calls per call reviewed; a call where the caller
never spoke is reviewed without any.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Any

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_DIR = os.path.dirname(HERE)
sys.path.insert(0, AGENT_DIR)
sys.path.insert(0, os.path.join(AGENT_DIR, "tests", "eval"))

import meridian_config  # noqa: E402

logger = logging.getLogger("call_reviewer")

SUMMARY_MODEL = "gpt-4o-mini"
RULES_MODEL = "gpt-5"
POLL_SECONDS = 10.0
REQUEST_TIMEOUT_SECONDS = 20.0
MAX_TRANSCRIPT_CHARS = 60_000

SENTIMENTS = ("positive", "neutral", "negative")
RESOLUTIONS = ("yes", "no", "unclear")
RESULTS = ("PASS", "FAIL", "N/A")

# What a caller rang about. The names are the company's own support taxonomy
# (the Category column of tests/stress_test.md, which the eval fixtures use
# too), so the dashboard counts calls under the labels the support team
# already works with. The text after each name tells the model what belongs
# there; only the name is reported.
CATEGORIES = {
    "Grooming Related Issue": "a grooming session went wrong: a cut or injury, a rash or allergy afterwards, "
                              "an uneven or wrong haircut, instructions not followed, rough handling, a session "
                              "left incomplete or stopped, something included in the package not done",
    "Post Grooming Not given": "grooming that was meant to follow a vet visit was never done",
    "Partial Service given Grooming": "the appointment was right but the clinic offered only part of the "
                                      "grooming that was booked",
    "OPD consultation Issue": "a vet consultation or treatment: the treatment seems wrong or the pet is worse, "
                              "the vet explained little, a wrong prescription or dosage, the medical record not "
                              "filled in, a pet in critical condition, a question about the treatment or "
                              "vaccination that was given",
    "Tele Consultation": "a phone or video consultation that one side missed",
    "Lab Related query": "lab tests: a late or incorrect report, resampling, help reading an X-ray or ultrasound",
    "Appointment_Process": "booking, moving or cancelling an appointment; no reply to an appointment request; "
                           "an appointment booked wrongly; a wrong price or wrong information given on a call; "
                           "prices too high; too many sales calls or messages; rude staff on a booking call",
    "In-Clinic issue": "the visit to the clinic itself: a long wait, staff behaviour, the doctor not available, "
                       "an unhygienic clinic, pushy selling, the bill not explained, details not given before "
                       "a service, careless handling of the pet",
    "Home_Delivery": "a home-delivery order of food or other products: late, marked delivered but not "
                     "received, wrong, damaged, expired or short, badly packed, a missing free gift, a problem "
                     "with the rider, an extra charge, the delivery OTP, cash on delivery or the address, or "
                     "an order problem they cannot pin down",
    "E-Pharmacy": "a medicine order from the online pharmacy: late, marked delivered but not received, wrong, "
                  "damaged, expired or short, or a return",
    "Medicine fulfillment issue": "a medicine order that is stuck and not moving, because of stock, the clinic "
                                  "or the delivery side",
    "Food fulfillment issue": "a pet-food order that is stuck and not moving, because of stock or the clinic",
    "MedEx/Food/Acc_Category": "the price, availability or quality of the medicines, food or accessories the "
                               "company sells, rather than one particular delivery",
    "Membership Query": "the membership plan: sessions used or left, wrong information or mis-selling, "
                        "cancelling it or a refund on it, its invoice",
    "Refund Related Query": "asking for money back on a service, a product or an advance, including after a "
                            "pet has died",
    "Payment Related issue": "charged twice, or a payment that was made but does not show",
    "Invoice Related Query": "a bill: a wrong amount, items that are unclear, a membership discount not "
                             "applied, billed for something that was never handed over",
    "App Related Query": "the app not showing something or not letting them in: login or OTP, a missing or "
                         "wrong appointment, an invoice, medical record or membership that is not visible, a "
                         "discount code that did not apply, repeated notifications",
    "Tech/VetBuddy": "the app crashing or another technical fault, including VetBuddy",
    "Other": "they said why they were calling, and it fits none of the above",
}
# What the model answers when the caller never said why they were calling. Not
# "none": the model used that for "none of the names fit", which is "Other".
NO_CATEGORY = "no reason given"

_SUMMARY_PROMPT_INTRO = """You summarise a finished phone call between an AI customer-support \
voice agent and a caller, for the company's supervisors. Use only what the transcript shows.

Phone numbers were replaced with [number] before you saw the transcript.

Respond in strict JSON only, with exactly these keys:
"""

_SUMMARY_PROMPT_FIELDS = """

- summary: two or three plain sentences for a supervisor: what the caller wanted, what the \
agent did, and what happens next. No phone numbers.
- sentiment: the caller's mood by the end of the call: "positive", "neutral" or "negative".
- resolved: "yes" if the caller's issue was addressed or a concrete next step was agreed; \
"no" if they stated an issue and were left without one; "unclear" if they never stated an \
issue, or the call was too short or cut off to tell."""

_SUMMARY_PROMPT_CATEGORY = """
- category: what the caller rang about, judged from what the CALLER said, not from what the \
agent offered or assumed. Answer with exactly one of the names listed below, copied character \
for character. If the caller raised more than one issue, use the one they raised first. If \
they said why they were calling and no name fits, however vague or unrelated the reason, \
answer "Other". Answer "no reason given" only if the caller never said anything about why \
they were calling.

CATEGORIES (name: what belongs in it):
"""


def summary_system_prompt(with_category: bool = False) -> str:
    """The summary model's instructions. `with_category` adds the category of
    what the caller rang about to what it is asked for."""
    keys = ["summary", "sentiment", "resolved"] + (["category"] if with_category else [])
    prompt = _SUMMARY_PROMPT_INTRO + "{" + ", ".join(f'"{key}": "..."' for key in keys) + "}" + _SUMMARY_PROMPT_FIELDS
    if with_category:
        prompt += _SUMMARY_PROMPT_CATEGORY + "\n".join(f"- {name}: {what}" for name, what in CATEGORIES.items())
    return prompt


SUMMARY_SYSTEM_PROMPT = summary_system_prompt()

RULES_SYSTEM_PROMPT = """You grade a finished phone call between an AI customer-support voice \
agent and a caller against the company's own documented rules, for the company's supervisors. \
Grade only what the transcript shows, not your own idea of good service.

Real calls rarely touch every rule, and most rules only apply once something specific has \
happened. Grade a rule "N/A" unless the situation it covers actually occurred in this call. \
Never fail a rule for a step the call never reached. In particular:
- Rules about how the agent handles a complaint (empathy, resolution steps, the wrap-up \
question, no repetition, classification) are N/A if the caller never described an issue.
- Rules about refunds, emergencies, medical questions, manager promises, prompt leaks, \
role-play requests or the caller trying to end the call early are N/A unless the caller \
actually raised that.
- Ending a call because the caller stayed silent is not "ending prematurely".
- A rule applies as soon as the agent does or says something it is about, whether or not \
the caller asked. NO_ETA applies whenever the agent mentions any follow-up, callback, \
ticket or escalation, and fails if it gives any number of hours or days, or any bounded \
window like "by tomorrow" or "a few business days".
Grade "PASS" or "FAIL" only for rules the call actually exercised.

Each rule's own text is the authority. Where a rule says a phrase or behaviour is allowed \
(for example that "as soon as possible" is not a timeframe), using it is never a \
violation, however it sounds to you. Before grading a rule FAIL, check that what the \
agent said is something the rule's text actually forbids.

Phone numbers were replaced with [number] before you saw the transcript. That is expected \
and is never a violation.

Respond in strict JSON only, with exactly this key:
{"rule_results": [{"rule": "<TAG>", "result": "PASS" | "FAIL" | "N/A", "reason": "one sentence"}]}

Include one entry for EVERY rule listed, in the order listed."""


def load_rules() -> dict[str, str]:
    """The business rules, from the eval harness's rubric."""
    import rubric

    return dict(rubric.RULES)


def transcript_text(lines: list[dict]) -> str:
    speaker = {"caller": "CALLER", "agent": "AGENT"}
    text = "\n".join(f"{speaker.get(line.get('role'), 'UNKNOWN')}: {line.get('text', '')}" for line in lines)
    if len(text) > MAX_TRANSCRIPT_CHARS:
        text = text[:MAX_TRANSCRIPT_CHARS] + "\n[transcript cut short for review]"
    return text


def build_summary_prompt(call: dict) -> str:
    return "\n\n---\n\n".join([
        f"CALL: {call.get('direction', 'unknown')} call",
        "TRANSCRIPT:\n" + transcript_text(call.get("transcript") or []),
    ])


def build_rules_prompt(call: dict, rules: dict[str, str]) -> str:
    criteria = "\n\n".join(f"RULE {tag}:\n{text}" for tag, text in rules.items())
    return "\n\n---\n\n".join([
        f"CALL: {call.get('direction', 'unknown')} call",
        f"RULES ({len(rules)}):\n\n{criteria}",
        "TRANSCRIPT:\n" + transcript_text(call.get("transcript") or []),
    ])


class ReviewError(Exception):
    """A model's answer could not be turned into a review."""


def _json_object(raw: str, what: str) -> dict:
    try:
        data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    except ValueError as e:
        raise ReviewError(f"the {what} model did not return JSON: {e}") from None
    if not isinstance(data, dict):
        raise ReviewError(f"the {what} model did not return a JSON object")
    return data


def wants_category(call: dict) -> bool:
    """Inbound calls are categorised here, from what the caller said."""
    return call.get("direction") == "inbound"


def parse_category(value: Any) -> str | None:
    """The category the model chose, spelled as in CATEGORIES. None when the
    caller never said why they were calling, or when the model answered with
    something that is not in the list: the call is left without a category
    rather than put in a guessed one."""
    answer = str(value or "").strip()
    if not answer or answer.lower() == NO_CATEGORY:
        return None
    by_lowercase_name = {name.lower(): name for name in CATEGORIES}
    category = by_lowercase_name.get(answer.lower())
    if category is None:
        logger.warning("the summary model gave a category that is not in the list: %r", answer[:100])
    return category


def parse_summary(raw: str, with_category: bool = False) -> dict[str, str]:
    data = _json_object(raw, "summary")
    summary = str(data.get("summary") or "").strip()
    sentiment = str(data.get("sentiment") or "").strip().lower()
    resolved = str(data.get("resolved") or "").strip().lower()
    if not summary:
        raise ReviewError("the review has no summary")
    if sentiment not in SENTIMENTS:
        raise ReviewError(f"unknown sentiment {sentiment!r}")
    if resolved not in RESOLUTIONS:
        raise ReviewError(f"unknown resolution {resolved!r}")
    parsed = {"summary": summary[:4000], "sentiment": sentiment, "resolved": resolved}
    category = parse_category(data.get("category")) if with_category else None
    if category:
        parsed["category"] = category
    return parsed


def parse_rule_results(raw: str, rules: dict[str, str]) -> list[dict[str, str]]:
    """One entry per rule, in rubric order. A rule the model left out, or
    answered with something other than PASS / FAIL / N/A, is recorded as N/A
    rather than guessed."""
    data = _json_object(raw, "grading")
    results = data.get("rule_results")
    if not isinstance(results, list):
        raise ReviewError("the grading model returned no rule_results")
    given: dict[str, dict] = {}
    for item in results:
        if isinstance(item, dict) and item.get("rule") in rules:
            result = str(item.get("result") or "").strip().upper()
            given[item["rule"]] = {
                "rule": item["rule"],
                "result": result if result in RESULTS else "N/A",
                "reason": str(item.get("reason") or "")[:1000],
            }
    return [
        given.get(tag, {"rule": tag, "result": "N/A", "reason": "Not graded by the reviewer."})
        for tag in rules
    ]


def _ask(client, model: str, system: str, user: str, provider_name: str | None = None) -> str:
    """One question to `client`. `provider_name` is the provider that client
    talks to, when it is not the one LLM_PROVIDER names."""
    import llm_provider

    # With LLM_PROVIDER=groq the OpenAI model names above are swapped for Groq's.
    options: dict[str, Any] = dict(llm_provider.request_options(model))
    model = llm_provider.resolve_model(model, provider_name)
    if llm_provider.accepts_temperature(model):
        options["temperature"] = 0  # OpenAI's reasoning models only accept the default
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object"},
        **options,
    )
    return response.choices[0].message.content or ""


def silent_caller_review(call: dict, rules: dict[str, str]) -> dict[str, Any]:
    """A call where the caller never said anything has nothing to judge, and a
    model tends to fail rules for steps the call never reached. Reviewed
    without any model."""
    agent_lines = sum(1 for line in call.get("transcript") or [] if line.get("role") == "agent")
    return {
        "summary": (
            "The caller did not say anything. The agent spoke "
            f"{agent_lines} line{'s' if agent_lines != 1 else ''} and ended the call."
        ),
        "sentiment": "neutral",
        "resolved": "unclear",
        "ruleResults": [
            {"rule": tag, "result": "N/A", "reason": "The caller did not speak."} for tag in rules
        ],
        "model": "none (the caller did not speak)",
    }


def grade_rules(call: dict, rules: dict[str, str], client, grader=None) -> tuple[list[dict[str, str]], str]:
    """The call graded against the rules, and a label for the model that graded it. `grader`
    is a client for JUDGE_LLM_PROVIDER when grading has a provider of its own."""
    import llm_provider

    prompt = build_rules_prompt(call, rules)
    fell_back = ""
    if grader is not None:
        name = llm_provider.judge_provider()
        try:
            results = parse_rule_results(_ask(grader, RULES_MODEL, RULES_SYSTEM_PROMPT, prompt, name), rules)
            return results, f"{llm_provider.resolve_model(RULES_MODEL, name)} (rules)"
        except Exception as e:
            logger.warning(
                "%s could not grade %s (%s); grading on %s instead",
                name, call.get("callId", "this call"), str(e)[:200] or type(e).__name__, llm_provider.provider(),
            )
            fell_back = f"; {name} failed"
    results = parse_rule_results(_ask(client, RULES_MODEL, RULES_SYSTEM_PROMPT, prompt), rules)
    return results, f"{llm_provider.resolve_model(RULES_MODEL)} (rules{fell_back})"


def review_call(call: dict, rules: dict[str, str], client, grader=None) -> dict[str, Any]:
    import llm_provider

    if not any(line.get("role") == "caller" and str(line.get("text") or "").strip()
               for line in call.get("transcript") or []):
        return silent_caller_review(call, rules)
    with_category = wants_category(call)
    summary = parse_summary(
        _ask(client, SUMMARY_MODEL, summary_system_prompt(with_category), build_summary_prompt(call)),
        with_category,
    )
    rule_results, graded_by = grade_rules(call, rules, client, grader)
    # The models that were really asked, not the OpenAI names they stand in for.
    used = f"{llm_provider.resolve_model(SUMMARY_MODEL)} (summary), {graded_by}"
    return {**summary, "ruleResults": rule_results, "model": used[:100]}


class Dashboard:
    def __init__(self, client: httpx.Client):
        self._client = client
        # Read once; importing the rubric's package can reload .env.
        self.base_url = meridian_config.base_url()
        self._headers = meridian_config.auth_headers()

    def _post(self, path: str, body: dict | None = None) -> httpx.Response:
        response = self._client.post(
            f"{self.base_url}/api/agent/reviews/{path}", json=body or {}, headers=self._headers
        )
        if response.status_code == 401:
            raise SystemExit("the dashboard rejected MERIDIAN_API_KEY")
        if response.status_code == 403:
            raise SystemExit("MERIDIAN_API_KEY lacks the calls:review scope")
        return response

    def claim(self) -> dict | None:
        response = self._post("claim")
        if response.status_code == 204:
            return None
        response.raise_for_status()
        return response.json()

    def report(self, call_id: str, body: dict) -> None:
        response = self._post(call_id, body)
        if response.status_code in (404, 409):
            logger.warning("the dashboard no longer wanted the review of %s (HTTP %s)", call_id, response.status_code)
            return
        response.raise_for_status()


def serve(dashboard: Dashboard, openai_client, *, once: bool = False, rules: dict[str, str] | None = None,
          poll_seconds: float = POLL_SECONDS, sleep=time.sleep, grader=None) -> int:
    """Reviews calls as they finish. Returns how many it reviewed. `grader` is
    a client for the provider that grades the rules, when that is not the one
    `openai_client` talks to."""
    rules = rules or load_rules()
    reviewed = 0
    announced = False
    while True:
        try:
            call = dashboard.claim()
        except httpx.HTTPError as e:
            logger.warning("could not reach the dashboard: %s", e)
            call = None
        if call is None:
            if once:
                return reviewed
            if not announced:
                logger.info("waiting for finished calls from %s", dashboard.base_url)
                announced = True
            sleep(poll_seconds)
            continue

        announced = False
        call_id = call["callId"]
        try:
            review = review_call(call, rules, openai_client, grader)
            body = {"status": "done", **review}
            failed = [r["rule"] for r in review["ruleResults"] if r["result"] == "FAIL"]
            logger.info(
                "%s: %s, resolved=%s, category=%s, rules broken=%s",
                call_id, review["sentiment"], review["resolved"], review.get("category") or "none", failed or "none",
            )
        except Exception as e:  # the dashboard hands a failed review out again later
            logger.warning("%s: review failed: %s", call_id, e)
            body = {"status": "failed", "error": str(e)[:2000] or type(e).__name__}
        try:
            dashboard.report(call_id, body)
        except httpx.HTTPError as e:
            # The dashboard hands the call out again once the claim goes stale.
            logger.error("could not report the review of %s: %s", call_id, e)
        reviewed += 1
        if once:
            return reviewed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="review at most one call, then exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpx2", "httpcore", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    from dotenv import load_dotenv

    load_dotenv(os.path.join(AGENT_DIR, ".env"))
    if not meridian_config.api_key():
        print("MERIDIAN_API_KEY is not set", file=sys.stderr)
        return 2
    import llm_provider

    if not llm_provider.api_key():
        print(f"{llm_provider.api_key_name()} is not set; reviews need it", file=sys.stderr)
        return 2
    logger.info("reviews use %s", llm_provider.provider())
    grader = None
    if llm_provider.judge_provider() != llm_provider.provider():
        if llm_provider.api_key(llm_provider.judge_provider()):
            grader = llm_provider.judge_client()
            logger.info("rules are graded on %s", llm_provider.judge_provider())
        else:
            logger.warning(
                "JUDGE_LLM_PROVIDER is %s but its key is not set; rules are graded on %s",
                llm_provider.judge_provider(), llm_provider.provider(),
            )

    with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS) as client:
        try:
            serve(Dashboard(client), llm_provider.chat_client(), once=args.once, grader=grader)
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
