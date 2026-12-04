"""Drive dmxingest.py through the chunked protocol with fake adapters."""

import csv
import io
import json
import os
import sys
import types

import pytest

from conftest import APP, load_fixture
from dmx_inventory_lib.client import require_loopback
from dmx_inventory_lib.config import Config
from dmx_inventory_lib.ingest import row_to_object, rows_to_objects
from fakes import FakeKv, FakeSubmit
from test_command import chunk, parse_output

sys.path.insert(0, os.path.join(APP, "lib"))
import dmxingest  # noqa: E402


def csv_body(rows):
    fields = sorted({k for r in rows for k in r})
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def run_ingest(args, rows, tmp_path, split=False):
    searchinfo = {
        "args": args, "raw_args": args, "session_key": "SESSIONKEY", "splunkd_uri": "https://127.0.0.1:8089",
        "sid": "sid1", "app": "search", "owner": "admin", "username": "admin",
        "search": "| dmxingest " + " ".join(args), "command": "dmxingest", "dispatch_dir": str(tmp_path),
        "splunk_version": "10.2.0", "earliest_time": "0", "latest_time": "0", "server_name": "sh1",
        "maxresultrows": 50000, "auth_token": "",
    }
    data = chunk({"action": "getinfo", "preview": False, "searchinfo": searchinfo})
    if split and len(rows) > 1:
        data += chunk({"action": "execute", "finished": False}, csv_body(rows[:1]))
        data += chunk({"action": "execute", "finished": True}, csv_body(rows[1:]))
    else:
        data += chunk({"action": "execute", "finished": True}, csv_body(rows) if rows else "")
    stdout = io.BytesIO()
    try:
        dmxingest.DmxIngestCommand().process(["dmxingest.py"], io.BytesIO(data), stdout)
    except SystemExit:
        pass
    return parse_output(stdout.getvalue())


@pytest.fixture
def fake(monkeypatch):
    state = {"submit": FakeSubmit(), "kv": {}}

    def connect(uri, session_key=None, bearer_token=None, timeout=60):
        require_loopback(uri)
        return object()

    monkeypatch.setattr(dmxingest, "sa", types.SimpleNamespace(
        connect=connect, make_submit=lambda service, index: state["submit"],
        KvCollection=lambda service, name: state["kv"].setdefault(name, FakeKv())))
    monkeypatch.setattr(dmxingest, "load_config", lambda service: Config())
    return state


def raw_rows(name):
    items = load_fixture(name)
    items = items if isinstance(items, list) else items["items"]
    return [{"_raw": json.dumps(i)} for i in items], items


def test_ingest_raw_json_rows_writes_like_dmxcollect(fake, tmp_path):
    rows, items = raw_rows("pipelines.json")
    out = run_ingest(["object_type=pipelines"], rows, tmp_path)
    assert out[0]["status"] == "ok" and out[0]["method"] == "spl search results"
    ingested = [i for i in items if str(i.get("runtime", "INGEST")).upper() != "EDGE"]
    assert int(out[0]["object_count"]) == len(fake["submit"].events("dmx:pipeline")) <= len(ingested)
    event = fake["submit"].events("dmx:collector")[0]
    assert event["auth_mode"] == "search_results" and event["method"] == "spl search results"
    assert "SUPERSECRETVALUE" not in fake["submit"].raw()
    assert set(fake["kv"]) == {"dmx_pipelines_current", "dmx_collector_state"}


def test_ingest_across_chunks_and_removal_on_second_run(fake, tmp_path):
    rows, _ = raw_rows("destinations.json")
    first = run_ingest(["object_type=destinations"], rows, tmp_path, split=True)
    assert int(first[0]["object_count"]) == len(rows)
    second = run_ingest(["object_type=destinations"], rows[:-1], tmp_path)
    assert second[0]["removed"] == "1" and second[0]["added"] == "0"


def test_empty_input_writes_nothing_unless_allowed(fake, tmp_path):
    out = run_ingest(["object_type=pipelines"], [], tmp_path)
    assert out[0]["status"] == "error" and "no input rows" in out[0]["error"]
    assert fake["submit"].posts == [] and fake["kv"] == {}
    out = run_ingest(["object_type=pipelines", "allow_empty=t"], [], tmp_path)
    assert out[0]["status"] == "ok" and out[0]["object_count"] == "0"


def test_dry_run_and_flat_rows(fake, tmp_path):
    rows = [{"id": "d1", "name": "s3 archive", "type": "s3", "splunk_server": "sh1", "_time": "1",
             "config": '{"bucket": "b", "secretAccessKey": "SUPERSECRETVALUE"}'}]
    out = run_ingest(["object_type=destinations", "dry_run=t"], rows, tmp_path)
    assert out[0]["object_id"] == "d1" and "SUPERSECRETVALUE" not in repr(out)
    assert out[0]["method"] == "spl search results"
    assert fake["submit"].posts == [] and fake["kv"] == {}


def test_row_to_object():
    assert row_to_object({"_raw": '{"id": 1}', "x": "y"}) == {"id": 1}
    assert row_to_object({"_raw": "not json", "id": "a", "eai:acl": "x", "splunk_server": "s", "empty": ""}) == {"id": "a"}
    assert row_to_object({"tags": ["a", '{"k": 1}'], "spl2": "{ not json"}) == {"tags": ["a", {"k": 1}], "spl2": "{ not json"}
    assert rows_to_objects([{"_time": "1"}, {"id": "x"}]) == [{"id": "x"}]
