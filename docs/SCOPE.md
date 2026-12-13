# DMX Inventory App for Splunk Cloud: Scope

| | |
|---|---|
| **Status** | v0.12.1 built (generated-token option; field names, paging and contract paths from Splunk's API walkthrough), aligned with the DMX API handover of 4 Dec 2026; not yet run on a stack. See §14 and §15 |
| **Date** | 2026-11-09 |
| **Source** | *Splunk Cloud Ingest Processor (DMX): Inventory & App Integration Handover*; *Splunk Cloud Ingest Processor pipeline inventory* (engineering handover, 4 Dec 2026) |
| **Target platform** | Splunk Cloud Platform, **Victoria experience**, with **Ingest Processor** enabled, **clustered search heads** (all confirmed) |
| **Working app ID** | `dmx_inventory` (label: "DMX Inventory") |

---

## 1. Problem

Ingest Processor (part of the Data Management Experience, DMX) pipelines,
destinations and datasets are only visible inside the Data Management UI. There
is no searchable record of:

- which pipelines exist, what SPL2 they run, and where they route data;
- which destinations exist and which pipelines use them;
- what changed between two points in time, and who changed it.

Admins can't report on, alert on or audit pipeline configuration using normal
Splunk searches.

## 2. Goal

A **private Splunk Cloud app** that collects pipeline, destination and dataset
metadata on a schedule, writes it to an index, and shows it in dashboards.
The DMX configuration then becomes searchable, comparable over time and
alertable.

### In scope (MVP)
1. Scheduled collection from the three DMX management endpoints:
   `pipelines`, `destinations`, `datasets`.
2. Raw snapshots written to a dedicated index (`dmx_inventory`) as JSON events.
3. A KV store "current state" table per object type for fast lookups.
4. Change detection: emit a `dmx:change` event when an object is added, removed
   or modified (content hash diff).
5. Dashboards (Dashboard Studio): Overview, Pipelines, Destinations, Datasets,
   Change history.
6. Setup page for the service-account token and collection interval.
7. Passes Splunk Cloud private-app vetting (AppInspect, cloud tags).

### Out of scope (MVP)
- **Creating, editing, deleting or deploying pipelines.** The app is read-only.
- Throughput or volume metrics per pipeline. Revisit in Phase 3 if a supported
  metrics source exists.
- Multi-stack or multi-tenant aggregation from one app instance.
- Splunkbase publication (see Risk R2).
- Edge Processor inventory (different control plane; possible later extension).

## 3. Assumptions that must be validated first (Phase 0 spike)

The handover describes these APIs as **internal and undocumented**. Nothing
should be built until the following are confirmed on the target stack:

| # | Assumption | How to validate | If false |
|---|---|---|---|
| A1 | `GET /services/v2/dmx/{pipelines,destinations,datasets}` exist on the stack's management port and return JSON | Run `curl` against `https://<stack>.splunkcloud.com:8089/...` with an `sc_admin` token. Capture sample responses into `tests/fixtures/`. | Find the real API the Data Management UI calls (browser dev tools on the DMX pages). It may be a Splunk Cloud Services (SCS) tenant API rather than splunkd. Rescope auth and transport. |
| A2 | The endpoints are reachable **from inside the search head** at `https://127.0.0.1:8089` (i.e. via `splunk.rest` / `splunklib`) | Throwaway private app with a minimal custom REST handler that calls the endpoint and returns the status code. | If they're only reachable externally, the app needs outbound HTTPS to its own stack. That may be blocked and needs a support ticket. |
| A3 | A **non-`sc_admin`** role with specific capabilities can read them | Create a test role; add capabilities one at a time. | The service account needs `sc_admin`. Record this as an accepted risk. |
| A4 | Response is paginated or unpaginated, and roughly how large it is | Check for `offset`/`count`/`next` fields and `total` in samples. | Adjust the collector. |
| A5 | Pipeline objects carry a stable ID and a modified timestamp or version | Inspect samples. | Fall back to hashing the full object for change detection. |
| A6 | The session key of the scheduled search's owner can **not** read DMX | Log the status code from inside the command. | If it can, the stored token isn't needed. Simpler and safer. |
| A7 | DMX state is the same whichever cluster member calls the endpoint | Call the endpoint on two members and compare. | If not, state which member is authoritative; this would be unusual. |

**Phase 0 output:** sample JSON for each endpoint, a confirmed auth model, the
minimum role or capabilities, and a go/no-go decision.

## 4. Users

| Persona | Needs |
|---|---|
| Splunk platform admin | See every pipeline and its SPL2; spot unused destinations; get alerted on changes. |
| Security / audit | Prove what ingest-time filtering and masking was in force at a given date. |
| Data owner / app team | Find which pipeline touches their sourcetype and where it lands. Read-only access to dashboards. |

## 5. Architecture

```
 Splunk Cloud search head cluster (Victoria experience)
 ┌─────────────────────────────────────────────────────────────────┐
 │ dmx_inventory app (replicated to every member)                  │
 │                                                                 │
 │  Setup page ──► storage/passwords  (service-account token,      │
 │                                     replicated across the SHC)  │
 │                                                                 │
 │  Scheduled search "DMX Inventory - Collect"  every 15 min       │
 │  (SHC captain dispatches it: runs on ONE member per interval)   │
 │     | dmxcollect                                                │
 │        │  custom generating command                             │
 │        │  GET https://127.0.0.1:8089/services/v2/dmx/<type>     │
 │        │  (Authorization: Bearer <token>)                       │
 │        ├──► index=dmx_inventory  sourcetype=dmx:<type>          │
 │        ├──► index=dmx_inventory  sourcetype=dmx:change          │
 │        ├──► index=dmx_inventory  sourcetype=dmx:collector       │
 │        └──► KV store  dmx_<type>_current  (replicated)          │
 │                                                                 │
 │  Dashboards (Studio) ── search index + inputlookup KV store      │
 │  Saved searches: change alert, stale-collection alert           │
 └─────────────────────────────────────────────────────────────────┘
```

### Why this pattern
- **Scheduled search, not a modular input.** The search heads are clustered.
  A modular input in an app is installed on every member, so it could run on
  several members at once and produce duplicate snapshots and change events.
  The SHC scheduler sends each scheduled search to exactly one member per run,
  so the collector runs once per interval with no locking code. This replaces
  the modular input from the earlier draft.
- **Custom generating command (`| dmxcollect`).** Holds all collection logic in
  Python. It can also be run by hand by an admin ("refresh now"), which
  replaces the optional REST handler. A KV store run lock (`dmx_collector_lock`,
  expires after 10 minutes) stops a manual run overlapping a scheduled one.
- **Index and history.** History and auditability, without needing users to
  hold DMX rights. The internal-API dependency is isolated in one Python module.
- **Service-account token in `storage/passwords`.** Replicated across the
  cluster, so whichever member runs the search can read it. Scheduled searches
  run as their owner, who probably can't read DMX (see A6).
- **Dashboards read only from the index and KV store.** Dashboards never call
  the DMX API directly, so viewers need no elevated rights.
- **No JavaScript calling the API from dashboards.** That would require each
  viewer to have DMX rights, and Splunk Cloud vetting discourages custom JS.
- **Writes go through splunkd.** Events are sent with the SDK's
  `index.submit()` (`receivers/simple`) from the member that ran the search.
  They're forwarded to the indexers like any other search-head data. Very low
  volume (one event per object per run), but it does count against licence.

## 6. App package layout

```
dmx_inventory/
├── app.manifest
├── default/
│   ├── app.conf                 # id, version, label, is_configured, install
│   ├── commands.conf            # dmxcollect → bin/dmxcollect.py (python3, chunked=true)
│   ├── searchbnf.conf           # syntax/help for dmxcollect
│   ├── authorize.conf           # role dmx_inventory_user; capability to run dmxcollect for admins only
│   ├── indexes.conf             # NOT shipped on Cloud: index created via ACS/UI
│   ├── props.conf               # KV_MODE=json, TIME_PREFIX, TRUNCATE=0 for dmx:*
│   ├── collections.conf         # dmx_pipelines_current, dmx_destinations_current, dmx_datasets_current
│   ├── transforms.conf          # lookup definitions for the KV collections
│   ├── macros.conf              # `dmx_index` → index=dmx_inventory
│   ├── savedsearches.conf       # collect (every 15 min), change alert, stale-collection alert; all disabled by default
│   └── data/ui/
│       ├── nav/default.xml
│       └── views/               # overview, pipelines, destinations, datasets, changes, setup
├── metadata/default.meta        # read for all; write admin; dmxcollect/passwords admin-only
├── bin/
│   ├── dmxcollect.py            # custom generating command (splunklib.searchcommands)
│   └── dmx_inventory_lib/
│       ├── client.py            # the ONLY module that knows DMX URLs and shapes
│       ├── normalize.py         # raw object → flat event fields
│       └── state.py             # KV store read/write, run lock, hashing, diff
├── lib/splunklib/               # vendored Splunk SDK for Python
└── static/appIcon*.png
```

Repository extras (not packaged): `tests/` (pytest with fixture JSON),
`scripts/package.sh` (builds the `.tgz`), and CI running `pytest` plus
`splunk-appinspect inspect --mode precert --included-tags cloud`.

## 7. Data model

### Snapshot events: `sourcetype=dmx:pipeline | dmx:destination | dmx:dataset`
One event per object per collection run. JSON keeps the raw object under
`raw`, plus normalized top-level fields:

| Field | Meaning |
|---|---|
| `collection_id` | UUID for the run; groups all objects from one poll |
| `object_type` | `pipeline` / `destination` / `dataset` |
| `object_id`, `name` | Stable identifier and display name |
| `status` | e.g. deployed / draft / error (as returned) |
| `modified_time`, `modified_by` | If available (A5) |
| `content_hash` | SHA-256 of the canonicalized `raw` object |
| `pipeline_spl2` | Pipeline only: SPL2 text |
| `source_filter` | Pipeline only: the partition/sourcetype it applies to |
| `destination_ids` | Pipeline only: multivalue list of referenced destinations |
| `destination_type` | Destination only: Splunk index, S3, etc. |
| `raw` | Untouched API object |

**Secrets:** `normalize.py` removes any credential-like keys (`password`,
`secret`, `token`, `access_key`, `*_key`) from destination objects **before**
indexing. Required, and tested.

### Change events: `sourcetype=dmx:change`
`change_type` (added / removed / modified), `object_type`, `object_id`, `name`,
`old_hash`, `new_hash`, `changed_fields` (top-level keys that differ),
`collection_id`.

### Run health: `sourcetype=dmx:collector`
One event per run: `collection_id`, per-endpoint `http_status`, `object_count`,
`duration_ms`, `error`. Drives the "stale collection" alert and the health
panel.

### KV store
`dmx_<type>_current`: `_key = object_id`, plus normalized fields,
`content_hash` and `last_seen`. Rewritten by each successful run, which is also
the diff baseline.

## 8. Dashboards

| View | Content |
|---|---|
| **Overview** | Counts of pipelines, destinations and datasets; last successful collection; changes in the last 7 days; collector errors |
| **Pipelines** | Table: name, status, source filter, destinations, modified. Drilldown shows the SPL2 and the change history for that pipeline |
| **Destinations** | Table plus "used by N pipelines"; flag destinations with no pipelines |
| **Datasets** | Table of local and remote datasets and the processors that link to them |
| **Change history** | Timeline of `dmx:change`; filter by type, object or time; side-by-side of old and new SPL2 via `content_hash` lookup |
| **Setup** | Token entry (written to `storage/passwords`), schedule, enable the collect search |

## 9. Security & Splunk Cloud constraints

- **Read-only.** Only `GET` calls to DMX. The token's role should have no write
  capabilities if A3 allows.
- **Token storage.** `storage/passwords` with the app realm, readable only by
  the admin role (`metadata/default.meta`). Never logged. Never sent anywhere
  except `127.0.0.1:8089`.
- **TLS.** Don't copy the handover's `curl -k`. Use the SDK's default
  verification. A loopback management-port call is acceptable.
- **Index.** Splunk Cloud apps can't create indexes via `indexes.conf`. Create
  `dmx_inventory` with ACS (`acs indexes create`) or the UI before install.
  Retention to be decided (suggest 1 year for audit use).
- **Vetting.** Python 3 only, no compiled binaries, no outbound network, no
  `eval`/`exec`, no hard-coded credentials, no custom JS. Must pass AppInspect
  with `cloud` tags before upload.
- **Install path (Victoria).** Self-service private app install, either by
  uploading in *Apps → Manage Apps → Upload* or with ACS
  (`acs apps install private --acs-legal-ack Y --app-package dmx_inventory.tgz`).
  Upload runs automated vetting. Needs an `sc_admin` user. No Splunk support
  ticket is needed for install or upgrades.
- **Search head cluster (confirmed).**
  - The app is installed once and replicated to every member.
  - Collection runs as a scheduled search, which the captain dispatches to one
    member per interval. It calls DMX on that member's own loopback
    management port (`127.0.0.1:8089`, assumption A2).
  - `storage/passwords` and the KV store are replicated, so the token and
    current-state tables are the same on every member.
  - Schedule window: set `schedule_window = 5` so a busy scheduler can delay
    the run slightly rather than skip it.
  - Don't use `| collect` or `| outputlookup` inside the collect search. The
    command writes to the index and KV store itself, so one run has one
    consistent result.
- **Permissions.** Dashboards and KV lookups shared to a `dmx_inventory_user`
  role. Inputs, setup and the optional REST endpoint are admin-only.

## 10. Delivery plan

Rough estimates for one developer familiar with Splunk app development.

| Phase | Deliverables | Estimate |
|---|---|---|
| **0. Spike** | Validate A1–A6; capture fixture JSON; go/no-go | 2–3 days |
| **1. Collector MVP** | Repo skeleton, packaging, `client.py`, `normalize.py` (with secret scrubbing), `dmxcollect` command writing snapshots and `dmx:collector`, scheduled collect search, KV run lock; pytest on fixtures; AppInspect clean | 4–5 days |
| **2. State & dashboards** | KV store, diff and `dmx:change`, five dashboards, setup page, saved-search alerts | 4–6 days |
| **3. Hardening** | Pagination and retry/backoff, schema-drift detection (alert when unexpected fields appear or required ones go missing), admin docs, install on target stack, UAT | 3–4 days |
| **Optional** | Edge Processor inventory; pipeline volume metrics | TBD |

**Total MVP: about 13–18 developer-days**, excluding vetting and approval wait
times.

## 11. Risks

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | Internal API changes shape or moves | Collector breaks silently | All URLs and parsing live in `client.py`. Schema-drift and stale-collection alerts. Version-pinned fixtures in tests. |
| R2 | Undocumented API use blocks Splunkbase or vetting | Can't ship publicly | Ship as a **private** app only. Ask Splunk support to confirm supportability. |
| R3 | Service account needs `sc_admin` | Over-privileged stored credential | Least-privilege role if A3 allows. Token rotation procedure. Admin-only ACLs on the password store. |
| R4 | Destination objects contain credentials | Secrets indexed | Mandatory scrubbing in `normalize.py` with unit tests. Review the Phase 0 samples for sensitive fields. |
| R5 | Endpoints not reachable from the search head (A2) | Architecture invalid | Find out in Phase 0, before any build work. Fallback: external collector posting via HEC. |
| R6 | Large SPL2 bodies exceed event limits | Truncated events | `TRUNCATE = 0` for `dmx:*`. Measure sizes in Phase 0. |
| R7 | Duplicate runs on the search head cluster (manual run overlapping a scheduled one, or a scheduler retry) | Duplicate snapshots and false change events | One scheduled search, not a modular input. KV store run lock with expiry. Change events keyed on `collection_id`, so duplicates can be spotted. |
| R8 | Scheduler skips the collect search when the cluster is busy | Gaps in history | `schedule_window`, a modest priority, and the stale-collection alert. |

## 12. Acceptance criteria (MVP)

1. Installed as a private app on the target stack; AppInspect `cloud` checks pass.
2. With the input enabled, every pipeline, destination and dataset shown in the
   Data Management UI appears in `index=dmx_inventory` within one interval.
   Counts match.
3. Creating, editing or deleting a test pipeline produces exactly one matching
   `dmx:change` event within one interval.
4. No credential values appear in the index. Verified by searching for known
   test secrets.
5. A user with only `dmx_inventory_user` can view all dashboards and can't read
   the token or change inputs.
6. If the token is revoked, the run logs an error in `dmx:collector` and the
   stale-collection alert fires.
7. On the search head cluster, each interval produces exactly one
   `collection_id`: `index=dmx_inventory sourcetype=dmx:collector | stats dc(host) count by collection_id`
   shows `count = 1` for every run over 24 hours.
8. Collection keeps running after the current cluster captain is restarted
   or changes.

## 13. Open questions

1. Target stack name and Splunk Cloud version. (Confirmed: Victoria,
   Ingest Processor enabled, clustered search heads.) Is there also a separate
   standalone search head (for example an ES search head) where the app should
   or shouldn't be installed?
2. Is `sc_admin` acceptable for the service account, or must least privilege
   be proven first?
3. Retention requirement for `dmx_inventory` (audit-driven?).
4. Collection interval: is 15 min enough, or is near-real-time change detection
   needed?
5. Should change alerts go to email, Slack or ITSI? Who receives them?
6. Is Edge Processor in use too, and should it be covered later?

## 14. Build notes (v0.1.0)

What's built follows this scope, with these differences:

- **Built before Phase 0.** Endpoint paths, pagination parameters and
  credential names are settings in `dmx_inventory.conf`. The response parser
  accepts lists, `{items|results|entry|data|...}` objects and Splunk Atom-style
  entries. Phase 0 is still required. Use `scripts/phase0_probe.ps1`
  (Windows) or `scripts/phase0_probe.sh`, then `| dmxcollect dry_run=t`.
- **Setup page is instructions, not a form.** Writing to `storage/passwords`
  from a dashboard needs custom JavaScript or a REST handler. Both add vetting
  risk, so the token is stored with one `curl` call (README step 4). The setup
  page shows whether a token is stored and recent runs.
- **Session-key fallback.** If no token is stored, the command uses the
  running user's session. That's useful for a first test as `sc_admin` and
  answers Phase 0 assumption A6.
- **Python 3.13+ / Splunk 10.2+.** Current AppInspect cloud checks require
  `python.required = 3.13` or `3.14` for custom commands, and recommend Splunk
  SDK 3.x (which needs Python 3.13).
- **`dmx_inventory_user` role** isn't shipped in the app. Create it in Splunk
  Cloud. The app's metadata already grants it read access.
- **Schema drift** is reported per run (`new_keys` / `missing_keys` in
  `dmx:collector`) with a disabled alert.
- **Verification:** 64 offline tests, including an end-to-end subprocess run
  against a fake splunkd. AppInspect `--mode precert --included-tags cloud`
  shows 0 failures and 0 errors (4 informational warnings). The dashboards
  haven't been rendered in a real Splunk yet.

## 15. Handover 2: Data Management Service API (4 Dec 2026)

The second handover replaces the guessed endpoint (`/services/v2/dmx/...`)
with Splunk's documented Data Management Service API. No live tenant was
queried for it either.

### Confirmed by Splunk's documentation

- URL structure: `https://<search head>:8089/servicesNS/<user>/dmx`, with the
  OpenAPI document at `/openapi/v1` and resources under `/v1/data/`.
  `<user>` is the authenticated user.
- Minimum versions: Data Management app 10.1.2507; Splunk Cloud
  10.1.2507.29, 10.2.2510.24, 10.3.2512.20, 10.4.2604.11, 10.5.2605.11, 10.6.
- Capabilities: `edit_data_management_pipeline` (definitions),
  `edit_data_management_pipeline_job` (deployment status),
  `edit_datasets` and `edit_spl2_datasets` (destinations). These may also
  grant writes. The app and probe only make `GET` requests.
- Ingest Processor (`INGEST`) and Edge Processor (`EDGE`) definitions share
  the API; only `INGEST` is in scope.

### Still unverified (the probe answers these)

Exact resource names, pagination, response envelopes and fields, whether list
results include SPL2 and bindings, status coverage for `INGEST`, whether
saved and deployed revisions can be told apart, and whether `| rest` works
against these endpoints.

### Changes in v0.2.0

| Area | Change |
|---|---|
| Endpoint | `base_path = /servicesNS/{user}/dmx/v1/data`; `{user}` is the token's username from `authentication/current-context`, URL-encoded |
| Types | Default `types = pipelines,destinations`; datasets only if configured |
| Runtime | `runtime_include = INGEST`; `EDGE` pipelines dropped and counted (`excluded_by_runtime`, `missing_runtime` in `dmx:collector`); unapplied definitions kept |
| Hashing | Deployment and observation fields (`hash_exclude_fields`) are left out of `content_hash`, so a status change alone isn't a configuration change; they're still indexed |
| Records | New `runtime` field in snapshots and KV store |
| PowerShell probe | Checks versions against the documented minimums, the documented capabilities and the Data Management app version; downloads `openapi.json`, lists its GET operations, works out whether the spec includes `/v1/data`, then calls list, detail and status operations for the first object. New parameters `-User -App -DataPrefix -Resources -SkipOpenApi` |
| Shell probe | Same URL structure; downloads `openapi.json` |

### Not done yet (needs the OpenAPI contract)

1. **Detail fetch.** If the list omits SPL2 or bindings, fetch each
   definition and keep the SPL2 module and source partition separately.
2. **Destination bindings.** Join each SPL2 destination variable to its
   binding and dataset ID; keep unresolved variables visible.
3. **Deployment status** as an independent collection (`deployment_status`,
   `applied`, `observed_at`, revision), every 5 minutes if supported; unknown
   on failure.
4. **Tenant key and `complete` flag.** Records keyed by tenant and pipeline
   ID; run health gets an explicit `complete`. Today a partial run is
   `status=partial` and leaves the baseline untouched for the failed type,
   which already suppresses false "removed" events.
5. **Sourcetype naming.** The handover suggests `splunk:dmx:*`
   (`splunk:dmx:pipeline`, `...:pipeline:status`, `...:collection:health`).
   The app uses `dmx:*`. Decision needed before the first install, because
   renaming later splits history.
6. **Later phase:** route derivation from SPL2 (nested `thru`/`route`,
   branch-specific index and sourcetype changes, unresolved dynamic
   expressions), JSON export for Pipeline Explorer, and publishing to
   DelveCat.

### First milestone

Before enabling the schedule: run the probe, then `| dmxcollect dry_run=t`,
and match one known pipeline's full SPL2, source selection, destinations and
status against the Pipelines UI.

### Handover acceptance checklist

| Check | How |
|---|---|
| Save the OpenAPI document and a sanitised example of each response | Probe writes `openapi.json` and `*.scrubbed.json` |
| Reconcile the INGEST count, applied and unapplied, against the UI | `dmx:collector` counts and `excluded_by_runtime`; manual UI check |
| Full SPL2, partition and every binding for one multi-route pipeline | Needs items 1–2 above |
| Unchanged second run gives no configuration change | `test_second_run_reports_only_real_changes`, `test_status_only_change_is_not_a_config_change` |
| A failed page keeps the previous inventory | `test_failed_fetch_keeps_baseline_and_reports_partial` |
| No credentials in logs, screenshots or fixtures | Secret scrubbing (`test_secrets_never_written`); probe's scrubbed copies; review before sharing |

Open question 2 (§13) now has more weight: the documented capabilities allow
writes, so a least-privilege role is not read-only.

### v0.3.0: Connection test page

- **Connection test** view (admins only) runs `| dmxcheck`: credentials,
  Splunk Cloud version, identity and documented capabilities, Data Management
  app version, OpenAPI document, and one `GET` (count=1) per list endpoint.
  The same checks as the Phase 0 probe, but from the search head with the
  collector's credentials, so it also covers network and token issues the
  workstation probe can't see.
- **Download OpenAPI document** button: persistent REST endpoint
  `/services/dmx_inventory/openapi` (`restmap.conf`, exposed to Splunk Web
  in `web.conf`), requires `list_storage_passwords`. Returns the document
  unchanged as an attachment after checking it's OpenAPI JSON. This covers
  the handover's first acceptance item without a workstation on the ACS
  allow list.
- The page uses Simple XML 1.1 without custom JavaScript (no extra vetting
  risk). AppInspect cloud checks: 0 failures.

### v0.4.0: setup is optional; run as the current user

- `app.conf` no longer sets `setup_view` (and no `is_configured`), so
  Splunk doesn't send users to the Setup page first. Setup is relabelled
  *Setup (optional)*.
- New `[collector] auth = auto | token | current_user` (default `auto`), and
  `auth=` on `| dmxcollect` and `| dmxcheck`, `?auth=` on the OpenAPI
  endpoint. `current_user` uses the caller's own session and never reads the
  stored token; `token` refuses to run without one. Runs as the current user
  are recorded as `auth_mode=current_user` (previously `search_session_key`).
- Connection test page: *Run as* choice (default *My user*) and a download
  button per mode.
- A scheduled search runs as its owner, so scheduled collection without a
  token needs a real user as the saved search's owner.

### v0.5.0: alternate path through Splunk Web

- The Connection test page has links that call the Data Management Service
  API directly from the browser as the signed-in user:
  `/<locale>/splunkd/__raw/servicesNS/<user>/dmx/openapi/v1` and
  `.../dmx/v1/data/{pipelines,destinations}`, plus the app's own download at
  `.../servicesNS/<user>/dmx_inventory/dmx_inventory/openapi`. Locale and
  user come from the `$env:locale$` and `$env:user$` dashboard tokens.
- `web.conf` exposes `openapi/v1` and `v1/data/*` (up to three levels) for
  `GET` only. splunkd still checks the user's session and capabilities.
- Unverified until tried on the stack: whether these expose patterns apply
  under `servicesNS/<user>/<app>/`, and whether the Data Management app
  serves its endpoints to Splunk Web this way.

### v0.6.0: alternate path on the management port

- Connection test page: a *Stack host* box; once filled in, links to
  `https://<stack>:8089/servicesNS/<user>/dmx/{openapi/v1,v1/data/...}` and
  `https://<stack>:8089/services/dmx_inventory/openapi`, plus PowerShell and
  curl commands that use a bearer token (input hidden). A dashboard can't read
  the browser's host name without custom JavaScript, hence the box.
- Needs the ACS `search-api` allow list; a browser prompts for basic
  authentication, which SSO-only users don't have.

### v0.7.0: multiple access methods

**Research (Splunk documentation, read 4 Dec 2026).** Pages read: the Data
Management Service API overview for Splunk Cloud Platform and its pipelines,
destinations, Edge Processors, data-management and initialize-workspace pages.

- Base URL: `https://{splunk_host}:{splunk_port}/servicesNS/{user}/dmx`;
  resources under `/v1/data/`; `{user}` is "the Splunk user context that
  matches the authenticated caller".
- Authentication: bearer token only ("All API requests require a bearer
  token in the Authorization header"). Session keys, basic authentication,
  Splunk Web proxy paths, `| rest`, and `nobody` or `-` as the user context
  are not mentioned.
- "If your environment blocks port 8089, you cannot use the Data Management
  Service API."
- OpenAPI: "Append /openapi/v1 to the base URL"; format and parameters not
  stated.
- Operations listed: pipelines (list, get, create, update, delete,
  deployment status, apply, cancel); destinations (list only,
  "discovery-only"); Edge Processors; sourcetype sync. Pagination and
  request or response examples aren't in the pages read.
- Edge Processor operations need `edit_edge_processor` and
  `edit_data_management_edgeprocessor` (not needed for this app).
- "API endpoints, request and response schemas, and behavior are subject to
  change in future releases."

**Consequences.** Running as the current user (session) is undocumented, so
it's tested rather than assumed. Destinations have no detail operation, so
binding resolution must use the list. Pipeline deployment status is a
documented GET.

**Implemented.**

- `| dmxcheck methods=t`: for each available credential (stored token,
  caller's session) and each user context (the username, `nobody`, `-`),
  one GET of the OpenAPI document and one of the first list endpoint. A
  `method` row each, and a `recommended` row with the settings to use. The
  preference is: fully working, then the documented user context, then the
  token.
- Connection test page: *Methods* table, two `| rest` panels (native SPL
  method), and a table of all methods with where each runs and whether it's
  documented. The Splunk Web and port 8089 browser paths from v0.5.0 and
  v0.6.0 are the remaining methods.
- The collector needs no code change to use another method: `[collector]
  auth` and `[api] base_path` / `openapi_path` select it.

### v0.8.0: collection methods

All methods share `collector.run`, so events, change detection and run
health are identical; `dmx:collector` records `auth_mode` and `method`.

| Method | Implementation |
|---|---|
| App client with stored token (documented) | `| dmxcollect` |
| App client with the caller's session | `| dmxcollect auth=current_user` |
| Automatic fallback | `[collector] method = auto` (default): `methods.select` probes credential x user context (`<user>`, `nobody`, `-`) with one GET of one object each, configured method first; `methods_tried` is recorded. `configured` turns it off |
| `rest` command | `| rest ... | dmxingest object_type=...`; two disabled saved searches and the `dmx_api_data` macro |
| Any search results | `| dmxingest` (lookup upload, JSON in `_raw`) |
| Outside Splunk over port 8089 | `scripts/dmx_collect_remote.py` (stdlib only; events to 8089, HEC or files; baseline in KV store or a local file) |
| Outside Splunk from exported files | `scripts/dmx_collect_remote.py --from-dir` |

Safety that applies to all: zero input rows or a missing file never counts
as "everything removed"; a failed fetch leaves the baseline alone; the KV
lock prevents overlapping runs.

Considered and not implemented: modular/scripted inputs (run on every SHC
member), the Splunk Web proxy path from the collector (needs a browser
session), ACS (no pipeline operations), and the Data Management portal's
cloud service API (undocumented for this, unreachable from the search head).

Still unverified on a stack: which of the search-head methods the API
accepts, whether `rest` can parse its responses, and the `nobody`
user context in the `dmx_api_data` macro.

### v0.9.0: collection methods on the Connection test page

- One dry-run panel per search-head method: `dmxcollect` with the stored
  token, as the current user, and with automatic fallback; `rest` +
  `dmxingest` for pipelines and destinations; and `dmxingest` on a built-in
  sample object. Each shows pass/warn/fail, the object count, the method
  used and any error. All use `dry_run=t`, so the page never writes.
- Commands for the two outside-Splunk methods.
- Dry-run rows now carry `method` and `auth_mode`.

### v0.10.0: review against the Splunk Community API walkthrough

**Source.** *Manage Ingest Processor pipelines end to end with APIs*
(Splunk Community Blog, ba-p/764440) and its Edge Processor companion
(ba-p/764436). The pages refuse automated access (HTTP 403), so this is
based on search-engine summaries of them, not the full text. Request and
response bodies were not visible. Re-check against the page or the stack's
OpenAPI document.

**What the summaries show.**

- `$DM_API` is `servicesNS/{user}/dmx/v1/data` (confirms the base path).
- `$DM_API/pipelines/$PIPELINE_ID` (one pipeline),
  `$DM_API/pipelines/$PIPELINE_ID/status`, `.../apply`.
- `$DM_API/destinations?runtime=EDGE`: destinations take a `runtime`
  query parameter.
- Pipelines carry `runtime: "INGEST"`; the API rejects `processorIds` for
  INGEST pipelines with 400.
- Status values `APPLYING`, `APPLIED` and `UNKNOWN`; `APPLYING` and
  `UNKNOWN` can be temporary; applying took a few seconds to about 40.
- 403 when a capability is missing; 412 when the tenant's pipelines
  workspace was never initialised.

**Fixed or added.**

| Change | Detail |
|---|---|
| Deployment status | `GET pipelines/{id}/status` per pipeline into `deployment_status` (the record's `status`). A failed lookup is `unknown` and never fails the run; if the operation doesn't exist (404/405 on the first pipeline) it stops asking. Not part of the change hash |
| Full definition | `GET pipelines/{id}` when the list entry has no SPL2 (`fetch_detail = auto`), merged over the list entry. If only some pipelines return it the run fails for pipelines and the baseline is kept (otherwise missing SPL2 would look like a modification); if none do, list data is used |
| Destinations | Listed with `?runtime=INGEST` (`[api] destinations_query`). HTTP 400 with extra parameters triggers one retry without them |
| Error hints | 412: initialise the pipelines workspace in the UI; 400: a rejected parameter |
| Connection test | New rows `detail_pipeline` (is SPL2 in the detail or the list?) and `status_pipeline` (the status value); the destinations row says whether `?runtime=INGEST` was accepted |
| Settings | `[api] pipelines_query`, `destinations_query`, `datasets_query`, `pipelines_detail_path`, `pipelines_status_path`; `[collector] fetch_detail`, `fetch_status`, `max_enrich_requests`; `deployment` added to `hash_exclude_fields` |

This closes items 1 and 3 of "Not done yet" in the handover section above,
except the separate 5-minute status schedule: status is collected with each
run. `| dmxingest` doesn't do the per-pipeline requests, because it has no
API client; the remote script does.

**Still open.** Field names in the detail and status responses (the code
accepts `status`, `deploymentStatus`, `deployment_status`, `state`, and
several SPL2 names), whether pipelines accept `?runtime=INGEST` (left off
by default, filtered locally), pagination, and destination bindings.

### v0.11.0: corrections from the full article

**Source.** The same article, now read in full from a PDF the app owner
supplied. This replaces the search-summary reading above.

**What the article shows.**

- The contract (`openapi/v1`) lists operations under
  `/servicesNS/{user}/{app}/dms/v1alpha1/data`. That prefix is not called.
  The part after `/data` is appended to `servicesNS/{user}/dmx/v1/data`.
- Auth is basic (`-u user:password`) or `Authorization: Bearer <token>`.
- Capabilities: `edit_data_management_pipeline` **or** `admin_all_objects`
  (create, read, delete); `edit_data_management_pipeline_job` **or**
  `admin_all_objects` (apply, cancel, status).
- A pipeline has `id`, `name`, `description`, `runtime: "INGEST"`,
  `pipelineBody` (the SPL2), `sampleData` and `sourceFilters`
  (`[{key, operator, values}]`). INGEST pipelines carry no destination
  binding: `$destination` is a reserved, system-managed sink.
- `GET pipelines/{id}/status` returns `.status`: `APPLYING`, `APPLIED`,
  `UNKNOWN`, `FAILED` or `CANCELED`. A pipeline that was created and never
  applied reports `CANCELED`.
- 412 `precondition-failed`: the response `message` holds the URL to open
  to initialise the workspace.
- A HEC token with indexer acknowledgment needs
  `X-Splunk-Request-Channel`.
- The article never lists pipelines or destinations, so the list
  operations, pagination and `?runtime=` on a list are still unconfirmed.
  The earlier note about `destinations?runtime=EDGE` came from the Edge
  Processor companion article's summary.

**Fixed or added.**

| Change | Detail |
|---|---|
| SPL2 field | `pipelineBody` is read first. Before this, an article-shaped pipeline had an empty `pipeline_spl2` and `fetch_detail = auto` made a detail request per pipeline for nothing |
| Source filter | `sourceFilters` is read into `source_filter` |
| Phase 0 probe | Contract paths are reduced to the part after `/data` before use. With the real prefix the probe previously found no list operations (every path had two placeholders) and would have called a wrong base. `summary.json` now gives both `path` and `resource` per operation, and `resource_base` always ends in `/v1/data` |
| Connection test | `openapi_get` rows say how to call each operation; new `openapi_coverage` row; `admin_all_objects` counts for the two pipeline capabilities |
| Error text | Failures include the API's own `message` (first 400 characters), so a 412 shows the URL to open |
| Remote script | HEC submits send one `X-Splunk-Request-Channel` per run |

### v0.11.1: the *List pipelines* API reference

**Source.** The Data Management Service API reference page *List
pipelines*, pasted by the app owner.

**Confirmed.** `GET /servicesNS/{user}/dmx/v1/data/pipelines`, bearer
auth, query parameters `count` (0 = all), `offset` (default 0) and
`jobId`. No `runtime` parameter, so EDGE pipelines are filtered locally.
The response is `{"items": [...], "pagination": {"total", "perPage",
"offset"}}`. The list carries `pipelineBody`, so no detail request is
needed. Items also have `parameters` (`[{name, type: "DESTINATION",
destinationId, destinationName}]`), `createdAt`, `updatedAt`,
`publishedAt`, `createdBy`, `updatedBy`. No status field: status comes
from `pipelines/{id}/status`.

| Change | Detail |
|---|---|
| Paging | `pagination.total` is read (Python and the probe). Before, a server page cap below `page_size` (the example shows `perPage: 30`, the app asks for 100) would have ended collection after the first page |
| Destination bindings | `parameters[].destinationId` of type `DESTINATION` fills `destination_ids`, so the "used by" view on the Destinations dashboard works with the documented shape |
| Change detection | `publishedAt` is left out of the hash: applying a pipeline is not a definition change |

### v0.11.2: the *List destinations* API reference

**Confirmed.** `GET .../v1/data/destinations` with `count`, `offset` and
`runtime` (`EDGE` or `INGEST`), so the default `destinations_query =
runtime=INGEST` is right. Same `items` / `pagination` envelope. Items have
`id`, `name`, `resourceName`, `namespace`, `kind` (`AWSS3`, `AWS_S3`,
`AZURE_ABS`, `GEFYRA`, `HECEXPORTER`, `INDEXER`, `MDL_RAW`, `O11YCONTEXT`),
`description` and the created/updated fields. No runtime or status field,
and no connection settings, so there are no secrets in the list. The token
may be a splunkd token or a session key (the app exchanges it itself),
which supports the "my user" mode.

| Change | Detail |
|---|---|
| `resource_name` | `resourceName` is stored on destinations and in the lookup. The "used by" join matches a pipeline's reference against id, name or resource name |

`kind` already mapped to `destination_type`.

### v0.11.3: the *Get the DMS public OpenAPI document* reference

**What the page shows.** `GET .../dmx/openapi/v1` returns the DMS-generated
specification verbatim as a string, requested with `Accept:
application/yaml`, cached in the app for one hour. Its paths are
DMS-relative (matches the prefix handling added in v0.11.0). Responses:
200, 401, 403, 500, 502, 503.

| Change | Detail |
|---|---|
| YAML contract | The connection test, the download endpoint and the PowerShell probe required JSON and would have failed the `openapi` check or refused the download. They now accept YAML. Splunk's Python and PowerShell have no YAML parser, so a line scan extracts the version, title and each path's operations; the document itself is passed on unchanged |
| Download | The file is named `.yaml` or `.json` and served with the matching content type |
| Probes | `phase0_probe.ps1` saves `openapi.yaml` or `openapi.json`; `phase0_probe.sh` lists the paths of a YAML document |

The app doesn't send `Accept: application/yaml` itself. If the stack
refuses the request without it (HTTP 406), that needs a follow-up.

### v0.11.4: the *Get pipeline* reference

**What the page shows.** `GET .../v1/data/pipelines/{id}` returns the same
object as a list item, with one difference: `parameters[].destinationId`
is "returned when retrieving a single pipeline; omitted from the list
response". `destinationId` is the destination's `id` from the
Destinations API. `publishedAt` is a storage timestamp, not a deployment
status. `sourceFilters[].operator` is one of `EQUAL`, `IN`, `LIKE`,
`MATCH`, `GREATER`, `LESS` (and `_EQUAL` forms), each with a `NOT_` form,
plus `IS_NULL` / `IS_NOT_NULL`.

| Change | Detail |
|---|---|
| Destination bindings | `fetch_detail = auto` now also reads the single pipeline when a list entry has a `DESTINATION` binding without `destinationId`. Without this, `destination_ids` held the destination's name instead of its id. Pipelines with no bindings (the article says INGEST pipelines have none) cost no extra request |

**Still open.** Nothing from the reference pages. `createdBy`, `createdAt` and `publishedAt` are kept in the raw
event but have no lookup column.

### v0.12.0: generated token (JWT) option

**Request.** An option that generates a JWT and uses it.

**Which JWT.** The API's reference says the caller sends a splunkd
authentication token or session key, and Splunk's `dmx` app exchanges it
for a short-lived Splunk Cloud Services JWT itself; "no SCS token is
supplied by the caller". That JWT can't be generated or supplied from
outside. A Splunk authentication token is itself a JWT and is the
documented credential, so that is what this option generates.

**What it does.** `auth = jwt` (the commands' `auth=jwt`, the endpoint's
`?auth=jwt`, *Run as: Generated token (JWT) for my user* on the Connection
test page):

1. `POST /services/authorization/tokens` with the caller's session, for the
   caller's own username, audience `dmx_inventory`, expiry
   `+<jwt_ttl_minutes>m` (default 15).
2. Calls the API on loopback with `Authorization: Bearer <that token>`.
3. `DELETE /services/authorization/tokens/<user>?id=<id>` when the run
   ends, whether it succeeded or not. If the delete fails the token expires
   on its own.

The token is held in memory only: never logged, stored, or returned.
`auth_mode` in `dmx:collector` is `generated_jwt`. It isn't part of the
automatic method selection, because creating a token is a write to splunkd
that should only happen when asked for.

**Requirements.** Token authentication enabled on the stack, and
`edit_tokens_own` for the user (a scheduled search runs as its owner).

**Not verified on a stack.** The request parameters follow Splunk's
*Create authentication tokens* documentation; the fake splunkd in the tests
only mirrors them.

### v0.12.1: direct console link

The Connection test page has a new panel, *Alternate path: direct console*.
Enter the tenant name and it shows a button to
`https://px.scs.splunk.com/<tenant>`, the Data Management console.

This is a browser link, not a collection method. The console is a web
application signed in through single sign-on; its API takes a Splunk Cloud
Services token, which the API reference says the `dmx` app obtains itself
("no SCS token is supplied by the caller"). No documented way exists for
this app to call it, so collection stays on `servicesNS/<user>/dmx`.

