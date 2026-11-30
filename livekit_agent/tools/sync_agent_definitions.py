"""Publish the agent definitions built into this repository to the Meridian dashboard.

Once a definition is published, calls run the dashboard's active version of it
instead of the copy in this repository (see definition_loader.py). Publishing
the same content twice does nothing, so this is safe to run repeatedly.

    python tools/sync_agent_definitions.py --dry-run          # show what would be sent
    python tools/sync_agent_definitions.py                    # publish every built-in agent
    python tools/sync_agent_definitions.py vetic_inbound --note "tighten identity rule"

Needs MERIDIAN_API_KEY with the agents:write scope (and MERIDIAN_API_URL unless
the dashboard backend is on localhost:4000). Each agent must already exist on
the dashboard with a matching key; the seed gives the two Vetic agents theirs.

A change to a prompt should go through the eval harness (tests/eval/) before
it is published.
"""

from __future__ import annotations

import argparse
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import definition_loader  # noqa: E402
import meridian_config  # noqa: E402

TIMEOUT_SECONDS = 15.0


def publish(key: str, definition, note: str | None, client: httpx.Client) -> tuple[bool, str]:
    """Returns (ok, message)."""
    body = {"definition": definition.to_dict()}
    if note:
        body["note"] = note
    try:
        response = client.put(
            definition_loader.definition_url(key), json=body, headers=meridian_config.auth_headers()
        )
    except httpx.HTTPError as e:
        return False, f"could not reach the dashboard: {e}"

    if response.status_code in (200, 201):
        data = response.json()
        local_hash = definition.content_hash()
        if data.get("contentHash") != local_hash:
            return False, (
                f"published as version {data.get('version')}, but the dashboard's hash "
                f"{str(data.get('contentHash'))[:12]} differs from the local {local_hash[:12]}"
            )
        state = "published" if data.get("created") else "already up to date at"
        return True, f"{state} version {data.get('version')} (sha256 {local_hash[:12]})"
    if response.status_code == 401:
        return False, "the dashboard rejected MERIDIAN_API_KEY"
    if response.status_code == 403:
        return False, "MERIDIAN_API_KEY lacks the agents:write scope"
    if response.status_code == 404:
        return False, "the dashboard has no agent with this key; give one this key first"
    try:
        detail = response.json().get("error", "")
    except ValueError:
        detail = response.text[:200]
    return False, f"HTTP {response.status_code}: {detail}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("keys", nargs="*", help="agent keys to publish (default: every built-in agent)")
    parser.add_argument("--note", help="a note stored with the new version")
    parser.add_argument("--dry-run", action="store_true", help="show what would be published and stop")
    args = parser.parse_args(argv)

    keys = args.keys or sorted(definition_loader.BUILTIN_MODULES)
    unknown = [k for k in keys if k not in definition_loader.BUILTIN_MODULES]
    if unknown:
        print(f"no built-in definition for: {', '.join(unknown)}", file=sys.stderr)
        return 2

    definitions = {key: definition_loader.builtin_definition(key) for key in keys}
    if args.dry_run:
        for key, definition in definitions.items():
            prompt_chars = len(definition.prompt.base_rules) + len(definition.prompt.call_flow)
            print(f"{key}: sha256 {definition.content_hash()[:12]}, {prompt_chars} prompt characters, "
                  f"tools: {', '.join(definition.tools)}")
        print(f"would publish to {meridian_config.base_url()}")
        return 0

    if not meridian_config.api_key():
        print("MERIDIAN_API_KEY is not set", file=sys.stderr)
        return 2

    failed = False
    with httpx.Client(timeout=TIMEOUT_SECONDS) as client:
        for key, definition in definitions.items():
            ok, message = publish(key, definition, args.note, client)
            print(f"{key}: {message}", file=sys.stdout if ok else sys.stderr)
            failed = failed or not ok
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
