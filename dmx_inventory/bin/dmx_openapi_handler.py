"""REST endpoint: download the Data Management Service API's OpenAPI document.

GET /services/dmx_inventory/openapi            -> the document as an attachment
GET /services/dmx_inventory/openapi?download=0 -> the document inline
GET /services/dmx_inventory/openapi?auth=current_user -> as the caller, not the stored token

From a browser (Connection test page) it's reached through Splunk Web at
/<locale>/splunkd/__raw/services/dmx_inventory/openapi (see web.conf).

Read-only. Chooses credentials like the collector ([collector] auth, or
?auth=auto|token|current_user|jwt). The document (JSON or YAML) is passed through unchanged after checking it has OpenAPI paths.
"""

import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)

from dmx_inventory_lib import connection_check, openapi_doc  # noqa: E402
from dmx_inventory_lib.auth import AuthError, dmx_connection, release  # noqa: E402
from dmx_inventory_lib.config import load_config  # noqa: E402
from dmx_inventory_lib import splunk_adapters as sa  # noqa: E402

try:
    from splunk.persistconn.application import PersistentServerConnectionApplication
except ImportError:  # outside splunkd (tests)
    class PersistentServerConnectionApplication:
        def __init__(self, *args, **kwargs):
            pass


def _error(status, message):
    return {"status": status, "payload": json.dumps({"error": message}),
            "headers": {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}}


def _query(request):
    query = request.get("query") or []
    if isinstance(query, dict):
        return query
    return {pair[0]: pair[1] for pair in query if isinstance(pair, (list, tuple)) and len(pair) == 2}


def filename(server_name, now=None, fmt="json"):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", server_name or "splunk").strip("-") or "splunk"
    return "dmx-openapi-%s-%s.%s" % (safe, time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)), fmt)


def handle(request, adapters=sa):
    """Handle one persistent-REST request (dict or JSON string) and return the response dict."""
    if isinstance(request, (bytes, str)):
        request = json.loads(request)
    method = str(request.get("method") or "GET").upper()
    if method != "GET":
        return _error(405, "only GET is supported")
    session = request.get("session") or {}
    server = request.get("server") or {}
    rest_uri = server.get("rest_uri") or "https://127.0.0.1:8089"
    query = _query(request)
    dmx = None
    try:
        local = adapters.connect(rest_uri, session_key=session.get("authtoken"))
        config = load_config(local)
        try:
            dmx, auth_mode = dmx_connection(adapters, local, config, rest_uri, query.get("auth") or None)
        except AuthError as exc:
            return _error(400, str(exc))
        user = adapters.current_username(dmx) if config.needs_user() else None
        path = config.openapi_path(user)
        status, text, error = connection_check.fetch_openapi(adapters.make_http_get(dmx), path)
    except Exception as exc:  # never leak a traceback with request data to the browser
        return _error(500, "%s: %s" % (type(exc).__name__, exc))
    finally:
        release(dmx)  # deletes the token created for ?auth=jwt
    if error:
        return _error(502 if status not in (401, 403, 404) else status, error)

    fmt = openapi_doc.parse(text)[1]
    headers = {"Content-Type": "application/%s; charset=utf-8" % fmt, "Cache-Control": "no-store",
               "X-DMX-Auth-Mode": auth_mode, "X-Content-Type-Options": "nosniff"}
    if str(query.get("download", "1")).lower() not in ("0", "false", "f", "no"):
        headers["Content-Disposition"] = 'attachment; filename="%s"' % filename(server.get("hostname"), fmt=fmt)
    return {"status": 200, "payload": text, "headers": headers}


class OpenApiHandler(PersistentServerConnectionApplication):
    def __init__(self, command_line=None, command_arg=None):
        PersistentServerConnectionApplication.__init__(self)

    def handle(self, in_string):
        return handle(in_string)
