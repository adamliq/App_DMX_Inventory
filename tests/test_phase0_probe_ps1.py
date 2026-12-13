"""Run scripts/phase0_probe.ps1 against the fake splunkd. Skipped without PowerShell."""

import copy
import json
import os
import shutil
import subprocess

import pytest

from conftest import FIXTURES, ROOT, load_fixture
from test_splunk_adapters import splunkd  # noqa: F401  (fixture)

# DMX_TEST_PWSH=powershell runs these under Windows PowerShell 5.1 instead of pwsh 7.
PWSH = shutil.which(os.environ.get("DMX_TEST_PWSH", "pwsh"))
pytestmark = pytest.mark.skipif(PWSH is None, reason="PowerShell not installed")
SCRIPT = os.path.join(ROOT, "scripts", "phase0_probe.ps1")


def probe(splunkd, out_dir, *args):  # noqa: F811
    env = dict(os.environ, SPLUNK_TOKEN="DMXTOKEN")
    env.pop("SPLUNK_STACK", None)
    cmd = [PWSH, "-NoProfile", "-NonInteractive", "-File", SCRIPT,
           "-BaseUrl", splunkd["uri"], "-OutDir", str(out_dir), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)


def load_dmx(splunkd):  # noqa: F811
    dmx = {t: load_fixture(t + ".json") for t in ("pipelines", "destinations")}
    items = dmx["pipelines"]["items"]
    items[0]["runtime"], items[1]["runtime"], items[2]["runtime"] = "INGEST", "INGEST", "EDGE"
    splunkd["dmx"] = dmx


def summary_of(tmp_path):
    return json.loads((tmp_path / "summary.json").read_text())


def test_probe_with_openapi(splunkd, tmp_path):  # noqa: F811
    load_dmx(splunkd)
    splunkd["openapi"] = load_fixture("openapi.json")
    proc = probe(splunkd, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    s = summary_of(tmp_path)
    assert s["server"]["version"] == "10.2.2510.24" and s["server"]["dmx_api_minimum"] == "ok"
    assert s["identity"]["username"] == "svc_dmx" and s["identity"]["roles"] == ["sc_admin"]
    assert s["identity"]["documented_capabilities"] == {
        "edit_data_management_pipeline": True, "edit_data_management_pipeline_job": False,
        "edit_datasets": True, "edit_spl2_datasets": True}
    assert s["dmx_app"]["version"] == "10.2.2510"
    ops = {o["operation"] for o in s["openapi"]["get_operations"]}
    assert ops == {"listPipelines", "getPipeline", "getPipelineStatus", "listDestinations"}
    assert s["resource_base"] == "/servicesNS/svc_dmx/dmx/v1/data"  # only the part after /data is appended
    assert {o["resource"] for o in s["openapi"]["get_operations"]} == {
        "/pipelines", "/pipelines/{pipelineId}", "/pipelines/{pipelineId}/status", "/destinations"}
    assert (tmp_path / "openapi.json").exists()

    pipes = s["endpoints"]["pipelines"]
    assert pipes["ok"] and pipes["total"] == 3 and pipes["pagination"] == "offset honoured"
    assert pipes["id_field"] == "id" and pipes["runtime_counts"] == {"INGEST": 2}
    assert pipes["spl2_in_list"]["field"] == "spl2"
    assert s["endpoints"]["destinations"]["ok"]

    detail = s["objects"]["pipelines.detail"]
    assert detail["ok"] and detail["path"] == "/servicesNS/svc_dmx/dmx/v1/data/pipelines/p-001"
    assert detail["spl2"]["field"] == "spl2" and detail["runtime_field"] == "runtime"
    assert s["objects"]["pipelines.status"]["ok"]
    assert "DMXTOKEN" not in proc.stdout + proc.stderr
    # Only GET requests were made.
    assert {m for m, _, _ in splunkd["requests"]} == {"GET"}


def test_probe_spec_without_prefix(splunkd, tmp_path):  # noqa: F811
    load_dmx(splunkd)
    spec = load_fixture("openapi.json")
    spec["paths"] = {k.replace("/v1/data", ""): v for k, v in spec["paths"].items()}
    splunkd["openapi"] = spec
    proc = probe(splunkd, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    s = summary_of(tmp_path)
    assert s["resource_base"] == "/servicesNS/svc_dmx/dmx/v1/data"
    assert s["objects"]["pipelines.status"]["path"] == "/servicesNS/svc_dmx/dmx/v1/data/pipelines/p-001/status"


def test_probe_spec_with_contract_prefix(splunkd, tmp_path):  # noqa: F811
    """The real contract lists paths under /servicesNS/{user}/{app}/dms/v1alpha1/data."""
    load_dmx(splunkd)
    spec = load_fixture("openapi.json")
    spec["paths"] = {k.replace("/v1/data", "/servicesNS/{user}/{app}/dms/v1alpha1/data"): v
                     for k, v in spec["paths"].items()}
    splunkd["openapi"] = spec
    proc = probe(splunkd, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    s = summary_of(tmp_path)
    assert s["resource_base"] == "/servicesNS/svc_dmx/dmx/v1/data"
    assert s["endpoints"]["pipelines"]["ok"] and s["endpoints"]["destinations"]["ok"]
    assert s["objects"]["pipelines.detail"]["path"] == "/servicesNS/svc_dmx/dmx/v1/data/pipelines/p-001"
    assert s["objects"]["pipelines.status"]["path"] == "/servicesNS/svc_dmx/dmx/v1/data/pipelines/p-001/status"


def test_probe_spec_as_yaml(splunkd, tmp_path):  # noqa: F811
    """Splunk documents the contract as YAML; the probe scans it without a YAML parser."""
    load_dmx(splunkd)
    with open(os.path.join(FIXTURES, "openapi.yaml"), encoding="utf-8") as f:
        splunkd["openapi"] = f.read()
    proc = probe(splunkd, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    s = summary_of(tmp_path)
    assert s["openapi"]["format"] == "yaml" and s["openapi"]["version"] == "v1alpha1"
    assert {o["operation"] for o in s["openapi"]["get_operations"]} == {
        "listPipelines", "getPipeline", "getPipelineStatus", "listDestinations"}
    assert (tmp_path / "openapi.yaml").exists()
    assert s["endpoints"]["pipelines"]["ok"] and s["endpoints"]["destinations"]["ok"]
    assert s["objects"]["pipelines.status"]["path"] == "/servicesNS/svc_dmx/dmx/v1/data/pipelines/p-001/status"


def test_probe_without_openapi_falls_back(splunkd, tmp_path):  # noqa: F811
    load_dmx(splunkd)
    proc = probe(splunkd, tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    s = summary_of(tmp_path)
    assert s["openapi"]["http_status"] == 404
    assert set(s["endpoints"]) == {"pipelines", "destinations"}
    assert s["objects"]["pipelines.detail"]["ok"]


def test_probe_scrubs_secrets(splunkd, tmp_path):  # noqa: F811
    splunkd["dmx"] = {"destinations": load_fixture("destinations.json")}
    proc = probe(splunkd, tmp_path, "-SkipOpenApi", "-Resources", "destinations", "-PageSize", "10")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SUPERSECRETVALUE" in (tmp_path / "destinations.json").read_text()  # raw stays local
    scrubbed = json.loads((tmp_path / "destinations.scrubbed.json").read_text())
    text = json.dumps(scrubbed)
    for secret in ("SUPERSECRETVALUE", "TOKENVALUE", "AKIAEXAMPLE", "HECTOKENVALUE"):
        assert secret not in text
    assert scrubbed["items"][2]["settings"]["bucket"] == "corp-archive"  # non-secrets kept
    assert summary_of(tmp_path)["endpoints"]["destinations"]["redactions"] == 4
    # Without OpenAPI, the probe tries <resource>/{id} for the first object; that is scrubbed too.
    assert (tmp_path / "destinations.detail.scrubbed.json").exists()


def test_probe_resources_comma_list(splunkd, tmp_path):  # noqa: F811
    load_dmx(splunkd)
    proc = probe(splunkd, tmp_path, "-SkipOpenApi", "-Resources", "pipelines,destinations")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert set(summary_of(tmp_path)["endpoints"]) == {"pipelines", "destinations"}


def test_probe_reports_missing_endpoint(splunkd, tmp_path):  # noqa: F811
    splunkd["dmx"] = {}
    proc = probe(splunkd, tmp_path, "-SkipOpenApi", "-Resources", "pipelines")
    assert proc.returncode == 1
    assert "404" in proc.stdout and "-DataPrefix" in proc.stdout
    assert summary_of(tmp_path)["endpoints"]["pipelines"]["ok"] is False


def test_probe_stops_on_bad_connection(tmp_path):
    env = dict(os.environ, SPLUNK_TOKEN="x")
    proc = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", SCRIPT, "-BaseUrl",
                           "http://127.0.0.1:9", "-OutDir", str(tmp_path), "-TimeoutSec", "5"],
                          capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 1 and "No HTTP response" in proc.stdout
