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
        BASE + "pipelines/p-001": {"id": "p-001", "spl2": "$pipeline = | from $source | into $destination;"},
        BASE + "pipelines/p-001/status": {"status": "APPLIED"},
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


def _ctx(user):
    return {"/services/authentication/current-context": entry(
        {"username": user, "roles": ["sc_admin"], "capabilities": ALL_CAPS})}


def methods(clients, types=("pipelines",), config=None):
    rows = cc.run_method_checks(clients, config or Config(), list(types), clock=lambda: 0.0)
    return rows, [r for r in rows if r["check"] == "method"], rows[-1]


def test_methods_documented_one_wins():
    token = FakeApi(dict(_ctx("svc_dmx"), **{OPENAPI: load_fixture("openapi.json"),
                                             BASE + "pipelines": load_fixture("pipelines.json")}))
    session = FakeApi(_ctx("admin"))  # session reaches nothing
    rows, m, rec = methods([("service_account_token", token), ("current_user", session)])
    assert len(m) == 6  # 2 credentials x user, nobody, wildcard
    assert m[0]["result"] == "pass" and "token + user=svc_dmx (documented)" in m[0]["detail"]
    assert all(r["result"] == "fail" for r in m[1:])
    assert "HTTP 404" in m[3]["detail"]
    assert rec["check"] == "recommended" and rec["result"] == "info"
    assert "[collector] auth = token" in rec["detail"] and "base_path unchanged" in rec["detail"]
    assert "SUPERSECRETVALUE" not in json.dumps(rows)


def test_methods_session_and_nobody_context():
    session = FakeApi(dict(_ctx("admin"), **{
        "/servicesNS/nobody/dmx/openapi/v1": load_fixture("openapi.json"),
        "/servicesNS/nobody/dmx/v1/data/pipelines": load_fixture("pipelines.json")}))
    _, m, rec = methods([("current_user", session)])
    by = {r["detail"].split(":")[0]: r["result"] for r in m}
    assert by == {"session + user=admin": "fail", "session + nobody": "pass", "session + wildcard": "fail"}
    assert "[collector] auth = current_user" in rec["detail"]
    assert "[api] base_path = /servicesNS/nobody/dmx/v1/data" in rec["detail"]
    assert "[api] openapi_path = /servicesNS/nobody/dmx/openapi/v1" in rec["detail"]


def test_methods_prefer_full_pass_then_user_context_then_token():
    full = {OPENAPI: load_fixture("openapi.json"), BASE + "pipelines": load_fixture("pipelines.json")}
    token = FakeApi(dict(_ctx("svc_dmx"), **{OPENAPI: load_fixture("openapi.json")}))  # list missing: warn
    admin_paths = {k.replace("svc_dmx", "admin"): v for k, v in full.items()}
    session = FakeApi(dict(_ctx("admin"), **admin_paths))
    _, m, rec = methods([("service_account_token", token), ("current_user", session)])
    assert m[0]["result"] == "warn" and m[3]["result"] == "pass"
    assert rec["detail"].startswith("session + user=admin.")


def test_methods_nothing_works_or_no_user():
    _, m, rec = methods([("current_user", FakeApi({}))])  # identity fails: no user context to try
    assert [r["detail"].split(":")[0] for r in m] == ["session + nobody", "session + wildcard"]
    assert rec["result"] == "fail" and "no method reached the API" in rec["detail"]
    _, m, rec = methods([])
    assert m[0]["result"] == "skip" and rec["result"] == "fail"


def test_methods_fixed_path_config_has_one_context():
    config = Config({"api": {"base_path": "/x/v1/data", "openapi_path": "/x/openapi"}})
    api = FakeApi(dict(_ctx("admin"), **{"/x/openapi": load_fixture("openapi.json")}))
    _, m, rec = methods([("current_user", api)], types=(), config=config)
    assert len(m) == 1 and m[0]["result"] == "pass" and "session + configured" in m[0]["detail"]


def test_detail_and_status_checks():
    api = FakeApi(routes())
    _, by = run(api)
    assert by["detail_pipeline"]["result"] == "pass" and "SPL2 in detail: yes" in by["detail_pipeline"]["detail"]
    assert by["status_pipeline"]["detail"] == "deployment status: APPLIED"
    # Destinations are listed for the INGEST runtime.
    dest = [p for path, p in api.calls if path == BASE + "destinations"][0]
    assert dest["runtime"] == "INGEST" and "with ?runtime=INGEST" in by["list_destinations"]["detail"]
    # Missing detail/status operations are warnings, not failures.
    _, by = run(FakeApi(routes(**{BASE + "pipelines/p-001": None, BASE + "pipelines/p-001/status": None})))
    assert by["detail_pipeline"]["result"] == "warn" and "use the list data" in by["detail_pipeline"]["detail"]
    assert by["status_pipeline"]["result"] == "warn" and by["summary"]["result"] == "warn"


def test_runtime_parameter_rejected_falls_back():
    def picky(params):
        return (400, {"messages": []}) if "runtime" in params else load_fixture("destinations.json")
    _, by = run(FakeApi(routes(**{BASE + "destinations": picky})))
    assert by["list_destinations"]["result"] == "pass"
    assert "rejected ?runtime=INGEST" in by["list_destinations"]["detail"]


def test_workspace_not_initialised_hint():
    _, by = run(FakeApi(routes(**{BASE + "pipelines": (412, {})})))
    assert "workspace isn't initialised" in by["list_pipelines"]["detail"]


def test_contract_paths_map_to_the_part_after_data():
    f = cc.contract_resource
    assert f("/servicesNS/{user}/{app}/dms/v1alpha1/data/pipelines/{id}/apply") == "pipelines/{id}/apply"
    assert f("/v1/data/pipelines") == "pipelines"
    assert f("/pipelines/{id}/status") == "pipelines/{id}/status"


def test_admin_all_objects_satisfies_pipeline_capabilities():
    caps = {"admin_all_objects", "edit_datasets", "edit_spl2_datasets"}
    assert cc.has_capability(caps, "edit_data_management_pipeline")
    assert cc.has_capability(caps, "edit_data_management_pipeline_job")
    assert not cc.has_capability({"admin_all_objects"}, "edit_datasets")


def test_error_includes_the_api_message():
    from dmx_inventory_lib.client import api_message, http_error
    body = b'{"code":"precondition-failed","message":"Open https://stack.example/en-US/app/dmx/pipelines first"}'
    text = http_error(412, body, "/x")
    assert "precondition failed" in text and "API said: Open https://stack.example/en-US/app/dmx/pipelines" in text
    assert api_message(b'{"messages":[{"type":"ERROR","text":"Not Found"}]}') == "Not Found"
    assert api_message(b"<html>") == "" and api_message(b"[]") == ""


def test_article_shaped_pipeline_normalizes():
    from dmx_inventory_lib.normalize import normalize
    raw = {"id": "abc", "name": "mask-cc", "description": "d", "runtime": "INGEST",
           "pipelineBody": "$pipeline = | from $source | into $destination;",
           "sourceFilters": [{"key": "sourcetype", "operator": "EQUAL", "values": ["cisco:asa"]}]}
    rec = normalize("pipelines", raw)
    assert rec["pipeline_spl2"] == raw["pipelineBody"] and rec["runtime"] == "INGEST"
    assert "cisco:asa" in rec["source_filter"] and "EQUAL" in rec["source_filter"]


DOCUMENTED_PIPELINE = {
    "id": "8997ab96-1b58-45d0-bcd9-70c2d7ad98a4", "name": "my-pipeline", "description": "string",
    "runtime": "INGEST", "pipelineBody": "$pipeline = | from $source | into $destination;",
    "sourceFilters": [{"key": "sourcetype", "operator": "IN", "values": ["string"]}],
    "parameters": [{"name": "destination", "type": "DESTINATION", "destinationId": "dest-1",
                    "destinationName": "string"}, {"name": "other", "type": "SOMETHING", "destinationId": "x"}],
    "createdAt": "2026-01-15T08:00:00Z", "updatedAt": "2026-01-15T08:00:00Z",
    "publishedAt": "2026-01-15T08:00:00Z", "createdBy": "johndoe", "updatedBy": "janedoe"}


def test_documented_list_response():
    from dmx_inventory_lib.client import extract_items
    from dmx_inventory_lib.normalize import normalize
    items, total = extract_items({"items": [DOCUMENTED_PIPELINE],
                                  "pagination": {"total": 41, "perPage": 30, "offset": 0}}, "pipelines")
    assert total == 41 and len(items) == 1
    rec = normalize("pipelines", items[0])
    assert rec["destination_ids"] == ["dest-1"] and rec["modified_by"] == "janedoe"
    assert rec["modified_time"] == "2026-01-15T08:00:00Z" and rec["pipeline_spl2"].startswith("$pipeline")
    republished = dict(DOCUMENTED_PIPELINE, publishedAt="2026-02-01T00:00:00Z")
    assert normalize("pipelines", republished)["content_hash"] == normalize("pipelines", DOCUMENTED_PIPELINE)["content_hash"]


def test_server_page_cap_below_page_size_still_pages():
    """perPage (30) can be smaller than the count asked for; pagination.total keeps the loop going."""
    from dmx_inventory_lib.client import DmxClient
    everything = [{"id": "p-%d" % i} for i in range(70)]

    def get(path, params):
        page = everything[params["offset"]:params["offset"] + 30]
        return 200, json.dumps({"items": page, "pagination": {"total": 70, "perPage": 30,
                                                              "offset": params["offset"]}}).encode()
    result = DmxClient(get, Config(), "u").fetch("pipelines")
    assert result.ok and len(result.items) == 70 and result.pages == 3


def test_documented_destination():
    from dmx_inventory_lib.normalize import normalize
    raw = {"id": "dest-1", "name": "main index", "resourceName": "main_index", "namespace": "ns",
           "kind": "INDEXER", "description": "d", "createdAt": "2026-01-15T08:00:00Z",
           "updatedAt": "2026-01-16T08:00:00Z", "createdBy": "johndoe", "updatedBy": "janedoe"}
    rec = normalize("destinations", raw)
    assert rec["object_id"] == "dest-1" and rec["destination_type"] == "INDEXER"
    assert rec["resource_name"] == "main_index" and rec["modified_by"] == "janedoe"
