[api]
base_path = <string>
* Management-port path that the DMX resources sit under. {user} is replaced
  with the username the DMX credentials authenticate as.
* Default: /servicesNS/{user}/dmx/v1/data
openapi_path = <string>
* Management-port path of the Data Management Service API's OpenAPI document,
  used by | dmxcheck and the OpenAPI download on the Connection test page.
  {user} is replaced as for base_path.
* Default: /servicesNS/{user}/dmx/openapi/v1
dmx_app = <string>
* Name of the app that serves the Data Management APIs; | dmxcheck checks its
  version. Default: dmx
pipelines_path = <string>
* Path under base_path for pipelines. Default: pipelines
destinations_path = <string>
* Path under base_path for destinations. Default: destinations
datasets_path = <string>
* Path under base_path for datasets. Default: datasets
offset_param = <string>
* Query parameter used for the pagination offset. Default: offset
count_param = <string>
* Query parameter used for the page size. Default: count
page_size = <positive integer>
* Objects requested per page. Default: 100
max_pages = <positive integer>
* Safety limit on pages fetched per object type per run. Default: 500
timeout_seconds = <positive integer>
* HTTP timeout for DMX calls. Default: 60

[collector]
index = <string>
* Index that snapshot, change and collector events are written to.
* Must match the dmx_index macro. Default: dmx_inventory
credential_realm = <string>
* storage/passwords realm of the service-account token. Default: dmx_inventory
credential_name = <string>
* storage/passwords username of the service-account token. Default: dmx_service_account
auth = auto | token | current_user
* Credentials for DMX calls, unless the command's auth= option or the
  endpoint's ?auth= parameter says otherwise.
* auto: the stored service-account token if there is one, otherwise the
  current user's session (if allow_session_key_fallback is true).
* token: the stored service-account token only.
* current_user: the session of whoever runs the search or opens the page.
  The stored token isn't read. A scheduled search runs as its owner.
* Default: auto
method = auto | configured
* auto: before each run dmxcollect finds a working method with one small
  request each, in this order: the configured credential with the caller's
  username, the other credential (only with auth = auto), then the same with
  the user contexts nobody and -. The method used is recorded in the
  dmx:collector event (method, methods_tried).
* configured: use [collector] auth and [api] base_path exactly as set.
* Default: auto
allow_session_key_fallback = <boolean>
* With auth = auto and no stored token, use the current user's session.
* Default: true
lock_ttl_seconds = <positive integer>
* How long a run lock is honoured before it is treated as abandoned. Default: 600
max_batch_bytes = <positive integer>
* Maximum size of one receivers/simple POST. Default: 1000000
types = <comma-separated list>
* Object types collected when dmxcollect is run without types=.
* Any of: pipelines, destinations, datasets. Default: pipelines,destinations
runtime_include = <comma-separated list>
* Keep only pipelines whose runtime field is one of these values; objects
  without a runtime field are kept and counted. Empty keeps everything.
* Default: INGEST
hash_exclude_fields = <comma-separated list>
* Top-level object fields ignored for change detection, so a deployment
  status change alone doesn't produce a dmx:change event. The value is still
  indexed in the snapshot.
* Default: status,state,deploymentStatus,deployment_status,applied,
  observedAt,observed_at,lastObserved,health,healthStatus
