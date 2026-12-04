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
allow_session_key_fallback = <boolean>
* If no token is stored, call DMX with the running search's own session key.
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
