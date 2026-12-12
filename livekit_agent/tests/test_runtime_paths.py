"""Unit tests for runtime_paths.py. No dependencies beyond pytest."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import runtime_paths  # noqa: E402

ALL_VARS = [
    "TICKET_DB_PATH", "RECORDINGS_DIR", "LATENCY_CSV_PATH",
    "INBOUND_LATENCY_CSV_PATH", "DASHBOARD_STATE_PATH", "OUTBOUND_DASHBOARD_STATE_PATH", "AGENT_ENV_FILE",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)


def test_environment_variable_always_wins(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setenv("TICKET_DB_PATH", "/somewhere/else.db")
    assert runtime_paths.ticket_db() == "/somewhere/else.db"


def test_empty_environment_variable_counts_as_unset(monkeypatch):
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setenv("RECORDINGS_DIR", "")
    assert runtime_paths.recordings_dir() == os.path.join(runtime_paths.HERE, "recordings")


def test_defaults_off_windows_stay_inside_the_project(monkeypatch):
    monkeypatch.setattr(os, "name", "posix")
    here = runtime_paths.HERE
    assert runtime_paths.ticket_db() == os.path.join(here, "data", "vetic_data.db")
    assert runtime_paths.recordings_dir() == os.path.join(here, "recordings")
    assert runtime_paths.outbound_latency_csv() == os.path.join(here, "logs", "latency_logs_outbound.csv")
    assert runtime_paths.inbound_latency_csv() == os.path.join(here, "logs", "latency_logs_inbound.csv")
    # None of the original machine's Windows paths may leak through. (Checking
    # for any "C:" failed on a Windows checkout, whose own project path is on C:.)
    for path in (runtime_paths.ticket_db(), runtime_paths.recordings_dir()):
        assert "Users\\hp" not in path and "sample data" not in path


def test_windows_keeps_the_original_machine_defaults(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    assert runtime_paths.ticket_db() == r"C:\Users\hp\Documents\sample data\vetic_data.db"
    assert runtime_paths.recordings_dir() == r"C:\Users\hp\Documents\recordings\_Unknown"
    assert runtime_paths.outbound_latency_csv().endswith(r"logs\latency_logs_outbound.csv")


@pytest.mark.parametrize("os_name", ["nt", "posix"])
def test_shared_files_default_next_to_the_code_on_every_platform(monkeypatch, os_name):
    # These never had a machine-specific default, and the agents and the
    # console must agree on them.
    monkeypatch.setattr(os, "name", os_name)
    assert runtime_paths.dashboard_state() == os.path.join(runtime_paths.HERE, "dashboard_state.json")
    assert runtime_paths.dashboard_state("outbound") == os.path.join(
        runtime_paths.HERE, "dashboard_state_outbound.json",
    )
    monkeypatch.setenv("OUTBOUND_DASHBOARD_STATE_PATH", "/shared/outbound.json")
    assert runtime_paths.dashboard_state("outbound") == "/shared/outbound.json"
    assert runtime_paths.dashboard_state() == os.path.join(runtime_paths.HERE, "dashboard_state.json")
    assert runtime_paths.env_file() == os.path.join(runtime_paths.HERE, ".env")


def test_ensure_parent_creates_missing_directories(tmp_path):
    target = tmp_path / "a" / "b" / "log.csv"
    runtime_paths.ensure_parent(str(target))
    assert target.parent.is_dir()
    runtime_paths.ensure_parent("bare-filename.csv")  # no parent: must not raise
