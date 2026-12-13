"""Static checks that the .conf files agree with the Python code."""

import configparser
import os
import re

from conftest import APP
from dmx_inventory_lib import __version__
from dmx_inventory_lib.config import DEFAULTS, OBJECT_TYPES
from dmx_inventory_lib.state import KV_FIELDS, TYPE_FIELDS


def conf(name):
    parser = configparser.ConfigParser(interpolation=None, strict=False, comment_prefixes=("#",))
    parser.optionxform = str
    with open(os.path.join(APP, "default", name)) as f:
        parser.read_string(f.read().replace("\\\n", " "))  # Splunk line continuations
    return parser


def test_conf_defaults_match_code_defaults():
    c = conf("dmx_inventory.conf")
    for stanza, values in DEFAULTS.items():
        assert dict(c[stanza]) == values, stanza


def test_version_consistent():
    app = conf("app.conf")
    assert app["id"]["version"] == app["launcher"]["version"] == __version__


def test_lookups_cover_kv_fields():
    t = conf("transforms.conf")
    c = conf("collections.conf")
    for object_type in OBJECT_TYPES:
        stanza = t["dmx_%s_current_lookup" % object_type]
        assert stanza["collection"] in c
        fields = {f.strip() for f in stanza["fields_list"].split(",")}
        expected = set(KV_FIELDS) | set(TYPE_FIELDS[object_type]) | {"_key", "first_seen", "last_seen", "collection_id"}
        assert expected <= fields, expected - fields
    assert "dmx_collector_state" in c


def test_props_for_every_sourcetype():
    p = conf("props.conf")
    for st in ("pipeline", "destination", "dataset", "change", "collector"):
        assert p["dmx:" + st]["KV_MODE"] == "json"


def test_scheduled_searches_disabled_by_default():
    s = conf("savedsearches.conf")
    assert s["DMX Inventory - Collect"]["search"].strip() == "| dmxcollect"
    for name in s.sections():
        assert s[name]["enableSched"] == "0", name


def test_macro_matches_default_index():
    m = conf("macros.conf")
    assert m["dmx_index"]["definition"] == "index=" + DEFAULTS["collector"]["index"]


def test_views_in_nav_exist():
    with open(os.path.join(APP, "default", "data", "ui", "nav", "default.xml")) as f:
        names = re.findall(r'view name="([^"]+)"', f.read())
    for name in names:
        if name != "search":
            assert os.path.exists(os.path.join(APP, "default", "data", "ui", "views", name + ".xml")), name


def test_openapi_endpoint_wiring():
    r = conf("restmap.conf")["script:dmx_inventory_openapi"]
    w = conf("web.conf")["expose:dmx_inventory_openapi"]
    module, cls = r["handler"].split(".")
    assert r["script"] == module + ".py"
    assert os.path.exists(os.path.join(APP, "bin", r["script"]))
    assert r["match"].strip("/") == w["pattern"] and w["methods"] == "GET"
    with open(os.path.join(APP, "default", "data", "ui", "views", "dmx_connection_test.xml")) as f:
        assert "splunkd/__raw/services/" + w["pattern"] in f.read()


def test_setup_is_optional():
    app = conf("app.conf")
    assert "setup_view" not in app["ui"]
    assert app["install"].get("is_configured", "false") == "false"  # AppInspect requires false; no setup_view means no redirect
    assert DEFAULTS["collector"]["auth"] == "auto"


def test_commands_have_metadata_and_searchbnf():
    commands = conf("commands.conf").sections()
    bnf = conf("searchbnf.conf")
    with open(os.path.join(APP, "metadata", "default.meta")) as f:
        meta = f.read()
    for name in commands:
        assert name + "-command" in bnf
        assert "[commands/%s]" % name in meta


def test_alternate_servicesns_path():
    w = conf("web.conf")
    patterns = {w[s]["pattern"] for s in w.sections()}
    assert {"openapi/v1", "v1/data/*", "v1/data/*/*", "v1/data/*/*/*"} <= patterns
    assert all(w[s]["methods"] == "GET" for s in w.sections())
    with open(os.path.join(APP, "default", "data", "ui", "views", "dmx_connection_test.xml")) as f:
        view = f.read()
    prefix = "/$env:locale$/splunkd/__raw/servicesNS/$env:user|u$/"
    for target in ("dmx/openapi/v1", "dmx/v1/data/pipelines?", "dmx/v1/data/destinations?",
                   "dmx_inventory/dmx_inventory/openapi?"):
        assert 'href="' + prefix + target in view, target


def test_alternate_management_port_path():
    import re
    with open(os.path.join(APP, "default", "data", "ui", "views", "dmx_connection_test.xml")) as f:
        view = f.read()
    prefix = "https://$mgmt_host|u$:8089/"
    for target in ("servicesNS/$env:user|u$/dmx/openapi/v1", "servicesNS/$env:user|u$/dmx/v1/data/pipelines?",
                   "servicesNS/$env:user|u$/dmx/v1/data/destinations?", "services/dmx_inventory/openapi?"):
        assert 'href="' + prefix + target in view, target
    # Every literal $ is escaped as $$; everything else is a $token$.
    stripped = re.sub(r"\$[^$\s]*\$", "", view.replace("$$", ""))
    assert "$" not in stripped


def test_alternate_direct_console_path():
    with open(os.path.join(APP, "default", "data", "ui", "views", "dmx_connection_test.xml")) as f:
        view = f.read()
    assert 'href="https://px.scs.splunk.com/$scs_tenant|u$"' in view
    assert 'token="scs_tenant"' in view and 'depends="$scs_tenant$"' in view


def test_connection_test_screen_covers_collection_methods():
    from xml.dom import minidom
    doc = minidom.parse(os.path.join(APP, "default", "data", "ui", "views", "dmx_connection_test.xml"))
    queries = [q.firstChild.data for q in doc.getElementsByTagName("query")]
    for needle in ('dmxcollect dry_run=t auth=token', 'dmxcollect dry_run=t auth=current_user',
                   'dmxcollect dry_run=t auth=auto', '`dmx_api_data`/pipelines', '`dmx_api_data`/destinations',
                   'makeresults'):
        assert any(needle in q for q in queries), needle
    collecting = [q for q in queries if "dmxcollect" in q or "dmxingest" in q]
    assert len(collecting) == 6 and all("dry_run=t" in q for q in collecting)  # the screen never writes
    text = doc.toxml()
    assert "dmx_collect_remote.py --from-dir" in text and "dmx_collect_remote.py --stack" in text
    assert "dmx_api_data" in conf("macros.conf")
