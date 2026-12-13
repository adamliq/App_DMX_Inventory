"""The OpenAPI document may be YAML (Splunk documents Accept: application/yaml)."""

import os

from conftest import FIXTURES, load_fixture
from dmx_inventory_lib import connection_check as cc
from dmx_inventory_lib import openapi_doc
from test_splunk_adapters import splunkd  # noqa: F401

P = "/servicesNS/{user}/{app}/dms/v1alpha1/data/"


def yaml_text():
    with open(os.path.join(FIXTURES, "openapi.yaml"), encoding="utf-8") as f:
        return f.read()


def test_yaml_document_is_scanned():
    spec, fmt = openapi_doc.parse(yaml_text())
    assert fmt == "yaml" and spec["openapi"] == "3.0.3"
    assert spec["info"] == {"title": "Data Management Service (synthetic test fixture)", "version": "v1alpha1"}
    assert len(spec["paths"]) == 6 and "/not/a/path" not in spec["paths"]
    assert spec["paths"][P + "pipelines"] == {
        "get": {"operationId": "listPipelines", "summary": "List pipelines"},
        "post": {"operationId": "createPipeline", "summary": "Create pipeline"}}
    assert spec["paths"][P + "pipelines/{pipelineId}"]["get"] == {"summary": "Get pipeline",
                                                                  "operationId": "getPipeline"}
    assert sorted(op[1] for op in cc.get_operations(spec)) == [
        "getPipeline", "getPipelineStatus", "listDestinations", "listPipelines"]


def test_json_still_parses_and_junk_is_rejected():
    import json
    spec, fmt = openapi_doc.parse(json.dumps(load_fixture("openapi.json")))
    assert fmt == "json" and "/v1/data/pipelines" in spec["paths"]
    assert openapi_doc.parse("<html>nope</html>")[0] is None
    assert openapi_doc.parse("openapi: 3.0.3\ninfo:\n  title: x\n")[0] is None


def test_check_openapi_with_yaml():
    def get(path, params):
        return 200, yaml_text().encode()
    rows = cc.check_openapi(cc.Checker(get), "/servicesNS/u/dmx/openapi/v1")
    by = {r["check"]: r for r in rows}
    assert by["openapi"]["result"] == "pass" and "(yaml)" in by["openapi"]["detail"]
    assert "not in the contract: none" in by["openapi_coverage"]["detail"]
    assert any("base_path + /pipelines/{pipelineId}/status" in r["detail"] for r in rows)


def test_handler_downloads_yaml(splunkd):  # noqa: F811
    import dmx_openapi_handler as h
    splunkd["openapi"] = yaml_text()
    request = {"method": "GET", "session": {"authtoken": "SK"},
               "server": {"rest_uri": splunkd["uri"], "hostname": "sh-i-123"}}
    response = h.handle(request)
    assert response["status"] == 200 and response["payload"] == yaml_text()
    assert response["headers"]["Content-Type"].startswith("application/yaml")
    assert response["headers"]["Content-Disposition"].endswith('.yaml"')
