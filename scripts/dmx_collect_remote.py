#!/usr/bin/env python3
"""Collect DMX inventory from outside Splunk (workstation, jump host, CI job).

Runs the same collector as the app's | dmxcollect, but from any machine with
Python 3.8+. No packages to install. Use it when the app's own collection
can't run on the search head, or to load objects you exported another way.

Where the objects come from (pick one):
  default            the Data Management Service API on port 8089, with a token
  --from-dir DIR     <type>.json files: saved from the Connection test page's
                     browser links, or written by the Phase 0 probe

Where the events go (pick one):
  --output splunk    POST to receivers/simple on port 8089 (default)
  --output hec       POST to an HTTP Event Collector (--hec-url, DMX_HEC_TOKEN)
  --output files     write <sourcetype>.ndjson to --out-dir, to upload yourself
                     (Settings > Add Data > Upload, with that sourcetype)

Where the baseline for change detection lives (pick one):
  --state kv         the app's KV store on port 8089 (default; dashboards that
                     read the current-state lookups stay up to date)
  --state file       a local JSON file (--state-file); nothing but the events
                     reaches Splunk

Tokens are read from the environment or a hidden prompt, never from the
command line: SPLUNK_TOKEN (port 8089) and DMX_HEC_TOKEN (HEC).

Examples:
  SPLUNK_TOKEN=... scripts/dmx_collect_remote.py --stack mystack --dry-run
  scripts/dmx_collect_remote.py --stack mystack
  scripts/dmx_collect_remote.py --from-dir exports --output files --out-dir out \\
      --state file --state-file dmx_state.json

Exit code: 0 if the run succeeded, 1 otherwise. TLS certificates are always
verified (--ca-file for a private CA).
"""

import argparse
import getpass
import ipaddress
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "dmx_inventory", "bin"))

from dmx_inventory_lib import collector, methods  # noqa: E402
from dmx_inventory_lib.client import DmxClient, StaticClient, extract_items  # noqa: E402
from dmx_inventory_lib.config import APP_NAME, Config  # noqa: E402
from dmx_inventory_lib.state import KeyExists  # noqa: E402
from dmx_inventory_lib.writer import EventWriter  # noqa: E402

KV_BATCH, KV_PAGE = 500, 1000
SOURCE = "dmx_collect_remote"


def _is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


class Http:
    """Minimal HTTPS client with one fixed Authorization header."""

    def __init__(self, base_url, authorization, timeout=60, ca_file=None):
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and _is_loopback(parts.hostname)):
            raise ValueError("%s: only https is allowed (http only for localhost)" % base_url)
        self.base = base_url.rstrip("/")
        self._auth = authorization
        self._timeout = timeout
        self._context = ssl.create_default_context(cafile=ca_file) if parts.scheme == "https" else None

    def request(self, method, path, params=None, body=None, content_type=None, extra_headers=None):
        """Return (status, body_bytes). HTTP errors are returned, not raised."""
        url = self.base + urllib.parse.quote(path, safe="/:%")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        headers.update(extra_headers or {})
        data = body.encode("utf-8") if isinstance(body, str) else body
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout, context=self._context) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def get(self, path, params):
        return self.request("GET", path, params)


def _check(status, body, what):
    if status >= 300:
        raise RuntimeError("%s failed: HTTP %s %s" % (what, status, body[:300].decode("utf-8", "replace")))


class RemoteKv:
    """The app's KV store collection over the management port."""

    def __init__(self, http, name):
        self._http = http
        self._path = "/servicesNS/nobody/%s/storage/collections/data/%s" % (APP_NAME, name)

    def query_all(self):
        docs, skip = [], 0
        while True:
            status, body = self._http.get(self._path, {"skip": skip, "limit": KV_PAGE})
            _check(status, body, "KV store read")
            page = json.loads(body)
            docs.extend(page)
            if len(page) < KV_PAGE:
                return docs
            skip += KV_PAGE

    def get(self, key):
        status, body = self._http.get(self._path, {"query": json.dumps({"_key": key}), "limit": 1})
        _check(status, body, "KV store read")
        found = json.loads(body)
        return found[0] if found else None

    def insert(self, doc):
        status, body = self._http.request("POST", self._path, body=json.dumps(doc),
                                          content_type="application/json")
        if status == 409:
            raise KeyExists(doc.get("_key"))
        _check(status, body, "KV store insert")

    def batch_save(self, docs):
        for i in range(0, len(docs), KV_BATCH):
            chunk = docs[i:i + KV_BATCH]
            if chunk:
                status, body = self._http.request("POST", self._path + "/batch_save", body=json.dumps(chunk),
                                                  content_type="application/json")
                _check(status, body, "KV store save")

    def delete_keys(self, keys):
        keys = list(keys)
        for i in range(0, len(keys), 100):
            query = json.dumps({"$or": [{"_key": k} for k in keys[i:i + 100]]})
            status, body = self._http.request("DELETE", self._path, {"query": query})
            _check(status, body, "KV store delete")


class FileKv:
    """One collection inside a local JSON state file."""

    def __init__(self, path, name):
        self._path, self._name = path, name

    def _load(self):
        if not os.path.exists(self._path):
            return {}
        with open(self._path, encoding="utf-8") as f:
            return json.load(f)

    def _save(self, data):
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, self._path)

    def _docs(self, data):
        return data.setdefault(self._name, {})

    def query_all(self):
        return list(self._docs(self._load()).values())

    def get(self, key):
        return self._docs(self._load()).get(key)

    def insert(self, doc):
        data = self._load()
        if doc["_key"] in self._docs(data):
            raise KeyExists(doc["_key"])
        self._docs(data)[doc["_key"]] = doc
        self._save(data)

    def batch_save(self, docs):
        data = self._load()
        for doc in docs:
            self._docs(data)[doc["_key"]] = doc
        self._save(data)

    def delete_keys(self, keys):
        data = self._load()
        for key in keys:
            self._docs(data).pop(key, None)
        self._save(data)


def submit_splunk(http, index):
    def submit(body, sourcetype):
        status, resp = http.request("POST", "/services/receivers/simple",
                                    {"index": index, "sourcetype": sourcetype, "source": SOURCE},
                                    body=body, content_type="text/plain; charset=utf-8")
        _check(status, resp, "event submit")
    return submit


def submit_hec(http, index):
    # A HEC token with indexer acknowledgment on rejects requests without a channel
    # (HTTP 400 "Data channel is missing"). The header is harmless when acknowledgment is off.
    channel = {"X-Splunk-Request-Channel": str(uuid.uuid4())}

    def submit(body, sourcetype):
        status, resp = http.request("POST", "/services/collector/raw",
                                    {"index": index, "sourcetype": sourcetype, "source": SOURCE},
                                    body=body, content_type="text/plain; charset=utf-8",
                                    extra_headers=channel)
        _check(status, resp, "HEC submit")
    return submit


def submit_files(out_dir):
    os.makedirs(out_dir, exist_ok=True)

    def submit(body, sourcetype):
        name = sourcetype.replace(":", "_") + ".ndjson"
        with open(os.path.join(out_dir, name), "a", encoding="utf-8") as f:
            f.write(body)
    return submit


def load_dir(directory, types):
    """Read <type>.json for each type; raw API responses or plain lists both work."""
    items = {}
    for object_type in types:
        path = os.path.join(directory, object_type + ".json")
        if not os.path.exists(path):
            continue  # reported by the collector as a failed fetch for that type
        with open(path, encoding="utf-8-sig") as f:
            items[object_type], _ = extract_items(json.load(f), object_type)
    return items


def secret(env_name, prompt, interactive=True):
    value = os.environ.get(env_name)
    if not value and interactive and sys.stdin.isatty():
        value = getpass.getpass(prompt + ": ")
    if not value:
        raise SystemExit("%s is not set" % env_name)
    return value.strip()


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                epilog="See the top of this file for details.")
    p.add_argument("--stack", default=os.environ.get("SPLUNK_STACK"),
                   help="stack name (mystack -> mystack.splunkcloud.com) or host; default $SPLUNK_STACK")
    p.add_argument("--base-url", help="management URL, e.g. https://mystack.splunkcloud.com:8089")
    p.add_argument("--user", help="user context for servicesNS/<user>/dmx (default: the token's user)")
    p.add_argument("--types", default=None, help="comma-separated: pipelines,destinations,datasets")
    p.add_argument("--base-path", help="override [api] base_path")
    p.add_argument("--from-dir", help="read <type>.json files instead of calling the API")
    p.add_argument("--output", choices=("splunk", "hec", "files"), default="splunk")
    p.add_argument("--hec-url", help="HEC base URL, e.g. https://http-inputs-mystack.splunkcloud.com")
    p.add_argument("--out-dir", default="dmx_events", help="directory for --output files")
    p.add_argument("--state", choices=("kv", "file"), default="kv")
    p.add_argument("--state-file", default="dmx_state.json")
    p.add_argument("--index", default=None, help="override [collector] index")
    p.add_argument("--dry-run", action="store_true", help="print normalized objects; write nothing")
    p.add_argument("--timeout", type=int, default=60)
    p.add_argument("--ca-file", help="CA bundle for a private certificate authority")
    return p.parse_args(argv)


def management_url(args):
    if args.base_url:
        return args.base_url
    if not args.stack:
        raise SystemExit("give --stack or --base-url (or set SPLUNK_STACK)")
    host = args.stack if "." in args.stack else args.stack + ".splunkcloud.com"
    return "https://%s:8089" % host


def main(argv=None, out=sys.stdout):
    args = parse_args(argv)
    overrides = {"api": {}, "collector": {}}
    if args.base_path:
        overrides["api"]["base_path"] = args.base_path
    if args.index:
        overrides["collector"]["index"] = args.index
    config = Config(overrides)
    types = collector.parse_types(args.types, config.get("collector", "types"))

    needs_mgmt = not args.from_dir or args.state == "kv" or (args.output == "splunk" and not args.dry_run)
    mgmt = None
    if needs_mgmt:
        mgmt = Http(management_url(args), "Bearer " + secret("SPLUNK_TOKEN", "Splunk token"),
                    args.timeout, args.ca_file)

    tried = None
    if args.from_dir:
        client, auth_mode, method = StaticClient(load_dir(args.from_dir, types)), "files", "remote: files"
    else:
        user = args.user
        if not user and config.needs_user():
            status, body = mgmt.get("/services/authentication/current-context", {"output_mode": "json"})
            _check(status, body, "current-context")
            user = json.loads(body)["entry"][0]["content"]["username"]
        found, tried = methods.select(config, [("service_account_token", mgmt.get, user)], types[0])
        value = found.user_value if found else user
        client = DmxClient(mgmt.get, config, value)
        auth_mode = "remote_token"
        method = "remote: " + (found.name if found else "token + user")

    if args.dry_run:
        ok = True
        for record in collector.preview(client, types, config):
            ok = ok and not (record.get("error") and record.get("status") != "info")
            out.write(json.dumps(record, sort_keys=True, default=str) + "\n")
        return 0 if ok else 1

    index = config.get("collector", "index")
    if args.output == "splunk":
        submit = submit_splunk(mgmt, index)
    elif args.output == "hec":
        if not args.hec_url:
            raise SystemExit("--output hec needs --hec-url")
        submit = submit_hec(Http(args.hec_url, "Splunk " + secret("DMX_HEC_TOKEN", "HEC token"),
                                 args.timeout, args.ca_file), index)
    else:
        submit = submit_files(args.out_dir)

    def store(name):
        return RemoteKv(mgmt, name) if args.state == "kv" else FileKv(args.state_file, name)

    stores = collector.Stores({t: store("dmx_%s_current" % t) for t in types}, store("dmx_collector_state"))
    writer = EventWriter(submit, config.get_int("collector", "max_batch_bytes"))
    owner = "remote:%s:%d" % (os.environ.get("HOSTNAME") or os.environ.get("COMPUTERNAME") or "host", os.getpid())
    event, rows = collector.run(client, stores, writer, config, types, owner, auth_mode,
                                method=method, methods_tried=tried)
    for row in rows:
        out.write(json.dumps(dict(row, collection_id=event["collection_id"], method=method),
                             sort_keys=True, default=str) + "\n")
    out.write("status: %s\n" % event["status"])
    return 0 if event["status"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
