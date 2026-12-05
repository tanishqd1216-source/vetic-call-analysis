"""Where this project keeps files it reads and writes at runtime.

Every location can be set with an environment variable. The defaults used to
be absolute paths on the original developer's Windows machine; they are kept
on Windows so that machine behaves exactly as before, and everywhere else
(Linux, macOS, containers) they resolve inside this directory.
"""

import os

HERE = os.path.dirname(os.path.abspath(__file__))


def resolve(env_var: str, legacy_windows_default: str | None, *relative: str) -> str:
    """Path from `env_var` if set, else the legacy Windows default on Windows,
    else HERE/<relative...>."""
    configured = os.environ.get(env_var)
    if configured:
        return configured
    if os.name == "nt" and legacy_windows_default:
        return legacy_windows_default
    return os.path.join(HERE, *relative)


def ensure_parent(path: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def ticket_db() -> str:
    return resolve("TICKET_DB_PATH", r"C:\Users\hp\Documents\sample data\vetic_data.db", "data", "vetic_data.db")


def recordings_dir() -> str:
    return resolve("RECORDINGS_DIR", r"C:\Users\hp\Documents\recordings\_Unknown", "recordings")


def outbound_latency_csv() -> str:
    return resolve(
        "LATENCY_CSV_PATH",
        r"C:\Users\hp\Documents\claude_WO_API\livekit_agent\logs\latency_logs_outbound.csv",
        "logs", "latency_logs_outbound.csv",
    )


def inbound_latency_csv() -> str:
    return resolve(
        "INBOUND_LATENCY_CSV_PATH",
        r"C:\Users\hp\Documents\claude_WO_API\livekit_agent\logs\latency_logs_inbound.csv",
        "logs", "latency_logs_inbound.csv",
    )


def dashboard_state(direction: str = "inbound") -> str:
    """Where an agent that tracks its call's stage writes it, read back by
    webcall_server.py for the calling page. Inbound and outbound calls have a
    file each, so one page never shows the other's call. When the agent and the
    console run in separate containers this must point at a volume both mount."""
    if direction == "outbound":
        return resolve("OUTBOUND_DASHBOARD_STATE_PATH", None, "dashboard_state_outbound.json")
    return resolve("DASHBOARD_STATE_PATH", None, "dashboard_state.json")


def env_file() -> str:
    """The .env that webcall_server.py's settings panel edits and the agents
    re-read at call start. Shared the same way as dashboard_state()."""
    return resolve("AGENT_ENV_FILE", None, ".env")
