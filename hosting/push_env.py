"""Copy the voice agent's settings from a local .env file to the Vercel project
that runs the worker. Run it yourself: it sends your API keys to Vercel.

    python hosting/push_env.py --env-file livekit_agent/.env
    python hosting/push_env.py --env-file livekit_agent/.env --dry-run

Only the names listed here are sent, each value goes to the Vercel CLI on its
standard input (never on a command line), and no value is ever printed. Keys
are stored as Vercel "sensitive" variables, which cannot be read back.
Needs the Vercel CLI signed in (`npx vercel whoami`).
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from dotenv import dotenv_values

PROJECT = "meridian-voice-agent"

# Keys: stored so that nobody, the owner included, can read them back.
SECRET = ("LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SARVAM_API_KEY", "GEMINI_API_KEY", "MERIDIAN_API_KEY")
# Plain settings.
PLAIN = (
    "LIVEKIT_URL", "MERIDIAN_API_URL",
    "LLM_PROVIDER", "LLM_MODEL", "GEMINI_LLM_MODEL", "GEMINI_STRONG_MODEL", "GEMINI_REASONING_EFFORT",
    "SARVAM_STT_MODEL", "SARVAM_STT_LANGUAGE", "SARVAM_TARGET_LANG", "SARVAM_TTS_MODEL", "SARVAM_SPEAKER",
    "SARVAM_SAMPLE_RATE", "SARVAM_HIGH_VAD_SENSITIVITY", "SARVAM_POSITIVE_SPEECH_THRESHOLD",
    "SARVAM_START_VOLUME_THRESHOLD", "SARVAM_MIN_SPEECH_FRAMES", "SARVAM_FIRST_TURN_MIN_SPEECH_FRAMES",
    "SARVAM_INTERRUPT_MIN_SPEECH_FRAMES", "SARVAM_PRE_SPEECH_PAD_FRAMES",
    "ENABLE_NOISE_CANCEL", "TEST_CALL_IDENTIFIER",
)
# Set to a fixed value on Vercel whatever the local file says.
FIXED = {"LANGSMITH_TRACING": "false"}  # no tracing key is sent
# The worker must not start without these.
REQUIRED = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "SARVAM_API_KEY", "GEMINI_API_KEY")


def plan(values: dict) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """(what to send as (name, value, secret), what is wrong)."""
    send, problems = [], []
    for name in SECRET + PLAIN:
        value = (values.get(name) or "").strip()
        if value:
            send.append((name, value, name in SECRET))
        elif name in REQUIRED:
            problems.append(f"{name} is missing from the file")
    send += [(name, value, False) for name, value in FIXED.items()]
    url = (values.get("MERIDIAN_API_URL") or "").strip()
    if url and ("localhost" in url or "127.0.0.1" in url):
        problems.append("MERIDIAN_API_URL points at this PC; the hosted worker needs the hosted dashboard address")
    if (values.get("LLM_PROVIDER") or "").strip().lower() != "gemini":
        problems.append("LLM_PROVIDER is not 'gemini': this script sends only the Gemini key")
    return send, problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--project", default=PROJECT)
    parser.add_argument("--dry-run", action="store_true", help="list the names that would be sent, send nothing")
    args = parser.parse_args()

    send, problems = plan(dotenv_values(args.env_file))
    for problem in problems:
        print("PROBLEM:", problem)
    if problems:
        return 1
    failed = 0
    for name, value, secret in send:
        kind = "key" if secret else "setting"
        if args.dry_run:
            print(f"would send {kind:7} {name}")
            continue
        command = (f"npx vercel env add {name} --environment production --force --yes "
                   f"{'--sensitive' if secret else '--no-sensitive'} --project {args.project}")
        done = subprocess.run(command, shell=True, input=value, text=True, capture_output=True)
        ok = done.returncode == 0
        failed += not ok
        # The CLI's own output is not echoed: it is not known to be free of the value.
        print(f"{'sent  ' if ok else 'FAILED'} {kind:7} {name}")
    if failed:
        print(f"{failed} could not be sent. Check `npx vercel whoami` and the project name.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
