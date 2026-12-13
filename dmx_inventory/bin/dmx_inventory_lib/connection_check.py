"""Connection test for the Data Management Service API (| dmxcheck).

Read-only: every check is a single GET through the injected transport
``http_get(path, params) -> (status, body_bytes)``. Results are flat rows for
the Connection test page. Nothing here ever returns a credential.
"""

import json
import re
import time

from . import openapi_doc
from .client import extract_items, http_error

DOCUMENTED_CAPABILITIES = (
    ("edit_data_management_pipeline", "pipeline definitions"),
    ("edit_data_management_pipeline_job", "deployment status"),
    ("edit_datasets", "destination datasets"),
    ("edit_spl2_datasets", "destination datasets"),
)

# Splunk's API walkthrough gives each pipeline capability as "<capability> OR admin_all_objects".
CAPABILITY_ALTERNATIVES = {
    "edit_data_management_pipeline": ("admin_all_objects",),
    "edit_data_management_pipeline_job": ("admin_all_objects",),
}
# The contract lists operations under e.g. /servicesNS/{user}/{app}/dms/v1alpha1/data/...; only the part
# after /data is appended to the real base (/servicesNS/<user>/dmx/v1/data).
CONTRACT_DATA_PREFIX = re.compile(r"^(?:/[^/]+)*?/data(?=/|$)")
EXPECTED_GETS = ("pipelines", "pipelines/{}", "pipelines/{}/status", "destinations")


def contract_resource(path):
    """'/servicesNS/{user}/{app}/dms/v1alpha1/data/pipelines/{id}' -> 'pipelines/{id}'."""
    return CONTRACT_DATA_PREFIX.sub("", path, count=1).strip("/")


def has_capability(caps, name):
    return name in caps or any(alt in caps for alt in CAPABILITY_ALTERNATIVES.get(name, ()))


# Documented minimum Splunk Cloud release per branch, and Data Management app.
CLOUD_MINIMUMS = {
    (10, 1): (10, 1, 2507, 29),
    (10, 2): (10, 2, 2510, 24),
    (10, 3): (10, 3, 2512, 20),
    (10, 4): (10, 4, 2604, 11),
    (10, 5): (10, 5, 2605, 11),
    (10, 6): (10, 6),
}
MIN_DMX_APP = (10, 1, 2507)

RELEVANT_OPERATION = re.compile(r"pipeline|destination|dataset|job|status", re.I)
MAX_LISTED_OPERATIONS = 20

PASS, WARN, FAIL, SKIP, INFO = "pass", "warn", "fail", "skip", "info"


def parse_version(text):
    parts = re.findall(r"\d+", str(text or ""))
    return tuple(int(p) for p in parts)


def fmt_version(version):
    return ".".join(str(p) for p in version)


def cloud_version_result(version_text):
    """(result, detail) for a Splunk Cloud version against the documented minimums."""
    version = parse_version(version_text)
    if len(version) < 2:
        return WARN, "can't read version %r" % version_text
    branch = version[:2]
    minimum = CLOUD_MINIMUMS.get(branch)
    if minimum is None:
        if branch > max(CLOUD_MINIMUMS):
            return PASS, "%s (newer than the documented branches)" % version_text
        return FAIL, "%s is older than 10.1: the Data Management Service API isn't documented for it" % version_text
    if version >= minimum:
        return PASS, "%s (minimum for %s is %s)" % (version_text, fmt_version(branch), fmt_version(minimum))
    return FAIL, "%s is below the documented minimum %s" % (version_text, fmt_version(minimum))


def _row(check, target, result, detail, http_status=None, duration_ms=None):
    return {"check": check, "target": target, "result": result, "http_status": http_status,
            "duration_ms": duration_ms, "detail": detail}


class Checker:
    def __init__(self, http_get, clock=time.monotonic):
        self._get = http_get
        self._clock = clock

    def get_text(self, path, params=None):
        """Return (status, text_or_None, duration_ms, error_or_None)."""
        start = self._clock()
        try:
            status, body = self._get(path, dict(params or {}))
        except Exception as exc:
            return None, None, self._ms(start), "request failed: %s: %s" % (type(exc).__name__, exc)
        duration = self._ms(start)
        if status != 200:
            return status, None, duration, http_error(status, body)
        return status, body.decode("utf-8", "replace") if isinstance(body, bytes) else body, duration, None

    def get_json(self, path, params=None):
        """Return (status, payload_or_None, duration_ms, error_or_None)."""
        start = self._clock()
        try:
            status, body = self._get(path, dict(params or {}))
        except Exception as exc:  # transport failure: timeout, TLS, refused
            return None, None, self._ms(start), "request failed: %s: %s" % (type(exc).__name__, exc)
        duration = self._ms(start)
        if status != 200:
            return status, None, duration, http_error(status, body)
        try:
            text = body.decode("utf-8") if isinstance(body, bytes) else body
            return status, json.loads(text), duration, None
        except ValueError as exc:
            return status, None, duration, "response isn't JSON: %s" % exc

    def _ms(self, start):
        return int(round((self._clock() - start) * 1000))


def _content(payload):
    """content of the first Atom-style JSON entry, or {}."""
    try:
        return payload["entry"][0]["content"] or {}
    except (KeyError, IndexError, TypeError):
        return {}


def get_operations(spec):
    """[(path, operationId, summary)] for every GET operation in an OpenAPI document."""
    ops = []
    for path, item in sorted((spec.get("paths") or {}).items()):
        if isinstance(item, dict) and isinstance(item.get("get"), dict):
            op = item["get"]
            ops.append((path, op.get("operationId") or "", op.get("summary") or ""))
    return ops


def check_server(checker):
    path = "/services/server/info"
    status, payload, ms, error = checker.get_json(path, {"output_mode": "json"})
    if error:
        return _row("splunk_version", path, FAIL, error, status, ms)
    version = _content(payload).get("version", "")
    result, detail = cloud_version_result(version)
    return _row("splunk_version", path, result, detail, status, ms)


def check_identity(checker):
    """Returns (row, username_or_None)."""
    path = "/services/authentication/current-context"
    status, payload, ms, error = checker.get_json(path, {"output_mode": "json"})
    if error:
        return _row("identity", path, FAIL, error, status, ms), None
    content = _content(payload)
    user = content.get("username")
    roles = content.get("roles") or []
    caps = set(content.get("capabilities") or [])
    missing = [name for name, _ in DOCUMENTED_CAPABILITIES if not has_capability(caps, name)]
    detail = "user=%s roles=%s" % (user, ",".join(roles) if isinstance(roles, list) else roles)
    if missing:
        needed = sorted({what for name, what in DOCUMENTED_CAPABILITIES if name in missing})
        detail += "; missing documented capabilities: %s (needed for %s)" % (
            ", ".join(missing), ", ".join(needed))
        result = WARN
    else:
        detail += "; has all documented capabilities"
        if any(name not in caps for name, _ in DOCUMENTED_CAPABILITIES):
            detail += " (pipeline ones through admin_all_objects)"
        result = PASS
    if not user:
        return _row("identity", path, FAIL, "current-context returned no username", status, ms), None
    return _row("identity", path, result, detail, status, ms), user


def check_dmx_app(checker, app):
    path = "/services/apps/local/%s" % app
    status, payload, ms, error = checker.get_json(path, {"output_mode": "json"})
    if status == 404:
        return _row("dmx_app", path, FAIL,
                    "app %r not found on this search head: use the search head that serves the "
                    "Data Management APIs, or set [api] dmx_app" % app, status, ms)
    if error:
        return _row("dmx_app", path, FAIL, error, status, ms)
    content = _content(payload)
    version = content.get("version", "")
    if str(content.get("disabled")).lower() in ("1", "true"):
        return _row("dmx_app", path, FAIL, "app %s %s is disabled" % (app, version), status, ms)
    parsed = parse_version(version)
    if not parsed:
        return _row("dmx_app", path, WARN, "can't read version %r" % version, status, ms)
    if parsed >= MIN_DMX_APP:
        return _row("dmx_app", path, PASS, "version %s (minimum %s)" % (version, fmt_version(MIN_DMX_APP)),
                    status, ms)
    return _row("dmx_app", path, FAIL, "version %s is below the documented minimum %s"
                % (version, fmt_version(MIN_DMX_APP)), status, ms)


def check_openapi(checker, path):
    status, text, ms, error = checker.get_text(path)
    if error:
        return [_row("openapi", path, FAIL, error, status, ms)]
    payload, fmt = openapi_doc.parse(text)
    if payload is None:
        return [_row("openapi", path, FAIL, "response (%s) has no OpenAPI 'paths'" % fmt, status, ms)]
    info = payload.get("info") or {}
    ops = get_operations(payload)
    relevant = [op for op in ops if RELEVANT_OPERATION.search("%s %s" % (op[0], op[2]))]
    rows = [_row("openapi", path, PASS,
                 "OpenAPI %s (%s), %s %s: %d paths, %d GET operations (%d for pipelines, destinations, jobs or status)"
                 % (payload.get("openapi") or payload.get("swagger") or "?", fmt, info.get("title") or "untitled",
                    info.get("version") or "", len(payload["paths"]), len(ops), len(relevant)),
                 status, ms)]
    for op_path, op_id, summary in relevant[:MAX_LISTED_OPERATIONS]:
        rows.append(_row("openapi_get", op_path, INFO, " - ".join(
            x for x in (op_id, summary, "call as [api] base_path + /%s" % contract_resource(op_path)) if x)))
    if len(relevant) > MAX_LISTED_OPERATIONS:
        rows.append(_row("openapi_get", "...", INFO, "%d more; download the document"
                         % (len(relevant) - MAX_LISTED_OPERATIONS)))
    listed = {re.sub(r"\{[^}]*\}", "{}", contract_resource(op[0])) for op in ops}
    have = [x for x in EXPECTED_GETS if x in listed]
    lack = [x for x in EXPECTED_GETS if x not in listed]
    rows.append(_row("openapi_coverage", path, INFO,
                     "GET operations this app uses, in the contract: %s; not in the contract: %s"
                     % (", ".join(have) or "none", ", ".join(lack) or "none")))
    return rows


def check_resource(checker, config, object_type, path, found=None):
    """One GET of one object from a list endpoint. ``found`` (a list) receives the first object."""
    paging = {"output_mode": "json", config.get("api", "offset_param"): 0, config.get("api", "count_param"): 1}
    extra = config.extra_query(object_type)
    params = dict(extra, **paging)
    status, payload, ms, error = checker.get_json(path, params)
    dropped = False
    if status == 400 and extra:  # same fallback as the collector
        status, payload, ms, error = checker.get_json(path, paging)
        dropped = True
    check = "list_" + object_type
    if error:
        return _row(check, path, FAIL, error, status, ms)
    try:
        items, total = extract_items(payload, object_type)
    except ValueError as exc:
        return _row(check, path, FAIL, "reachable, but %s" % exc, status, ms)
    detail = "reachable; response shape recognised"
    detail += "; total=%s" % total if total is not None else "; no total in the response"
    detail += "; first page had %d object(s)" % len(items)
    if items and isinstance(items[0], dict):
        detail += "; fields: %s" % ", ".join(sorted(items[0])[:15])
        if found is not None:
            found.append(items[0])
    if extra:
        query = "&".join("%s=%s" % kv for kv in sorted(extra.items()))
        detail += ("; the API rejected ?%s (HTTP 400), so it was left out" % query if dropped
                   else "; with ?%s" % query)
    return _row(check, path, PASS, detail, status, ms)


def check_pipeline_item(checker, config, kind, item, user):
    """Detail or status operation for one pipeline. A failure is a warning: both are optional."""
    from .enrich import ID_KEYS, _status_value
    from .normalize import SPL2_KEYS, _first

    check = "%s_pipeline" % kind
    object_id = _first(item, ID_KEYS)
    if object_id is None:
        return _row(check, "", SKIP, "the first pipeline has no recognisable ID field")
    path = config.item_path("pipelines", kind, object_id, user)
    if path is None:
        return _row(check, "", SKIP, "[api] pipelines_%s_path is empty" % kind)
    status, payload, ms, error = checker.get_json(path, {"output_mode": "json"})
    if error:
        return _row(check, path, WARN, "%s; the collector will %s" % (
            error, "use the list data" if kind == "detail" else "record status as unknown"), status, ms)
    if kind == "status":
        return _row(check, path, PASS, "deployment status: %s" % _status_value(payload), status, ms)
    has_spl2 = isinstance(payload, dict) and _first(payload, SPL2_KEYS) is not None
    list_has = _first(item, SPL2_KEYS) is not None
    detail = "SPL2 in detail: %s; SPL2 in list: %s" % ("yes" if has_spl2 else "no", "yes" if list_has else "no")
    if isinstance(payload, dict):
        detail += "; fields: %s" % ", ".join(sorted(payload)[:15])
    return _row(check, path, PASS if has_spl2 or list_has else WARN, detail, status, ms)


def run_checks(http_get, config, auth_mode, types, include_openapi=True, clock=time.monotonic):
    """Run every check and return the result rows, ending with a summary row."""
    checker = Checker(http_get, clock)
    rows = []
    if auth_mode == "service_account_token":
        rows.append(_row("credentials", "storage/passwords", PASS, "using the stored service-account token"))
    else:
        rows.append(_row("credentials", "current user", PASS,
                         "using your own session; the identity row shows who you are"))
    rows.append(check_server(checker))
    identity, user = check_identity(checker)
    rows.append(identity)
    rows.append(check_dmx_app(checker, config.get("api", "dmx_app")))

    targets = []
    if include_openapi:
        targets.append(("openapi", lambda: config.openapi_path(user)))
    for object_type in types:
        targets.append((object_type, lambda t=object_type: config.endpoint_path(t, user)))
    for name, resolve in targets:
        try:
            path = resolve()
        except ValueError as exc:
            check = "openapi" if name == "openapi" else "list_" + name
            rows.append(_row(check, "", SKIP, str(exc)))
            continue
        if name == "openapi":
            rows.extend(check_openapi(checker, path))
        else:
            found = []
            rows.append(check_resource(checker, config, name, path, found))
            if name == "pipelines" and found:
                for kind in ("detail", "status"):
                    rows.append(check_pipeline_item(checker, config, kind, found[0], user))

    counts = {}
    for row in rows:
        counts[row["result"]] = counts.get(row["result"], 0) + 1
    overall = FAIL if counts.get(FAIL) else WARN if counts.get(WARN) or counts.get(SKIP) else PASS
    detail = ", ".join("%d %s" % (counts[k], k) for k in (PASS, WARN, FAIL, SKIP) if counts.get(k))
    rows.append(_row("summary", "", overall, detail))
    for i, row in enumerate(rows, 1):
        row["step"] = i
    return rows


# User contexts tried for servicesNS/<context>/dmx. Only the caller's own
# username is documented; the others are tested because they'd remove the
# need to resolve it.
CONTEXTS = (("user", None), ("nobody", "nobody"), ("wildcard", "-"))
AUTH_LABELS = {"service_account_token": "token", "current_user": "session", "generated_jwt": "jwt"}
DOCUMENTED_METHOD = ("service_account_token", "user")


def _contexts(config, user):
    if not config.needs_user():
        return [("configured", None)]
    out = []
    for label, value in CONTEXTS:
        if label == "user":
            if user:
                out.append((label, user))
        else:
            out.append((label, value))
    return out


def _settings(config, auth_mode, context, value):
    """Settings that make the collector use this method."""
    auth = {"service_account_token": "token", "generated_jwt": "jwt"}.get(auth_mode, "current_user")
    parts = ["[collector] auth = %s" % auth]
    if context in ("nobody", "wildcard"):
        for key in ("base_path", "openapi_path"):
            parts.append("[api] %s = %s" % (key, config.get("api", key).replace("{user}", value)))
    else:
        parts.append("[api] base_path unchanged (%s)" % config.get("api", "base_path"))
    return "; ".join(parts)


def run_method_checks(clients, config, types, clock=time.monotonic):
    """Try every server-side method and say which one the collector should use.

    ``clients`` is [(auth_mode, http_get)] for each available credential. A
    method is a credential plus a user context in the URL. For each one the
    OpenAPI document and the first list endpoint are requested once.
    """
    rows, outcomes = [], []
    probe_type = types[0] if types else None
    for auth_mode, http_get in clients:
        checker = Checker(http_get, clock)
        _, user = check_identity(checker)
        label = AUTH_LABELS.get(auth_mode, auth_mode)
        for context, value in _contexts(config, user):
            name = "%s + %s" % (label, context if context != "user" else "user=%s" % user)
            path = config.openapi_path(value)
            o_status, payload, o_ms, o_error = checker.get_json(path)
            o_ok = (not o_error and isinstance(payload, dict) and isinstance(payload.get("paths"), dict))
            notes = ["openapi: %s" % ("ok, %d paths" % len(payload["paths"]) if o_ok
                                       else o_error or "no OpenAPI 'paths'")]
            ok_count, tried, total_ms = int(o_ok), 1, o_ms or 0
            if probe_type:
                l_row = check_resource(checker, config, probe_type, config.endpoint_path(probe_type, value))
                l_ok = l_row["result"] == PASS
                notes.append("%s: %s" % (probe_type, "ok" if l_ok else l_row["detail"]))
                ok_count, tried, total_ms = ok_count + int(l_ok), 2, total_ms + (l_row["duration_ms"] or 0)
            result = PASS if ok_count == tried else WARN if ok_count else FAIL
            documented = (auth_mode, context) == DOCUMENTED_METHOD
            detail = "%s%s: %s" % (name, " (documented)" if documented else "", "; ".join(notes))
            rows.append(_row("method", path, result, detail, o_status, total_ms))
            outcomes.append((result, auth_mode, context, value, name))

    if not clients:
        rows.append(_row("method", "", SKIP, "no credentials available"))

    def rank(outcome):
        result, auth_mode, context, _, _ = outcome
        order = [c for c, _ in CONTEXTS] + ["configured"]
        return (0 if result == PASS else 1, order.index(context),
                0 if auth_mode == "service_account_token" else 1)

    working = sorted((o for o in outcomes if o[0] in (PASS, WARN)), key=rank)
    if working:
        result, auth_mode, context, value, name = working[0]
        rows.append(_row("recommended", "", INFO if result == PASS else WARN,
                         "%s%s. Settings: %s" % (name, "" if result == PASS else " (partly working)",
                                                 _settings(config, auth_mode, context, value))))
    else:
        rows.append(_row("recommended", "", FAIL,
                         "no method reached the API from this search head; try the Splunk Web and "
                         "port 8089 links, and check the dmx_app row"))
    return rows


def fetch_openapi(http_get, path):
    """Return (status, text, error) for the OpenAPI document (JSON or YAML), checked to have paths."""
    try:
        status, body = http_get(path, {})
    except Exception as exc:
        return None, None, "request failed: %s: %s" % (type(exc).__name__, exc)
    if status != 200:
        return status, None, http_error(status, body, path)
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    spec, fmt = openapi_doc.parse(text)
    if spec is None:
        return status, None, "%s returned %s without OpenAPI 'paths'" % (path, fmt.upper())
    return status, text, None
