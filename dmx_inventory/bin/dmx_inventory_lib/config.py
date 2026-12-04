"""Configuration defaults and loading from dmx_inventory.conf."""

from urllib.parse import quote

APP_NAME = "dmx_inventory"

OBJECT_TYPES = ("pipelines", "destinations", "datasets")

# Singular names used in sourcetypes and events.
SINGULAR = {"pipelines": "pipeline", "destinations": "destination", "datasets": "dataset"}

DEFAULTS = {
    "api": {
        # Documented Data Management Service API structure:
        #   https://<search head>:8089/servicesNS/{user}/dmx/v1/data/<resource>
        # {user} is replaced with the username the DMX credentials belong to.
        # Resource names, pagination and response shapes are still unconfirmed:
        # read them from the stack's OpenAPI document (servicesNS/{user}/dmx/openapi/v1).
        "base_path": "/servicesNS/{user}/dmx/v1/data",
        # OpenAPI document of the Data Management Service API.
        "openapi_path": "/servicesNS/{user}/dmx/openapi/v1",
        # App that serves the Data Management APIs (version check only).
        "dmx_app": "dmx",
        "pipelines_path": "pipelines",
        "destinations_path": "destinations",
        "datasets_path": "datasets",
        "offset_param": "offset",
        "count_param": "count",
        "page_size": "100",
        "max_pages": "500",
        "timeout_seconds": "60",
    },
    "collector": {
        "index": "dmx_inventory",
        "credential_realm": "dmx_inventory",
        "credential_name": "dmx_service_account",
        # Credentials for DMX calls: auto (stored token if any, else the
        # current user), token (stored token only) or current_user.
        "auth": "auto",
        # auto: before each run, find a working method (credential and user
        # context) with one small request each, starting with the configured
        # one. configured: use [collector] auth and [api] base_path as they are.
        "method": "auto",
        # With auth=auto and no stored token, use the current user's session.
        "allow_session_key_fallback": "true",
        "lock_ttl_seconds": "600",
        "max_batch_bytes": "1000000",
        # Object types collected by default. The documentation lists pipelines
        # and destinations; a separate datasets resource is not documented.
        "types": "pipelines,destinations",
        # Keep only pipelines whose runtime is in this list (Ingest Processor).
        # EDGE pipelines (Edge Processor) are excluded. Objects with no runtime
        # field are kept and counted, because the field name is unconfirmed.
        "runtime_include": "INGEST",
        # Top-level fields ignored for change detection (transient state).
        "hash_exclude_fields": "status,state,deploymentStatus,deployment_status,applied,"
                               "observedAt,observed_at,lastObserved,health,healthStatus",
    },
}


def split_list(value):
    return [v.strip() for v in str(value or "").split(",") if v.strip()]


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "t", "yes", "y", "on")


class Config:
    def __init__(self, overrides=None):
        self._data = {s: dict(v) for s, v in DEFAULTS.items()}
        for stanza, values in (overrides or {}).items():
            self._data.setdefault(stanza, {}).update(
                {k: v for k, v in values.items() if not k.startswith("eai:")}
            )

    def get(self, stanza, key):
        return self._data[stanza][key]

    def get_int(self, stanza, key):
        return int(self._data[stanza][key])

    def get_bool(self, stanza, key):
        return _truthy(self._data[stanza][key])

    def needs_user(self):
        return any("{user}" in self.get("api", key) for key in ("base_path", "openapi_path"))

    def _expand(self, key, user):
        value = self.get("api", key)
        if "{user}" in value:
            if not user:
                raise ValueError("[api] %s contains {user} but no username was resolved" % key)
            value = value.replace("{user}", quote(user, safe=""))
        return value

    def endpoint_path(self, object_type, user=None):
        base = self._expand("base_path", user).rstrip("/")
        leaf = self.get("api", object_type + "_path").strip("/")
        return base + "/" + leaf

    def openapi_path(self, user=None):
        return self._expand("openapi_path", user)


def load_config(service):
    """Read dmx_inventory.conf through splunkd (default + local layering)."""
    overrides = {}
    try:
        conf = service.confs[APP_NAME]
        for stanza in conf:
            overrides[stanza.name] = dict(stanza.content)
    except KeyError:
        pass
    return Config(overrides)
