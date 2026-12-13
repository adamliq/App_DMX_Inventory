#!/usr/bin/env bash
# Phase 0 (short version) for Linux/macOS: resolve the token user, download the
# Data Management Service OpenAPI document and call the pipeline and
# destination list operations. GET requests only.
#
#   export SPLUNK_STACK=mystack            # <stack>.splunkcloud.com, or a full host name
#   export SPLUNK_TOKEN=$(cat token.txt)
#   scripts/phase0_probe.sh
#
# Needs curl and python3. Your IP must be on the stack's ACS allow list for
# search-api (port 8089). Output goes to tests/fixtures/live/ (git-ignored);
# raw responses may contain secrets. The PowerShell probe does more checks.
set -euo pipefail
: "${SPLUNK_STACK:?set SPLUNK_STACK}" "${SPLUNK_TOKEN:?set SPLUNK_TOKEN}"
case "$SPLUNK_STACK" in *.*) host="$SPLUNK_STACK" ;; *) host="${SPLUNK_STACK}.splunkcloud.com" ;; esac
root="https://${host}:8089"
app="${DMX_APP:-dmx}"
out="$(dirname "$0")/../tests/fixtures/live"
mkdir -p "$out"
auth=(-H "Authorization: Bearer ${SPLUNK_TOKEN}")

get() {  # get <path> <outfile>  -> prints HTTP code
  curl -sS -o "$2" -w '%{http_code}' "${auth[@]}" "${root}$1" || echo "curl-failed"
}

code=$(get "/services/authentication/current-context?output_mode=json" "$out/current-context.json")
[ "$code" = 200 ] || { echo "current-context: HTTP $code (check host, network and token)"; exit 1; }
user="${SPLUNK_USER:-$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["entry"][0]["content"]["username"])' "$out/current-context.json")}"
enc_user=$(python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$user")
base="/servicesNS/${enc_user}/${app}"
echo "user: $user   base: $base"

code=$(get "${base}/openapi/v1" "$out/openapi.json")
echo "openapi/v1      HTTP $code -> $out/openapi.json"
if [ "$code" = 200 ]; then
  python3 - "$out/openapi.json" <<'PY'
import json, re, sys
text = open(sys.argv[1], encoding="utf-8").read()
try:
    spec = json.loads(text)
except ValueError:  # the contract is documented as YAML: list its path keys
    print("  (YAML document) paths:")
    for line in text.splitlines():
        m = re.match(r"""^ +["']?(/[^"':]*)["']?:\s*$""", line)
        if m:
            print("  " + m.group(1))
    sys.exit(0)
for path, ops in sorted(spec.get("paths", {}).items()):
    if "get" in ops:
        print("  GET %-50s %s" % (path, ops["get"].get("operationId", "")))
PY
fi

prefix="${DMX_DATA_PREFIX:-/v1/data}"
for res in ${DMX_RESOURCES:-pipelines destinations}; do
  code=$(get "${base}${prefix}/${res}?output_mode=json&offset=0&count=5" "$out/${res}.json")
  printf '%-15s HTTP %s  -> %s\n' "$res" "$code" "$out/${res}.json"
done
