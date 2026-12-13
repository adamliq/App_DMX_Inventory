"""Per-pipeline detail and deployment status (enrich.py) and the list query fallback."""

import copy

from conftest import load_fixture
from dmx_inventory_lib import collector
from dmx_inventory_lib.client import DmxClient
from dmx_inventory_lib.config import Config
from dmx_inventory_lib.enrich import enrich_pipelines
from dmx_inventory_lib.writer import EventWriter
from fakes import FakeApi, FakeKv, FakeSubmit

BASE = "/servicesNS/svc_dmx/dmx/v1/data/"
SPL2 = "$pipeline = | from $source | where true | into $destination;"


def bare_list():
    """A list response without SPL2, as a list operation that returns summaries would give."""
    return {"items": [{"id": "p1", "name": "one", "runtime": "INGEST"},
                      {"id": "p2", "name": "two", "runtime": "INGEST"}], "total": 2}


def full_routes(**extra):
    r = {BASE + "pipelines": bare_list(),
         BASE + "pipelines/p1": {"id": "p1", "name": "one", "runtime": "INGEST", "spl2": SPL2},
         BASE + "pipelines/p2": {"id": "p2", "name": "two", "runtime": "INGEST", "spl2": SPL2 + " "},
         BASE + "pipelines/p1/status": {"status": "APPLIED"},
         BASE + "pipelines/p2/status": {"status": "APPLYING"}}
    r.update(extra)
    return {k: v for k, v in r.items() if v is not None}


def collect(routes, stores=None, config=None, now=1000.0):
    config = config or Config()
    api = FakeApi(routes)
    stores = stores or collector.Stores({"pipelines": FakeKv()}, FakeKv())
    submit = FakeSubmit()
    event, rows = collector.run(DmxClient(api, config, "svc_dmx"), stores, EventWriter(submit), config,
                                ["pipelines"], "t", "service_account_token", now=lambda: now)
    return event, rows, submit, stores, api


def test_detail_and_status_are_merged():
    event, rows, submit, _, api = collect(full_routes())
    assert event["status"] == "success"
    by_id = {e["object_id"]: e for e in submit.events("dmx:pipeline")}
    assert by_id["p1"]["pipeline_spl2"] == SPL2
    assert by_id["p1"]["status"] == "APPLIED" and by_id["p2"]["status"] == "APPLYING"
    info = event["types"]["pipeline"]
    assert info["detail_fetched"] == 2 and info["status_fetched"] == 2 and info["enrich_requests"] == 4
    assert all(p == {"output_mode": "json"} for path, p in api.calls if "/pipelines/" in path)


def test_status_change_alone_is_not_a_change_but_spl2_change_is():
    _, _, _, stores, _ = collect(full_routes())
    routes = full_routes(**{BASE + "pipelines/p2/status": {"status": "APPLIED"}})
    event, _, submit, _, _ = collect(routes, stores, now=2000.0)
    assert submit.events("dmx:change") == []
    assert {e["object_id"]: e["status"] for e in submit.events("dmx:pipeline")}["p2"] == "APPLIED"
    routes[BASE + "pipelines/p1"] = dict(routes[BASE + "pipelines/p1"], spl2=SPL2 + " /* edited */")
    _, _, submit, _, _ = collect(routes, stores, now=3000.0)
    (change,) = submit.events("dmx:change")
    assert change["object_id"] == "p1" and change["change_type"] == "modified" and "spl2" in change["changed_fields"]


def test_failed_status_is_unknown_and_never_fails_the_run():
    event, _, submit, _, _ = collect(full_routes(**{BASE + "pipelines/p2/status": (500, {})}))
    assert event["status"] == "success"
    assert {e["object_id"]: e["status"] for e in submit.events("dmx:pipeline")} == {"p1": "APPLIED", "p2": "unknown"}
    assert event["types"]["pipeline"]["status_unknown"] == 1


def test_no_status_operation_stops_asking():
    routes = full_routes(**{BASE + "pipelines/p1/status": None, BASE + "pipelines/p2/status": None})
    event, _, _, _, api = collect(routes)
    assert event["status"] == "success"
    assert len([1 for path, _ in api.calls if path.endswith("/status")]) == 1
    assert event["types"]["pipeline"]["status_unknown"] == 2


def test_partial_detail_failure_keeps_previous_inventory():
    _, _, _, stores, _ = collect(full_routes())
    baseline = copy.deepcopy(stores.current["pipelines"].query_all())
    event, rows, submit, _, _ = collect(full_routes(**{BASE + "pipelines/p2": (503, {})}), stores, now=2000.0)
    assert event["status"] == "failed" and rows[0]["status"] == "error"
    assert "detail fetch failed for 1 of 2" in rows[0]["error"]
    assert submit.events("dmx:change") == [] and submit.events("dmx:pipeline") == []
    assert stores.current["pipelines"].query_all() == baseline


def test_no_detail_operation_uses_list_data_consistently():
    routes = full_routes(**{BASE + "pipelines/p1": None, BASE + "pipelines/p2": None})
    event, _, submit, stores, _ = collect(routes)
    assert event["status"] == "success" and event["types"]["pipeline"]["detail_unsupported"] is True
    _, _, submit, _, _ = collect(routes, stores, now=2000.0)
    assert submit.events("dmx:change") == []


def test_auto_skips_detail_when_list_has_spl2_and_modes():
    routes = {BASE + "pipelines": load_fixture("pipelines.json")}
    event, _, _, _, api = collect(routes)
    assert event["types"]["pipeline"]["detail_fetched"] == 0
    assert not [1 for path, _ in api.calls if "/pipelines/" in path and not path.endswith("/status")]
    never = Config({"collector": {"fetch_detail": "never", "fetch_status": "false"}})
    event, _, _, _, api = collect(full_routes(), config=never)
    assert [path for path, _ in api.calls] == [BASE + "pipelines"] and event["types"]["pipeline"]["enrich_requests"] == 0
    always = Config({"collector": {"fetch_detail": "always", "fetch_status": "false"}})
    event, _, _, _, _ = collect(full_routes(**{BASE + "pipelines/p1": None, BASE + "pipelines/p2": None}), config=always)
    assert event["status"] == "failed"  # always: a missing detail operation is an error


def test_request_budget_and_non_dict_items():
    config = Config({"collector": {"max_enrich_requests": "1"}})
    items, info, error = enrich_pipelines(DmxClient(FakeApi(full_routes()), config, "svc_dmx"), config,
                                          bare_list()["items"] + ["odd"])
    assert error is None and info["enrich_requests"] == 1 and items[-1] == "odd"


def test_list_query_and_400_fallback():
    config = Config()
    assert config.extra_query("destinations") == {"runtime": "INGEST"} and config.extra_query("pipelines") == {}
    assert config.item_path("pipelines", "status", "a/b", "u@x") == "/servicesNS/u%40x/dmx/v1/data/pipelines/a%2Fb/status"
    assert Config({"api": {"pipelines_status_path": ""}}).item_path("pipelines", "status", "a", "u") is None

    api = FakeApi({BASE + "destinations": load_fixture("destinations.json")})
    assert DmxClient(api, config, "svc_dmx").fetch("destinations").ok
    assert api.calls[0][1]["runtime"] == "INGEST"

    def picky(params):
        return (400, {}) if "runtime" in params else load_fixture("destinations.json")
    api = FakeApi({BASE + "destinations": picky})
    result = DmxClient(api, config, "svc_dmx").fetch("destinations")
    assert result.ok and len(result.items) == 4 and len(api.calls) == 2

    always_400 = DmxClient(FakeApi({BASE + "destinations": (400, {})}), config, "svc_dmx").fetch("destinations")
    assert not always_400.ok and "bad request" in always_400.error


def test_auto_fetches_detail_for_destination_bindings_the_list_leaves_out():
    """Documented: parameters[].destinationId is returned by Get pipeline and omitted from List pipelines."""
    from dmx_inventory_lib import enrich
    from dmx_inventory_lib.normalize import normalize
    bound = {"id": "p-1", "pipelineBody": "x", "parameters": [{"name": "destination", "type": "DESTINATION"}]}
    plain = {"id": "p-2", "pipelineBody": "y"}  # INGEST pipelines carry no bindings: no extra request
    calls = []

    class Client:
        def fetch_item(self, object_type, kind, object_id):
            calls.append((kind, object_id))
            return True, 200, dict(bound, parameters=[{"name": "destination", "type": "DESTINATION",
                                                       "destinationId": "dest-1", "destinationName": "main"}]), None
    items, info, error = enrich.enrich_pipelines(Client(), Config({"collector": {"fetch_status": "false"}}),
                                                 [bound, plain])
    assert error is None and calls == [("detail", "p-1")] and info["detail_fetched"] == 1
    assert normalize("pipelines", items[0])["destination_ids"] == ["dest-1"]
