"""Read an OpenAPI document that may be JSON or YAML.

Splunk documents GET .../dmx/openapi/v1 as returning the specification
verbatim with ``Accept: application/yaml``. Splunk's Python has no YAML
parser, so the YAML case is read with a line scan that only extracts what
the app reports on: the version, the title, and each path's operations with
their operationId and summary. The document itself is always passed on
unchanged.
"""

import json
import re

METHODS = ("get", "put", "post", "delete", "patch", "head", "options", "trace")
_KEY = re.compile(r"^( *)(?:\"([^\"]+)\"|'([^']+)'|([^\s:#][^:]*?)) *:(?: +(.*))?$")


def _scalar(text):
    text = (text or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return re.sub(r"\s+#.*$", "", text)


def _scan_yaml(text):
    spec = {"paths": {}, "info": {}}
    section = path = method = None
    path_indent = method_indent = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KEY.match(line)
        if not m:
            continue
        indent = len(m.group(1))
        key = m.group(2) or m.group(3) or m.group(4)
        value = m.group(5)
        if indent == 0:
            section, path, method, path_indent, method_indent = key, None, None, None, None
            if key in ("openapi", "swagger"):
                spec[key] = _scalar(value)
            continue
        if section == "info" and key in ("title", "version") and key not in spec["info"]:
            spec["info"][key] = _scalar(value)
        if section != "paths":
            continue
        if path_indent is None:
            path_indent = indent
        if indent == path_indent:
            path, method, method_indent = key, None, None
            spec["paths"][path] = {}
        elif path is not None and (method_indent is None or indent == method_indent):
            method_indent = indent
            method = key.lower() if key.lower() in METHODS else None
            if method:
                spec["paths"][path][method] = {}
        elif method and key in ("operationId", "summary") and key not in spec["paths"][path][method]:
            spec["paths"][path][method][key] = _scalar(value)
    return spec


def parse(text):
    """Return (spec, fmt): fmt is 'json' or 'yaml'; spec is None if the text has no OpenAPI paths."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    try:
        spec = json.loads(text)
        fmt = "json"
    except ValueError:
        spec = _scan_yaml(text)
        fmt = "yaml"
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict) or not spec["paths"]:
        return None, fmt
    return spec, fmt
