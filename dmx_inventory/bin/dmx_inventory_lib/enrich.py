"""Per-pipeline detail and deployment status.

The list operation leaves out each destination binding's destinationId (and
on some versions may leave out the SPL2), and deployment status is a separate
operation:
    GET <base>/pipelines/{id}           full definition
    GET <base>/pipelines/{id}/status    APPLYING, APPLIED, UNKNOWN, ...

Rules:
- A status lookup that fails means "unknown"; it never fails the run, and
  status is left out of the change hash.
- Detail changes what is hashed, so it must be consistent between runs. If
  it's needed and only some pipelines return it, the run fails for pipelines
  and the previous inventory is kept. If no pipeline returns it (404/405
  everywhere), the stack has no detail operation and the list data is used.
"""

from .normalize import SPL2_KEYS, _first

ID_KEYS = ("id", "pipelineId", "uuid", "_key")
STATUS_VALUE_KEYS = ("status", "deploymentStatus", "deployment_status", "state")
UNSUPPORTED = (404, 405)
UNKNOWN = "unknown"


def _wants_detail(mode, item):
    if mode == "always":
        return True
    return mode == "auto" and (_first(item, SPL2_KEYS) is None or _unbound_destination(item))


def _unbound_destination(item):
    """The list response leaves destinationId out of parameter bindings; only the single-pipeline read has it."""
    parameters = item.get("parameters")
    return isinstance(parameters, list) and any(
        isinstance(p, dict) and str(p.get("type", "")).upper() == "DESTINATION" and not p.get("destinationId")
        for p in parameters)


def _status_value(payload):
    if isinstance(payload, dict):
        value = _first(payload, STATUS_VALUE_KEYS)
        if isinstance(value, dict):  # {"status": {"state": "APPLIED"}}
            value = _first(value, STATUS_VALUE_KEYS)
        return str(value) if value is not None else UNKNOWN
    if isinstance(payload, str) and payload:
        return payload
    return UNKNOWN


def enrich_pipelines(client, config, items):
    """Return (items, info, error). ``error`` set means: don't trust this run for pipelines."""
    mode = config.get("collector", "fetch_detail").strip().lower()
    want_status = config.get_bool("collector", "fetch_status")
    budget = config.get_int("collector", "max_enrich_requests")
    info = {"detail_fetched": 0, "detail_failed": 0, "status_fetched": 0, "status_unknown": 0,
            "enrich_requests": 0}
    if not hasattr(client, "fetch_item") or (mode == "never" and not want_status):
        return items, info, None

    out, detail_errors, detail_unsupported, status_supported = [], [], 0, True
    for item in items:
        if not isinstance(item, dict):
            out.append(item)
            continue
        object_id = _first(item, ID_KEYS)
        merged = dict(item)
        if object_id is not None and _wants_detail(mode, item) and info["enrich_requests"] < budget:
            info["enrich_requests"] += 1
            ok, status, payload, error = client.fetch_item("pipelines", "detail", object_id)
            if ok and isinstance(payload, dict):
                merged.update(payload)
                info["detail_fetched"] += 1
            else:
                info["detail_failed"] += 1
                if status in UNSUPPORTED:
                    detail_unsupported += 1
                detail_errors.append("%s: %s" % (object_id, error or "unexpected response"))
        if want_status:
            value = UNKNOWN
            if object_id is not None and status_supported and info["enrich_requests"] < budget:
                info["enrich_requests"] += 1
                ok, status, payload, error = client.fetch_item("pipelines", "status", object_id)
                if ok:
                    value = _status_value(payload)
                    merged["deployment"] = payload
                    info["status_fetched"] += 1
                elif status in UNSUPPORTED and info["status_fetched"] == 0:
                    status_supported = False  # no status operation: stop asking
                    info["status_error"] = error
            if value == UNKNOWN:
                info["status_unknown"] += 1
            # Don't hide a status the list already gave with "unknown".
            if value != UNKNOWN or _first(merged, STATUS_VALUE_KEYS) is None:
                merged["deployment_status"] = value
        out.append(merged)

    if detail_errors:
        all_unsupported = info["detail_fetched"] == 0 and detail_unsupported == len(detail_errors)
        if mode == "auto" and all_unsupported:
            info["detail_unsupported"] = True
            # Same data as the list for every pipeline, every run: consistent.
        else:
            return out, info, ("detail fetch failed for %d of %d pipeline(s) (first: %s); previous "
                               "inventory kept. Set [collector] fetch_detail = never to use list data only"
                               % (len(detail_errors), len(items), detail_errors[0]))
    return out, info, None
