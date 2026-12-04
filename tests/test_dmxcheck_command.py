"""Drive dmxcheck.py through the chunked protocol with fake adapters."""

import io
import os
import sys
import types

import pytest

from conftest import APP, load_fixture
from dmx_inventory_lib.client import require_loopback
from dmx_inventory_lib.config import Config
from fakes import FakeApi
from test_command import chunk, parse_output
from test_connection_check import routes

sys.path.insert(0, os.path.join(APP, "lib"))
import dmxcheck  # noqa: E402


def run_check(args, tmp_path):
    searchinfo = {
        "args": args, "raw_args": args, "session_key": "SESSIONKEY", "splunkd_uri": "https://127.0.0.1:8089",
        "sid": "sid1", "app": "search", "owner": "admin", "username": "admin",
        "search": "| dmxcheck " + " ".join(args), "command": "dmxcheck", "dispatch_dir": str(tmp_path),
        "splunk_version": "10.2.0", "earliest_time": "0", "latest_time": "0", "server_name": "sh1",
        "maxresultrows": 50000, "auth_token": "",
    }
    stdin = io.BytesIO(chunk({"action": "getinfo", "preview": False, "searchinfo": searchinfo})
                       + chunk({"action": "execute", "finished": True}))
    stdout = io.BytesIO()
    try:
        dmxcheck.DmxCheckCommand().process(["dmxcheck.py"], stdin, stdout)
    except SystemExit:
        pass
    return parse_output(stdout.getvalue())


@pytest.fixture
def fake(monkeypatch):
    state = {"token": "TOKEN", "connect": [], "config": Config(), "api": FakeApi(routes())}

    def connect(uri, session_key=None, bearer_token=None, timeout=60):
        require_loopback(uri)
        state["connect"].append(bearer_token or session_key)
        return bearer_token or session_key

    monkeypatch.setattr(dmxcheck, "sa", types.SimpleNamespace(
        connect=connect, make_http_get=lambda service: state["api"],
        read_token=lambda service, realm, name: state["token"]))
    monkeypatch.setattr(dmxcheck, "load_config", lambda service: state["config"])
    return state


def test_runs_all_checks_with_token(fake, tmp_path):
    rows = run_check([], tmp_path)
    by = {r["check"]: r for r in rows}
    assert by["summary"]["result"] == "pass"
    assert by["list_pipelines"]["auth_mode"] == "service_account_token"
    assert fake["connect"] == ["SESSIONKEY", "TOKEN"]
    assert all(set(r) <= set(dmxcheck.FIELDS) for r in rows)


def test_options(fake, tmp_path):
    rows = run_check(["types=pipelines", "openapi=f"], tmp_path)
    checks = [r["check"] for r in rows]
    assert "list_pipelines" in checks and "list_destinations" not in checks and "openapi" not in checks


def test_no_token_no_fallback(fake, tmp_path):
    fake["token"] = None
    fake["config"] = Config({"collector": {"allow_session_key_fallback": "false"}})
    rows = run_check([], tmp_path)
    assert len(rows) == 1 and rows[0]["result"] == "fail" and "no service-account token" in rows[0]["detail"]
    # Running as yourself still works.
    rows = run_check(["auth=current_user"], tmp_path)
    assert {r["check"]: r for r in rows}["summary"]["result"] == "pass"


def test_current_user_never_reads_token(fake, tmp_path):
    def boom(*args):
        raise AssertionError("token read")
    fake["config"] = Config({"collector": {"auth": "current_user"}})
    import dmxcheck as mod
    mod.sa.read_token = boom
    rows = run_check([], tmp_path)
    assert rows[0]["auth_mode"] == "current_user" and fake["connect"] == ["SESSIONKEY"]


def test_bad_auth_value_rejected(fake, tmp_path):
    rows = run_check(["auth=root"], tmp_path)
    assert not any(r.get("check") == "summary" for r in rows)


def test_bad_types_is_a_row(fake, tmp_path):
    rows = run_check(["types=pipes"], tmp_path)
    assert rows[0]["check"] == "dmxcheck" and "unknown type" in rows[0]["detail"]


def test_methods_option_appends_matrix(fake, tmp_path):
    rows = run_check(["methods=t", "types=pipelines"], tmp_path)
    checks = [r["check"] for r in rows]
    assert checks.count("method") == 6 and checks[-1] == "recommended"
    assert checks.index("summary") < checks.index("method")
    assert [int(r["step"]) for r in rows] == list(range(1, len(rows) + 1))
    assert "token + user=svc_dmx (documented)" in rows[checks.index("method")]["detail"]
    assert "method" not in [r["check"] for r in run_check([], tmp_path)]


def test_methods_without_token_uses_session_only(fake, tmp_path):
    fake["token"] = None
    rows = run_check(["methods=t", "types=pipelines"], tmp_path)
    assert [r["check"] for r in rows].count("method") == 3
    assert all(r["detail"].startswith("session") for r in rows if r["check"] == "method")
