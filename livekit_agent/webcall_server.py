"""Tiny web-call front-end for the LiveKit Vetic agent.

Serves a one-button page (webcall.html) and mints a LiveKit access token so the
browser can join a fresh room, explicitly dispatching the "vetic_outbound" or
"vetic_inbound" agent (whichever /api/agent/start currently has running) into
that room. When Aarya finishes (its end_call tool fires), the agent leaves the
room and the page detects that and ends the call automatically.

Run:  python webcall_server.py   →  open http://localhost:8080
"""
import asyncio
import datetime
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys

from dotenv import load_dotenv, dotenv_values, set_key
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from livekit import api
from livekit.protocol.agent_dispatch import RoomAgentDispatch
from livekit.protocol.room import RoomConfiguration
import runtime_paths
import vetic_db

load_dotenv()
app = FastAPI()

# --- Deployment switches (all off by default, so a local run is unchanged) ---

# When the agent workers run as their own long-lived processes (one container
# each), this server must not spawn or kill them. /api/agent/* then only
# records which agent the console asked for.
AGENTS_MANAGED_EXTERNALLY = os.environ.get("AGENTS_MANAGED_EXTERNALLY", "").lower() in ("1", "true", "yes")

# This server mints LiveKit tokens and edits agent settings with no login of
# its own. Locally it binds to loopback, which is its only protection. When it
# has to listen on a network, set WEBCALL_SHARED_SECRET: every request must
# then carry it in the X-Webcall-Secret header. The Meridian frontend adds that
# header after checking the user's session, so the console is only reachable
# through a logged-in dashboard.
SHARED_SECRET = os.environ.get("WEBCALL_SHARED_SECRET", "")

# One worker that runs any agent (agent_worker.py) instead of one worker per
# agent. Set to that worker's name ("meridian_agent") where a single process
# serves both the inbound and the outbound agent, as on Vercel: each call then
# names its agent, and for an outbound call its customer, in the dispatch.
CONSOLE_AGENT_WORKER = os.environ.get("CONSOLE_AGENT_WORKER", "").strip()


@app.middleware("http")
async def require_shared_secret(request: Request, call_next):
    if SHARED_SECRET and request.url.path != "/healthz":
        supplied = request.headers.get("x-webcall-secret", "")
        if not hmac.compare_digest(supplied.encode(), SHARED_SECRET.encode()):
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
    return await call_next(request)


@app.get("/healthz")
async def healthz():
    return JSONResponse({"ok": True})

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = runtime_paths.env_file()

# Global to hold the agent subprocess, and which mode it's running as (dynamic /
# scripted / inbound). agent_outbound.py and agent_inbound.py now register under
# distinct agent_names (explicit dispatch), so they could run concurrently, but
# this local test harness still runs one at a time to keep /token's dispatch
# target (see dispatch_agent_name below) unambiguous.
agent_process = None
agent_mode = None

# Where browser call recordings are saved (both sides mixed, named by timestamp).
REC_DIR = runtime_paths.recordings_dir()


def _ffmpeg_exe():
    """Path to an ffmpeg binary — the pip-bundled one (imageio-ffmpeg) or one on PATH."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def _convert_to_mp3(src: str, dst: str):
    exe = _ffmpeg_exe()
    if not exe:
        return False, "ffmpeg not available"
    try:
        subprocess.run(
            [exe, "-y", "-i", src, "-vn", "-ac", "1", "-ar", "44100", "-b:a", "128k", dst],
            check=True, capture_output=True,
        )
        return True, None
    except subprocess.CalledProcessError as e:
        return False, (e.stderr or b"").decode(errors="ignore")[-300:]


@app.post("/recording")
async def save_recording(request: Request):
    """Receive the browser-mixed call audio (caller + Aarya), save it, and convert to mp3.
    This runs AFTER the call has ended (on upload), so it never affects call latency."""
    ts = request.query_params.get("ts") or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    ts = "".join(c for c in ts if c.isalnum() or c in "_-")  # sanitize filename
    os.makedirs(REC_DIR, exist_ok=True)
    data = await request.body()
    webm_path = os.path.join(REC_DIR, f"{ts}.webm")
    with open(webm_path, "wb") as f:
        f.write(data)

    mp3_path = os.path.join(REC_DIR, f"{ts}.mp3")
    ok, err = await asyncio.to_thread(_convert_to_mp3, webm_path, mp3_path)  # off the event loop
    if ok:
        try:
            os.remove(webm_path)  # keep only the mp3
        except OSError:
            pass
        print(f"[recording] saved -> {mp3_path}")
        return JSONResponse({"saved": mp3_path, "format": "mp3", "bytes": len(data)})
    print(f"[recording] mp3 convert failed ({err}); kept {webm_path}")
    return JSONResponse({"saved": webm_path, "format": "webm", "convert_error": err})


_NO_CACHE_HEADERS = {"Cache-Control": "no-store"}


@app.get("/")
async def index():
    """Landing view — the agent selector (Outbound / Inbound)."""
    with open(os.path.join(HERE, "landing.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read(), headers=_NO_CACHE_HEADERS)


@app.get("/outbound")
async def outbound():
    """The existing outbound call console, unchanged — just reachable at its own path now."""
    with open(os.path.join(HERE, "webcall.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read(), headers=_NO_CACHE_HEADERS)


@app.get("/inbound")
async def inbound():
    """Live inbound-call ops dashboard: idle until a caller is identified, then shows
    their record and live phase/category/resolution as agent_inbound.py reports it."""
    with open(os.path.join(HERE, "inbound_dashboard.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read(), headers=_NO_CACHE_HEADERS)


@app.get("/token")
async def token(agent: str | None = None, customer: str | None = None):
    """Mint a token for a brand-new room so each call gets a fresh agent session.

    agent_outbound.py and agent_inbound.py now register under distinct
    agent_names (explicit dispatch), so the room must request the one matching
    whichever worker /api/agent/start currently has running — otherwise no
    agent joins.
    """
    room = "web-call-" + secrets.token_hex(4)
    grant = api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True)
    # Each console names the agent it wants (?agent=inbound|outbound). Without
    # that, fall back to whichever agent /api/agent/start last selected.
    wanted = agent if agent in ("inbound", "outbound") else agent_mode
    room_config = RoomConfiguration(agents=[agent_dispatch(wanted, customer)])
    at = (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity("web-caller")
        .with_name("Web Caller")
        .with_grants(grant)
        .with_room_config(room_config)
    )
    return JSONResponse({"token": at.to_jwt(), "url": os.environ["LIVEKIT_URL"], "room": room})


def agent_dispatch(wanted: str | None, customer: str | None = None) -> RoomAgentDispatch:
    """Which worker a new call asks for. Normally the fixed worker of that
    agent. With CONSOLE_AGENT_WORKER, the shared worker, told which agent to
    run and, for an outbound call, which customer to call: the one the page
    names (`customer`), else the one saved in the console's settings."""
    agent_key = "vetic_inbound" if wanted == "inbound" else "vetic_outbound"
    if not CONSOLE_AGENT_WORKER:
        return RoomAgentDispatch(agent_name=agent_key)
    metadata = {"agent": agent_key}
    if agent_key == "vetic_outbound":
        # An id or a phone number: nothing else belongs in a job's metadata.
        named = "".join(c for c in (customer or "") if c.isalnum() or c in "+-_")[:40]
        customer = named or (dotenv_values(ENV_PATH).get("TEST_CALL_IDENTIFIER")
                             or os.environ.get("TEST_CALL_IDENTIFIER", "")).strip()
        if customer:
            metadata["customer"] = customer
    return RoomAgentDispatch(agent_name=CONSOLE_AGENT_WORKER, metadata=json.dumps(metadata))


# --- Agent Orchestration Endpoints ---

def _stop_agent_process():
    """Terminate the current agent subprocess (if any) and clear tracking globals."""
    global agent_process, agent_mode
    if agent_process is not None and agent_process.poll() is None:
        try:
            agent_process.terminate()
            try:
                agent_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                agent_process.kill()
        except Exception:
            pass
    agent_process = None
    agent_mode = None


@app.get("/api/agent/status")
async def get_agent_status():
    global agent_process, agent_mode
    if AGENTS_MANAGED_EXTERNALLY:
        return JSONResponse({"status": "running", "mode": agent_mode, "managed": "external"})
    if agent_process is None:
        return JSONResponse({"status": "stopped", "mode": None})

    # Check if process is still running
    if agent_process.poll() is None:
        return JSONResponse({"status": "running", "mode": agent_mode})
    else:
        # Process died
        agent_process = None
        agent_mode = None
        return JSONResponse({"status": "stopped", "mode": None})


@app.post("/api/agent/start")
async def start_agent(request: Request):
    global agent_process, agent_mode

    try:
        body = await request.json()
    except Exception:
        body = {}
    mode = body.get("mode", "dynamic")

    if AGENTS_MANAGED_EXTERNALLY:
        if mode == "scripted":
            return JSONResponse(
                {"status": "error", "message": "The scripted agent is not available in this deployment"},
                status_code=400,
            )
        agent_mode = mode
        return JSONResponse({"status": "running", "mode": mode, "message": "Agents run as separate services"})

    if agent_process is not None and agent_process.poll() is None:
        if agent_mode == mode:
            return JSONResponse({"status": "running", "mode": mode, "message": "Agent is already running"})
        # A different agent is running (e.g. inbound while outbound was requested) —
        # only one worker may run at a time (see the global comment above), so swap.
        _stop_agent_process()

    try:
        env = os.environ.copy()
        # Without this, the child's stdout/stderr are block-buffered (redirected to a
        # file, not a tty), so most log lines sit in an in-process buffer and never
        # reach agent_output.log until the process exits — making live debugging via
        # this log effectively blind during an active call.
        env["PYTHONUNBUFFERED"] = "1"
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        # Appended to, not started again: switching between the inbound and the
        # outbound agent used to wipe the log of the call just made.
        log_file = open(os.path.join(HERE, "logs", "agent_output.log"), "a", encoding="utf-8")
        log_file.write(f"\n===== {mode} agent started {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        log_file.flush()

        if mode == "scripted":
            script_path = os.path.join(os.path.dirname(HERE), "script", "scripted_agent.py")
            cmd = [sys.executable, script_path, "dev"]
        elif mode == "inbound":
            cmd = [sys.executable, "agent_inbound.py", "dev"]
        else:
            cmd = [sys.executable, "agent_outbound.py", "dev"]

        agent_process = subprocess.Popen(
            cmd,
            cwd=HERE,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
        )
        agent_mode = mode
        return JSONResponse({"status": "running", "mode": mode, "message": f"{mode.capitalize()} agent started successfully"})
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)


@app.post("/api/agent/stop")
async def stop_agent():
    if AGENTS_MANAGED_EXTERNALLY:
        return JSONResponse({"status": "running", "message": "Agents run as separate services and are not stopped from here"})
    if agent_process is None or agent_process.poll() is not None:
        _stop_agent_process()
        return JSONResponse({"status": "stopped", "message": "Agent is already stopped"})

    try:
        _stop_agent_process()
        return JSONResponse({"status": "stopped", "message": "Agent stopped successfully"})
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

# --- Configuration Endpoints ---

# Keys the browser UI is allowed to read and edit. Everything else in .env
# (API keys, secrets, internal URLs) must never leave this process via
# /api/config. The old code returned the entire .env verbatim and relied on
# webcall.html's own JS to decide what to *render* — but that filtering never
# touched the network response, so every raw secret was sent to any caller of
# this endpoint (including over the ngrok tunnel). Keep this in sync with the
# `allowedKeys` list in webcall.html's loadConfig().
CONFIG_ALLOWED_KEYS = {
    "TEST_CALL_IDENTIFIER",
    "LLM_MODEL",
    "SARVAM_STT_MODEL",
    "SARVAM_STT_LANGUAGE",
    "SARVAM_TTS_MODEL",
    "SARVAM_TARGET_LANG",
    "SARVAM_SPEAKER",
    "SARVAM_SAMPLE_RATE",
    "SARVAM_HIGH_VAD_SENSITIVITY",
    "SARVAM_POSITIVE_SPEECH_THRESHOLD",
    "SARVAM_START_VOLUME_THRESHOLD",
    "SARVAM_MIN_SPEECH_FRAMES",
    "SARVAM_FIRST_TURN_MIN_SPEECH_FRAMES",
    "SARVAM_INTERRUPT_MIN_SPEECH_FRAMES",
    "SARVAM_PRE_SPEECH_PAD_FRAMES",
    "ENABLE_NOISE_CANCEL",
}

@app.get("/api/config")
async def get_config():
    # Read directly from .env file to get current state on disk
    config = dotenv_values(ENV_PATH)
    # A setting the file does not hold is shown as the process has it. Where
    # there is no settings file at all (a hosted console), that is every one.
    shown = {k: config.get(k) or os.environ.get(k) for k in CONFIG_ALLOWED_KEYS}
    return JSONResponse({k: v for k, v in shown.items() if v})

@app.post("/api/config")
async def update_config(request: Request):
    data = await request.json()
    for key, value in data.items():
        if key not in CONFIG_ALLOWED_KEYS:
            continue
        if value is not None:
            set_key(ENV_PATH, key, str(value))

    # Reload environment in the current process so new agent spawns get it
    load_dotenv(ENV_PATH, override=True)
    return JSONResponse({"status": "success", "message": "Configuration updated successfully"})

# --- Inbound live-dashboard state ---
# One-way telemetry file written by agent_inbound.py (see DASHBOARD_STATE_PATH /
# _write_dashboard_state there) — this endpoint just reads it back for the browser.
# Never written to from here, so the dashboard has no path back into the agent.
INBOUND_STATE_PATH = runtime_paths.dashboard_state()
OUTBOUND_STATE_PATH = runtime_paths.dashboard_state("outbound")
_IDLE_STATE = {
    "active": False, "identified": False, "phase": "Idle",
    "category": "", "resolution": "",
    "owner": "", "pet": "", "service": "", "date": "", "clinic": "", "city": "",
    "updated_at": None,
}


def _read_call_state(path: str) -> JSONResponse:
    if not os.path.exists(path):
        return JSONResponse(_IDLE_STATE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return JSONResponse(json.load(f))
    except Exception as e:
        return JSONResponse({**_IDLE_STATE, "error": str(e)})


@app.get("/api/inbound/state")
async def get_inbound_state():
    """Live state of whatever call agent_inbound.py is currently (or most recently) handling."""
    return _read_call_state(INBOUND_STATE_PATH)


@app.get("/api/outbound/state")
async def get_outbound_state():
    """The same for the outbound agent's call: its stage, the complaint category
    and the resolution on offer, for the Call Progress panel on /outbound."""
    return _read_call_state(OUTBOUND_STATE_PATH)


@app.get("/api/room_feed.js")
async def room_feed_script():
    """The pages' reader for what the agent sends through the call (room_feed.py).
    Under /api/ so the dashboard, which forwards only that prefix and the
    console's own pages, passes it on."""
    with open(os.path.join(HERE, "room_feed.js"), encoding="utf-8") as f:
        return Response(f.read(), media_type="text/javascript", headers=_NO_CACHE_HEADERS)


# --- Advanced Data Endpoints ---

@app.get("/api/user_info")
async def get_user_info(identifier: str):
    """Fetch user profile from SQLite for the UI"""
    context = vetic_db.get_user_context(identifier)
    raw_data = vetic_db.get_user_raw(identifier)
    if not context and not raw_data:
        return JSONResponse({"error": "User not found"})
    return JSONResponse({"context_text": context, "raw_data": raw_data})

@app.get("/api/latency")
async def get_latency():
    """Fetch recent latency logs"""
    log_path = os.environ.get("LATENCY_CSV_PATH") or os.path.join(HERE, "logs", "latency_logs_outbound.csv")
    if not os.path.exists(log_path):
        return JSONResponse({"error": "No latency logs found"})
    try:
        with open(log_path, "r") as f:
            lines = f.readlines()
            # Return last 10 logs + header
            header = lines[0] if lines else ""
            logs = lines[-10:] if len(lines) > 1 else []
            return JSONResponse({"header": header, "logs": logs})
    except Exception as e:
        return JSONResponse({"error": str(e)})


def _latency_bucket(v: float) -> str:
    if v < 1.0:
        return "instant"
    if v < 2.5:
        return "acceptable"
    if v < 5.0:
        return "sluggish"
    return "broken"


def _read_latency_stats(log_path: str, recent: int = 40, rolling: int = 20) -> dict:
    """Shared CSV-to-stats reader behind both /api/latency_live (outbound) and
    /api/inbound/latency_live — reads the whole file each time, which is fine at
    these files' current size (~1-2k rows); re-tail from the end instead if it
    ever grows huge."""
    if not os.path.exists(log_path):
        return {"error": f"No latency log at {log_path}", "rows_total": 0}

    import csv as csv_mod
    import statistics
    import time as time_mod

    rows = []
    try:
        with open(log_path, "r", newline="", encoding="utf-8", errors="ignore") as f:
            for r in csv_mod.DictReader(f):
                try:
                    total = float(r["Response_latency_s"])
                except (KeyError, ValueError):
                    continue
                rows.append({
                    "t": r.get("Timestamp", ""),
                    "call_id": r.get("Call_ID", ""),
                    "turn": int(r.get("Turn") or 0),
                    "id": r.get("Speech_ID", ""),
                    "eou": float(r.get("EOU_delay_s") or 0),
                    "tr": float(r.get("Transcription_delay_s") or 0),
                    "llm": float(r.get("LLM_TTFT_s") or 0),
                    "tts": float(r.get("TTS_TTFB_s") or 0),
                    "total": total,
                    "bucket": _latency_bucket(total),
                    # Absent on rows written before token logging was added.
                    "in_tok": int(r.get("Input_Tokens") or 0),
                    "out_tok": int(r.get("Output_Tokens") or 0),
                })
    except Exception as e:
        return {"error": str(e)}

    total_count = len(rows)
    recent_rows = rows[-recent:] if recent > 0 else rows
    rolling_rows = rows[-rolling:] if rolling > 0 else rows
    rolling_totals = [r["total"] for r in rolling_rows]

    rolling_stats = None
    if rolling_totals:
        sorted_vals = sorted(rolling_totals)
        rolling_stats = {
            "count": len(rolling_totals),
            "mean": round(sum(rolling_totals) / len(rolling_totals), 3),
            "p50": round(statistics.median(sorted_vals), 3),
            "p95": round(sorted_vals[max(0, int(len(sorted_vals) * 0.95) - 1)], 3),
        }

    latest = rows[-1] if rows else None
    seconds_since_last = None
    if latest and latest["t"]:
        try:
            last_dt = time_mod.strptime(latest["t"], "%Y-%m-%d %H:%M:%S")
            seconds_since_last = round(time_mod.time() - time_mod.mktime(last_dt), 1)
        except ValueError:
            pass

    return {
        "rows_total": total_count,
        "recent": recent_rows,
        "rolling": rolling_stats,
        "latest": latest,
        "seconds_since_last_turn": seconds_since_last,
        "server_time": time_mod.strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.get("/api/latency_live")
async def get_latency_live(recent: int = 40, rolling: int = 20):
    """Live view over the latency CSV the running OUTBOUND agent (agent_outbound.py)
    writes to (LATENCY_CSV_PATH). Polled by /live and the outbound console every
    couple seconds during a call."""
    log_path = os.environ.get("LATENCY_CSV_PATH") or os.path.join(
        HERE, "logs", "latency_logs_outbound.csv"
    )
    return JSONResponse(_read_latency_stats(log_path, recent, rolling))


@app.get("/api/inbound/latency_live")
async def get_inbound_latency_live(recent: int = 40, rolling: int = 20):
    """Same as /api/latency_live, but reads the INBOUND agent's own latency CSV
    (agent_inbound.py writes to INBOUND_LATENCY_CSV_PATH / logs/latency_logs_inbound.csv)
    so outbound and inbound call metrics never mix."""
    log_path = os.environ.get("INBOUND_LATENCY_CSV_PATH") or os.path.join(
        HERE, "logs", "latency_logs_inbound.csv"
    )
    return JSONResponse(_read_latency_stats(log_path, recent, rolling))


@app.get("/live")
async def live_dashboard():
    """Live-polling latency dashboard — open this in a browser tab during a call."""
    with open(os.path.join(HERE, "live_dashboard.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read())

@app.get("/api/db_stats")
async def get_db_stats():
    """Fetch ChromaDB basic stats"""
    db_path = os.path.join(HERE, "knowledge_db")
    try:
        # Imported here: the knowledge base is large, and a console that runs
        # apart from the agents (a Vercel function) does not carry it.
        import chromadb

        client = chromadb.PersistentClient(path=db_path)
        collection = client.get_collection("vetic_knowledge")
        docs = collection.get()
        return JSONResponse({
            "count": collection.count(),
            "sample_docs": docs["documents"][:5] if docs and "documents" in docs else []
        })
    except Exception as e:
        return JSONResponse({"error": str(e)})

if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("WEBCALL_HOST", "127.0.0.1")
    if host != "127.0.0.1" and not SHARED_SECRET:
        print(
            "[webcall] WARNING: listening on a network interface without WEBCALL_SHARED_SECRET. "
            "Anyone who can reach this port can place calls and change agent settings."
        )
    uvicorn.run(app, host=host, port=int(os.environ.get("WEBCALL_PORT", "8080")))
