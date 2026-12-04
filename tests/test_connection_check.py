"""Connection test checks (| dmxcheck) against an in-memory DMX API."""

import json

import pytest

from conftest import load_fixture
from dmx_inventory_lib import connection_check as cc
from dmx_inventory_lib.config import Config
from fakes import FakeApi

BASE = "/servicesNS/svc_dmx/dmx/v1/data/"
OPENAPI = "/servicesNS/svc_dmx/dmx/openapi/v1"
ALL_CAPS = ["search", "edit_data_management_pipeline", "edit_data_management_pipeline_job",
            "edit_datasets", "edit_spl2_datasets"]


def entry(content):
    return {"entry": [{"name": "x", "content": content}]}


def routes(**overrides):
    r = {
        "/services/server/info": entry({"version": "10.2.2510.24"}),
        "/services/authentication/current-context": entry(
            {"username": "svc_dmx", "roles": ["sc_admin"], "capabilities": ALL_CAPS}),
        "/services/apps/local/dmx": entry({"version": "10.2.2510", "disabled": False}),
        OPENAPI: load_fixture("openapi.json"),
        BASE + "pipelines": load_fixture("pipelines.json"),
        BASE + "destinations": load_fixture("destinations.json"),
    }
    r.update(overrides)
    return {k: v for k, v in r.items() if v is not None}


def run(api, types=("pipelines", "destinations"), auth="service_account_token", **kw):
    rows = cc.run_checks(api, Config(), auth, list(types), clock=lambda: 0.0, **kw)
    return rows, {r["check"]: r for r in rows}


def test_all_pass():
    api = FakeApi(routes())
    rows, by = run(api)
    assert by["summary"]["result"] == "pass", rows
    assert by["identity"]["detail"].startswith("user=svc_dmx roles=sc_admin")
    assert by["list_pipelines"]["result"] == "pass"
    assert "total=3" in by["list_pipelines"]["detail"]
    assert by["openapi"]["result"] == "pass"
    ops = [r["target"] for r in rows if r["check"] == "openapi_get"]
    assert "/v1/data/pipelines/{pipelineId}/status" in ops
    assert [r["step"] for r in rows] == list(range(1, len(rows) + 1))
    # List checks ask for a single object.
    list_call = [p for path, p in api.calls if path == BASE + "pipelines"][0]
    assert list_call["count"] == 1 and list_call["offset"] == 0


def test_only_gets_and_no_secrets_in_rows():
    rows, _ = run(FakeApi(routes()))
    assert "SUPERSECRETVALUE" not in json.dumps(rows)


def test_session_fallback_and_missing_capability_warn():
    api = FakeApi(routes(**{"/services/authentication/current-context": entry(
        {"username": "admin", "roles": ["sc_admin"], "capabilities": ["edit_datasets"]})}))
    api.routes[OPENAPI.replace("svc_dmx", "admin")] = load_fixture("openapi.json")
    api.routes[BASE.replace("svc_dmx", "admin") + "pipelines"] = load_fixture("pipelines.json")
    rows, by = run(api, types=["pipelines"], auth="current_user")
    assert by["credentials"]["result"] == "pass" and by["credentials"]["target"] == "current user"
    assert by["identity"]["result"] == "warn"
    assert "edit_data_management_pipeline_job" in by["identity"]["detail"]
    assert by["list_pipelines"]["result"] == "pass"
    assert by["summary"]["result"] == "warn"


def test_http_errors_are_explained():
    api = FakeApi(routes(**{BASE + "pipelines": (403, {"messages": []}), OPENAPI: None}))
    _, by = run(api)
    assert by["list_pipelines"]["result"] == "fail" and by["list_pipelines"]["http_status"] == 403
    assert "forbidden" in by["list_pipelines"]["detail"]
    assert by["openapi"]["result"] == "fail" and "404" in by["openapi"]["detail"]
    assert by["list_destinations"]["result"] == "pass"
    assert by["summary"]["result"] == "fail"


def test_unrecognised_shape_and_transport_error():
    def boom(params):
        raise TimeoutError("timed out")
    api = FakeApi(routes(**{BASE + "pipelines": {"weird": 1}, BASE + "destinations": boom}))
    _, by = run(api, include_openapi=False)
    assert "reachable, but unrecognised response shape" in by["list_pipelines"]["detail"]
    assert by["list_destinations"]["detail"].startswith("request failed: TimeoutError")
    assert "openapi" not in by


def test_identity_failure_skips_user_paths():
    api = FakeApi(routes(**{"/services/authentication/current-context": (401, {})}))
    _, by = run(api)
    assert by["identity"]["result"] == "fail" and "token rejected" in by["identity"]["detail"]
    assert by["openapi"]["result"] == "skip" and by["list_pipelines"]["result"] == "skip"


def test_dmx_app_missing_or_old():
    _, by = run(FakeApi(routes(**{"/services/apps/local/dmx": None})), types=[])
    assert by["dmx_app"]["result"] == "fail" and "not found on this search head" in by["dmx_app"]["detail"]
    _, by = run(FakeApi(routes(**{"/services/apps/local/dmx": entry({"version": "10.0.2503"})})), types=[])
    assert by["dmx_app"]["result"] == "fail" and "below the documented minimum" in by["dmx_app"]["detail"]


@pytest.mark.parametrize("version,result", [
    ("10.2.2510.24", "pass"), ("10.2.2510.23", "fail"), ("10.1.2507.29", "pass"),
    ("10.6.2607.1", "pass"), ("10.7.1", "pass"), ("9.3.2408.104", "fail"), ("", "warn"),
])
def test_cloud_version(version, result):
    assert cc.cloud_version_result(version)[0] == result


def test_fetch_openapi_validates():
    good = FakeApi({OPENAPI: load_fixture("openapi.json")})
    status, text, error = cc.fetch_openapi(good, OPENAPI)
    assert status == 200 and error is None and json.loads(text)["paths"]
    assert cc.fetch_openapi(FakeApi({OPENAPI: {"x": 1}}), OPENAPI)[2].endswith("without OpenAPI 'paths'")
    assert "HTTP 404" in cc.fetch_openapi(FakeApi({}), OPENAPI)[2]


def test_openapi_path_config():
    assert Config().openapi_path("a b") == "/servicesNS/a%20b/dmx/openapi/v1"
    with pytest.raises(ValueError):
        Config().openapi_path(None)
    assert Config({"api": {"openapi_path": "/x/openapi"}}).openapi_path(None) == "/x/openapi"
