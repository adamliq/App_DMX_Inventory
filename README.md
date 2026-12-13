# App_DMX_Inventory

Private Splunk Cloud app (`dmx_inventory`) that inventories Ingest Processor
pipelines and destinations from the Splunk Data Management Service (DMX) API
into a searchable index, tracks changes, and shows them in dashboards.

- **Scope and design:** [docs/SCOPE.md](docs/SCOPE.md)
- **Target:** Splunk Cloud Platform, Victoria experience, clustered search
  heads, Splunk 10.2+ (the command needs Python 3.13 or 3.14).

> **Status: built and tested offline, not yet run on a real stack.** The URL
> structure follows Splunk's documentation
> (`https://<search head>:8089/servicesNS/<user>/dmx/v1/data/<resource>`), but
> the exact resource names, pagination and response shapes are **unconfirmed**.
> The stack's OpenAPI document defines them: run the Phase 0 probe first, then
> `| dmxcollect dry_run=t`. See [docs/SCOPE.md §15](docs/SCOPE.md) for what the
> 4 December handover confirmed and what's still open.

## Phase 0 probe (run before installing)

Checks the Data Management Service API from your workstation, downloads the
stack's OpenAPI document and saves sample responses. It makes only `GET`
requests. Run it against the search head that serves the Data Management APIs
app. Your IP must be on the stack's ACS `search-api` allow list (port 8089).

**Windows (PowerShell 5.1 or 7):**
```powershell
$env:SPLUNK_STACK = 'mystack'          # mystack.splunkcloud.com
.\scripts\phase0_probe.ps1             # prompts for the token (hidden input)
.\scripts\phase0_probe.ps1 -Stack es-mystack.splunkcloud.com -PageSize 5
.\scripts\phase0_probe.ps1 -SkipOpenApi -Resources pipelines,destinations
```
If script execution is blocked, run it once with
`powershell -ExecutionPolicy Bypass -File .\scripts\phase0_probe.ps1`.

**Linux / macOS:** `SPLUNK_STACK=mystack SPLUNK_TOKEN=... scripts/phase0_probe.sh`
(a shorter check).

The PowerShell probe reports:
- the Splunk version against the documented minimum for its branch;
- the token's user and roles, and which documented capabilities it has
  (`edit_data_management_pipeline`, `edit_data_management_pipeline_job`,
  `edit_datasets`, `edit_spl2_datasets`);
- the Data Management app version (minimum 10.1.2507);
- the OpenAPI document's GET operations for pipelines, destinations, jobs and
  status;
- for each list operation: HTTP status, whether the app would recognise the
  response shape, ID / modified-time / runtime (INGEST/EDGE) / SPL2 fields,
  and whether `offset`/`count` pagination works;
- for the first object: the detail and status operations, and whether the
  full SPL2 is present.

It writes to `tests/fixtures/live/` (git-ignored): `openapi.json`, raw
`<name>.json` (may contain secrets: keep it local), `<name>.scrubbed.json` with
credential-like values redacted (review it before sharing), and `summary.json`.
It exits with 0 if every list operation returned a recognised response, and 1
otherwise.

## How it works

```
Scheduled search "DMX Inventory - Collect" (every 15 min, one SHC member per run)
  └─ | dmxcollect
       ├─ GET 127.0.0.1:8089/servicesNS/<user>/dmx/v1/data/{pipelines,destinations}
       │    (stored token or your session; loopback only; falls back to
       │     another working method automatically; other ways to collect
       │     are under "Collection methods";
       │     EDGE pipelines dropped, only INGEST kept)
       ├─ index=dmx_inventory  sourcetype=dmx:pipeline|destination|dataset   snapshots
       ├─ index=dmx_inventory  sourcetype=dmx:change                         added/modified/removed
       ├─ index=dmx_inventory  sourcetype=dmx:collector                      run health
       └─ KV store dmx_<type>_current                                        current state
```

- Read-only: only `GET` calls to DMX.
- Per pipeline, it also requests the full definition
  (`pipelines/{id}`, only when the list has no SPL2) and the deployment
  status (`pipelines/{id}/status`: `APPLYING`, `APPLIED`, `UNKNOWN`, ...).
  A failed status lookup is recorded as `unknown`. Destinations are listed
  with `?runtime=INGEST`. `[collector] fetch_detail`, `fetch_status` and
  `[api] *_query` control this.
- Credential-like fields (`password`, `secret`, `token`, `apiKey`,
  `secretAccessKey`, ...) are redacted before anything is indexed or stored.
- A failed fetch never updates the baseline, so it can't produce false
  "removed" events.
- A deployment-status change alone isn't a configuration change: status
  fields are left out of the change hash but still indexed.
- A KV store lock stops a manual run overlapping the scheduled one.

## Install (Splunk Cloud Victoria)

1. **Create the index** `dmx_inventory` (event index) in *Settings > Indexes*
   or with ACS: `acs indexes create --name dmx_inventory --data-type event`.
2. **Create the role** `dmx_inventory_user` (inherits `user`, search access to
   `dmx_inventory`) for people who should see the dashboards.
3. **Upload the app.** The ready-built package is
   [`releases/dmx_inventory-0.12.1.spl`](releases/dmx_inventory-0.12.1.spl):
   ```bash
   acs apps install private --acs-legal-ack Y --app-package releases/dmx_inventory-0.12.1.spl
   ```
   or *Apps > Manage Apps > Upload app*. Upload runs Splunk's vetting.
4. **Optional: store a service-account token.** There's no compulsory setup:
   by default everything runs as **your own user** (the person running the
   search or opening the page). Store a token only if collection should run
   under a dedicated account. Store it from a machine on the stack's ACS
   `search-api` allow list. The user (yours or the token's) needs the documented
   capabilities: `edit_data_management_pipeline` (definitions),
   `edit_data_management_pipeline_job` (status), and `edit_datasets` and
   `edit_spl2_datasets` (destinations). `admin_all_objects` also covers the two
   pipeline ones. These also allow writes. The app only
   makes `GET` requests, but treat the token as privileged.
   ```bash
   curl -u <admin_user> \
     https://<stack>.splunkcloud.com:8089/servicesNS/nobody/dmx_inventory/storage/passwords \
     -d name=dmx_service_account -d realm=dmx_inventory --data-urlencode password@token.txt
   ```
   Choose the credentials with `auth=` on the commands, *Run as* on the
   Connection test page, or `[collector] auth` in `dmx_inventory.conf`:
   - `auto` (default): the stored token if there is one, otherwise your user;
   - `current_user`: always your user, and the stored token isn't read;
   - `jwt`: the app creates a short-lived Splunk authentication token (a JWT)
     for your user, calls the API with it as a bearer token, and deletes it
     when the run ends. Nothing is stored. Needs token authentication enabled
     and `edit_tokens_own`. The token lives at most `[collector]
     jwt_ttl_minutes` (15) if the delete fails;
   - `token`: the stored token only.

   A scheduled search runs as its owner. To schedule collection as your user
   without a token, make yourself the owner of *DMX Inventory - Collect*
   (*Settings > Searches, reports, and alerts > Edit > Edit permissions*).
5. **Test:** open **Connection test** in the app menu and click *Submit*
   (or run `| dmxcheck`), and download the OpenAPI document from the same
   page. Then run `| dmxcollect dry_run=t` (writes nothing), then
   `| dmxcollect`.
6. **Schedule:** enable *DMX Inventory - Collect* in *Settings > Searches,
   reports, and alerts*. Optionally add actions to the change,
   stale-collection and schema-drift alerts and enable them.

All scheduled searches ship disabled.

## Connection test page

*Connection test* (admins only) checks, from the search head itself and with
the same credentials as the collector:

| Check | What it tells you |
|---|---|
| `credentials` | Which credentials are used: your user or the stored token (*Run as*) |
| `splunk_version` | Splunk Cloud version against the documented minimum for its branch |
| `identity` | Token user, roles, and any missing documented capabilities |
| `dmx_app` | This search head serves the Data Management APIs app, version 10.1.2507+ |
| `openapi` | OpenAPI document reachable (JSON or YAML); GET operations for pipelines, destinations, jobs and status |
| `openapi_get` | One contract operation and how to call it. The contract lists paths under `/servicesNS/{user}/{app}/dms/v1alpha1/data`; only the part after `/data` goes on `[api] base_path` |
| `openapi_coverage` | Which of the GET operations this app uses are in the contract |
| `list_<type>` | Each list endpoint: HTTP status (with the API's own error message on failure), whether the response shape is recognised, total, fields |

Each check is one `GET` to `127.0.0.1:8089`; nothing is written. Results are
`pass`, `warn`, `fail`, `skip` (an earlier check failed) or `info`.

**Download OpenAPI document (my user)** and **Download with stored token**
save the stack's specification unchanged (`dmx-openapi-<host>-<time>.json`)
through the app's REST endpoint `/services/dmx_inventory/openapi`
(`?auth=current_user|token|auto`; `?download=0` shows it inline). Calling it
needs `list_storage_passwords` (`sc_admin` has it). From a workstation:

```bash
curl -H "Authorization: Bearer $SPLUNK_TOKEN" -H "Accept: application/yaml" -o openapi.yaml \
  "https://<stack>.splunkcloud.com:8089/services/dmx_inventory/openapi?output_mode=json&auth=current_user"
```

### Methods of reaching the API

Splunk documents one method: a bearer token on the management port (8089)
at `/servicesNS/<user>/dmx`, where `<user>` matches the token's user. The
documentation doesn't mention any other. The page tests these, so you can
see what your stack accepts:

| Method | Runs from | Tested by | Documented |
|---|---|---|---|
| Bearer token, `:8089/servicesNS/<user>/dmx` | Search head (collector) or workstation | *Methods* table, Phase 0 probe, 8089 commands | Yes |
| Your session instead of a token | Search head (`auth=current_user`) | *Methods* table | No |
| User context `nobody` or `-` instead of the username | Search head | *Methods* table | No |
| SPL `\| rest` | Search head | Two `\| rest` panels | No |
| Splunk Web, `/en-US/splunkd/__raw/servicesNS/` | Browser, port 443 | Splunk Web buttons | No |
| Browser on port 8089 | Browser, allow-listed IP, password login | 8089 buttons | Port yes, password login no |

The *Methods* table comes from `| dmxcheck methods=t`. For each available
credential (stored token, your session) and each user context it requests
the OpenAPI document and the first list endpoint once. The `recommended`
row names the best working method and the settings for
`local/dmx_inventory.conf`, for example
`[collector] auth = current_user; [api] base_path = /servicesNS/nobody/dmx/v1/data`.
This part reads the stored token if there is one, even with *Run as: My user*.

**Alternate path.** The same page has links that call the Data Management
Service API directly through Splunk Web as the signed-in user, without the
app's code:

```
https://<stack>.splunkcloud.com/en-US/splunkd/__raw/servicesNS/<username>/dmx/openapi/v1
https://<stack>.splunkcloud.com/en-US/splunkd/__raw/servicesNS/<username>/dmx/v1/data/pipelines?output_mode=json&count=5
https://<stack>.splunkcloud.com/en-US/splunkd/__raw/servicesNS/<username>/dmx/v1/data/destinations?output_mode=json&count=5
https://<stack>.splunkcloud.com/en-US/splunkd/__raw/servicesNS/<username>/dmx_inventory/dmx_inventory/openapi?auth=current_user
```

These go to Splunk Web (port 443), not the management port, so they work
from any browser signed in to the stack, without the ACS `search-api` allow
list. The page fills in the stack, locale and username.

**Alternate path: direct console.** Enter your tenant name on the page to get
a button to the Data Management console:

```
https://px.scs.splunk.com/<your-tenant-name>
```

It opens in your browser through single sign-on. Use it to compare what the
console shows with what the checks return, or to initialise the pipelines
workspace after an HTTP 412. It's a browser path only: the app can't collect
through it, because the console's own API needs a Splunk Cloud Services token
that only Splunk's `dmx` app can obtain.

**Alternate path on port 8089.** Enter the stack host on the page to get the
same links straight to splunkd:

```
https://<stack>.splunkcloud.com:8089/servicesNS/<username>/dmx/openapi/v1
https://<stack>.splunkcloud.com:8089/servicesNS/<username>/dmx/v1/data/pipelines?output_mode=json&count=5
https://<stack>.splunkcloud.com:8089/servicesNS/<username>/dmx/v1/data/destinations?output_mode=json&count=5
https://<stack>.splunkcloud.com:8089/services/dmx_inventory/openapi?auth=current_user
```

Port 8089 needs your IP on the ACS `search-api` allow list. A browser asks
for a Splunk username and password; SSO-only users should use a token with
the PowerShell or curl command the page shows, or the Phase 0 probe. `web.conf` exposes these paths
to Splunk Web for `GET` only (`openapi/v1`, `v1/data/*` up to three levels).
If one returns 404, the path isn't exposed on that stack or the resource
name differs. Pipeline and destination responses can contain credentials:
remove secrets before sharing them.

## Collection methods

Every method feeds the same pipeline (secret scrubbing, snapshot and change
events, run health, change detection), so the dashboards don't care which
one you use. Use one method at a time for a given object type.

| # | Method | Fetches with | Runs on | Needs |
|---|---|---|---|---|
| 1 | `\| dmxcollect` (scheduled search *DMX Inventory - Collect*) | App client, stored token | Search head | Token stored; the documented method |
| 2 | `\| dmxcollect auth=current_user` | App client, your session | Search head | Nothing to set up; undocumented by Splunk |
| 3 | Automatic fallback (`[collector] method = auto`, the default) | Whichever of token or session, and user context `<user>`, `nobody` or `-`, answers first | Search head | Nothing; the method used is in `dmx:collector` (`method`, `methods_tried`) |
| 4 | `\| rest ... \| dmxingest object_type=pipelines` (searches *Collect ... via rest (alternative)*) | Splunk's `rest` command | Search head | `rest` must be able to read the API (Connection test shows it) |
| 5 | `<any search> \| dmxingest` | A lookup you uploaded, or JSON in `_raw` | Search head | You supply the complete object list |
| 6 | `scripts/dmx_collect_remote.py` | Token on port 8089 | Workstation, jump host or CI job | Python 3.8+, IP on the `search-api` allow list |
| 7 | `scripts/dmx_collect_remote.py --from-dir` | Files saved from the browser links or the Phase 0 probe | Anywhere | The exported `<type>.json` files |

The Connection test page tests methods 1 to 5 as dry runs (one panel each,
with the number of objects fetched and pass or fail; nothing is written)
and shows the commands for methods 6 and 7.

The remote script can send events three ways: `--output splunk` (port 8089,
default), `--output hec` (HTTP Event Collector, `DMX_HEC_TOKEN`), or
`--output files` (writes `<sourcetype>.ndjson` to upload with *Add Data*).
It keeps the change-detection baseline in the app's KV store (`--state kv`)
or a local file (`--state file`). With `--from-dir --output files --state
file` it needs no network access at all. Schedule it with cron or Task
Scheduler. Tokens come from `SPLUNK_TOKEN` / `DMX_HEC_TOKEN` or a hidden
prompt, never the command line.

```bash
SPLUNK_TOKEN=... scripts/dmx_collect_remote.py --stack mystack --dry-run
scripts/dmx_collect_remote.py --stack mystack
scripts/dmx_collect_remote.py --from-dir exports --output files --out-dir out --state file
```

Rules that hold for every method:
- The input must be the complete list for that type; anything missing is
  reported as removed. `| dmxingest` with no input rows writes nothing
  (unless `allow_empty=t`), and a missing file or failed request leaves the
  baseline untouched.
- A KV store lock stops two methods running at once (with `--state kv`).
- With `--state file`, the current-state KV lookups aren't updated; panels
  that read them won't change.

Not implemented, and why:
- **Modular or scripted input:** on a search head cluster it would run on
  every member and duplicate each run; the scheduled search runs once.
- **Splunk Web path (`/splunkd/__raw/`) from the collector:** it needs a
  browser login, so it's only usable from the browser. Save the responses
  and load them with method 5 or 7.
- **ACS API:** it has no pipeline or destination operations.
- **The Data Management portal's own cloud service API:** not documented
  for this use, and not reachable from a Splunk Cloud search head.

## Mapping the app to the stack's API

After the probe, compare `openapi.json` (or `openapi.yaml`: Splunk documents
the contract as YAML, and the probe saves whichever the stack returns) with the defaults. Change paths,
pagination and filters without touching code, in `local/dmx_inventory.conf`.
Edits replicate across the search head cluster.

```ini
[api]
# {user} is replaced with the token's username at run time.
base_path = /servicesNS/{user}/dmx/v1/data
openapi_path = /servicesNS/{user}/dmx/openapi/v1
pipelines_path = pipelines
destinations_path = destinations
offset_param = offset
count_param = count

[collector]
types = pipelines,destinations
runtime_include = INGEST
fetch_detail = auto        # auto | always | never
fetch_status = true

[api]
destinations_query = runtime=INGEST
pipelines_detail_path = pipelines/{id}
pipelines_status_path = pipelines/{id}/status
```

If the response shape isn't recognised, the error says which top-level keys
it found. Add the shape in `bin/dmx_inventory_lib/client.py`, and add a real
(scrubbed) sample to `tests/fixtures/`.

## Command reference

| Search | Effect |
|---|---|
| `\| dmxcollect dry_run=t` | Fetch and show normalized objects; write nothing |
| `\| dmxcollect` | Full collection run; one summary row per type |
| `\| dmxcollect types="pipelines"` | Limit to some of `pipelines,destinations` (`datasets` if configured) |
| `\| dmxcheck` | Connection test; one row per check, writes nothing |
| `\| dmxcollect auth=current_user` / `\| dmxcheck auth=current_user` | Run as yourself, ignoring any stored token |
| `\| dmxcollect auth=jwt` / `\| dmxcheck auth=jwt` | Create a short-lived token for yourself, use it as the bearer, delete it |
| `<search> \| dmxingest object_type=pipelines` | Collect from the rows of any search (`dry_run=t`, `allow_empty=t`) |
| `\| dmxcheck methods=t` | Also try every method (token and session, each user context) and recommend settings |
| `\| dmxcheck types="pipelines" openapi=f` | Test only some list endpoints, skip the OpenAPI document |

Only `admin`/`sc_admin` can run the command or read the stored token
(`metadata/default.meta`).

## Development

```bash
pip install -r requirements-dev.txt
pytest -q tests                        # no Splunk needed; probe tests need pwsh
python3 tools/build_dashboards.py      # regenerate Dashboard Studio views
python3 tools/package.py              # rebuild releases/dmx_inventory-<version>.spl
splunk-appinspect inspect releases/dmx_inventory-0.12.1.spl --mode precert --included-tags cloud
```

Tests cover parsing, secret scrubbing, diffing, the lock, the chunked
search-command protocol, and the splunklib adapters against a fake splunkd.
One test runs `dmxcollect.py` as a subprocess exactly as splunkd would. CI
(`.github/workflows/ci.yml`) runs the tests and the AppInspect cloud checks.

The `.spl` build is reproducible (fixed timestamps, sorted entries), so the
same source always gives the same file on any OS. After changing anything
under `dmx_inventory/`, run `python3 tools/package.py` and commit the new
`.spl`. CI fails if the committed package doesn't match the source. To
release a new version, bump `version` in `default/app.conf` (both places)
and `bin/dmx_inventory_lib/__init__.py`, then rebuild.

```
dmx_inventory/            the Splunk app (this is what gets packaged)
  bin/dmxcollect.py       collector command
  bin/dmxcheck.py         connection test command
  bin/dmx_openapi_handler.py  REST endpoint for the OpenAPI download
  bin/dmx_inventory_lib/  collector logic (client.py is the only DMX-aware module)
  lib/splunklib/          Splunk SDK for Python 3.0.1 (Apache 2.0), AI extras removed
  default/                confs, dashboards, nav, setup page
tests/                    pytest suite and synthetic fixtures
releases/                 built .spl package (committed)
scripts/                  package.sh, phase0_probe.ps1, phase0_probe.sh, dmx_collect_remote.py (collect from outside Splunk)
tools/                    package.py (reproducible .spl build), dashboard generator
```
