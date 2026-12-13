"""scripts/dmx_collect_remote.py: collection from outside Splunk."""

import io
import json
import os
import shutil
import sys

import pytest

from conftest import FIXTURES, ROOT, load_fixture
from test_splunk_adapters import splunkd  # noqa: F401  (fixture: fake splunkd over HTTP)

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dmx_collect_remote as remote  # noqa: E402


def run(args, monkeypatch, token="DMXTOKEN", hec=None):
    monkeypatch.setenv("SPLUNK_TOKEN", token) if token else monkeypatch.delenv("SPLUNK_TOKEN", raising=False)
    monkeypatch.setenv("DMX_HEC_TOKEN", hec) if hec else monkeypatch.delenv("DMX_HEC_TOKEN", raising=False)
    out = io.StringIO()
    code = remote.main(args, out)
    return code, out.getvalue()


def events(posts, sourcetype):
    return [json.loads(line) for query, body in posts if query["sourcetype"] == [sourcetype]
            for line in body.splitlines()]


def test_api_to_splunk_and_kv(splunkd, monkeypatch):  # noqa: F811
    splunkd["dmx"] = {t: load_fixture(t + ".json") for t in ("pipelines", "destinations")}
    code, out = run(["--base-url", splunkd["uri"]], monkeypatch)
    assert code == 0 and "status: success" in out
    assert len(events(splunkd["submitted"], "dmx:pipeline")) == 3
    collector_event = events(splunkd["submitted"], "dmx:collector")[0]
    assert collector_event["auth_mode"] == "remote_token"
    assert collector_event["method"] == "remote: token + user"
    assert splunkd["submitted"][0][0]["source"] == ["dmx_collect_remote"]
    assert set(splunkd["kv"]["dmx_pipelines_current"]) == {"p-001", "p-002", "p-003"}
    assert "lock" not in splunkd["kv"]["dmx_collector_state"]
    assert "SUPERSECRETVALUE" not in json.dumps(splunkd["submitted"])
    assert {a for _, _, a in splunkd["requests"]} == {"Bearer DMXTOKEN"}
    # Second run: nothing changed.
    before = len(events(splunkd["submitted"], "dmx:change"))
    assert run(["--base-url", splunkd["uri"]], monkeypatch)[0] == 0
    assert len(events(splunkd["submitted"], "dmx:change")) == before


def test_dry_run_writes_nothing(splunkd, monkeypatch):  # noqa: F811
    splunkd["dmx"] = {"pipelines": load_fixture("pipelines.json")}
    code, out = run(["--base-url", splunkd["uri"], "--types", "pipelines", "--dry-run"], monkeypatch)
    rows = [json.loads(line) for line in out.splitlines()]
    assert code == 0 and {r["object_type"] for r in rows} == {"pipeline"}
    assert splunkd["submitted"] == [] and splunkd["kv"] == {}


def test_failed_fetch_exits_1_and_keeps_baseline(splunkd, monkeypatch):  # noqa: F811
    splunkd["dmx"] = {"pipelines": load_fixture("pipelines.json")}
    assert run(["--base-url", splunkd["uri"], "--types", "pipelines"], monkeypatch)[0] == 0
    baseline = dict(splunkd["kv"]["dmx_pipelines_current"])
    splunkd["dmx"] = {}
    code, out = run(["--base-url", splunkd["uri"], "--types", "pipelines"], monkeypatch)
    assert code == 1 and "status: failed" in out
    assert splunkd["kv"]["dmx_pipelines_current"] == baseline


def test_files_in_files_out_no_network(tmp_path, monkeypatch):
    src = tmp_path / "exports"
    src.mkdir()
    for name in ("pipelines.json", "destinations.json"):
        shutil.copy(os.path.join(FIXTURES, name), src / name)
    args = ["--from-dir", str(src), "--output", "files", "--out-dir", str(tmp_path / "out"),
            "--state", "file", "--state-file", str(tmp_path / "state.json")]
    code, out = run(args, monkeypatch, token=None)
    assert code == 0, out
    lines = (tmp_path / "out" / "dmx_pipeline.ndjson").read_text().splitlines()
    assert len(lines) == 3 and json.loads(lines[0])["object_type"] == "pipeline"
    assert "SUPERSECRETVALUE" not in "".join(p.read_text() for p in (tmp_path / "out").iterdir())
    health = json.loads((tmp_path / "out" / "dmx_collector.ndjson").read_text().splitlines()[0])
    assert health["method"] == "remote: files" and health["status"] == "success"
    # Second run from the same files: no changes; a removed file entry is detected.
    assert run(args, monkeypatch, token=None)[0] == 0
    changes = (tmp_path / "out" / "dmx_change.ndjson").read_text().splitlines()
    items = load_fixture("destinations.json")
    items = items if isinstance(items, list) else items["items"]
    (src / "destinations.json").write_text(json.dumps(items[:-1]))
    assert run(args, monkeypatch, token=None)[0] == 0
    after = [json.loads(l) for l in (tmp_path / "out" / "dmx_change.ndjson").read_text().splitlines()]
    assert len(after) == len(changes) + 1 and after[-1]["change_type"] == "removed"


def test_missing_file_is_partial_not_removal(tmp_path, monkeypatch):
    src = tmp_path / "exports"
    src.mkdir()
    shutil.copy(os.path.join(FIXTURES, "pipelines.json"), src / "pipelines.json")
    args = ["--from-dir", str(src), "--output", "files", "--out-dir", str(tmp_path / "out"),
            "--state", "file", "--state-file", str(tmp_path / "state.json")]
    code, out = run(args, monkeypatch, token=None)
    assert code == 1 and "status: partial" in out and "no data supplied for destinations" in out


def test_hec_output_with_file_state(splunkd, tmp_path, monkeypatch):  # noqa: F811
    src = tmp_path / "exports"
    src.mkdir()
    shutil.copy(os.path.join(FIXTURES, "pipelines.json"), src / "pipelines.json")
    args = ["--from-dir", str(src), "--types", "pipelines", "--output", "hec", "--hec-url", splunkd["uri"],
            "--state", "file", "--state-file", str(tmp_path / "state.json")]
    code, out = run(args, monkeypatch, token=None, hec="HECTOKEN")
    assert code == 0, out
    assert len(events(splunkd["hec"], "dmx:pipeline")) == 3
    channels = set(splunkd["hec_channels"])  # one channel per run, for tokens with indexer acknowledgment
    assert len(channels) == 1 and len(channels.pop()) == 36
    assert splunkd["submitted"] == []
    with pytest.raises(RuntimeError, match="HEC submit failed: HTTP 403"):
        run(args, monkeypatch, token=None, hec="WRONG")


def test_refuses_plain_http_to_remote_hosts_and_missing_token(monkeypatch):
    with pytest.raises(ValueError, match="only https"):
        remote.Http("http://stack.splunkcloud.com:8089", "Bearer x")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit, match="SPLUNK_TOKEN is not set"):
        run(["--stack", "mystack", "--dry-run"], monkeypatch, token=None)
    assert remote.management_url(remote.parse_args(["--stack", "mystack"])) == "https://mystack.splunkcloud.com:8089"
