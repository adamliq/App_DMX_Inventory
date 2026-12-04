"""Turn search result rows into raw DMX objects (| dmxingest)."""

import json

DROP_FIELDS = ("splunk_server",)
DROP_PREFIXES = ("_", "eai:")


def _parse(value):
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("{", "[") and text[-1:] in ("}", "]"):
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def row_to_object(row):
    """One search result row -> one raw object, or None if the row is empty.

    A row whose _raw is a JSON object is taken as that object. Otherwise the
    row's fields are the object: internal fields are dropped, empty values are
    treated as absent, and values that are JSON text are decoded.
    """
    raw = _parse(row.get("_raw"))
    if isinstance(raw, dict):
        return raw
    obj = {}
    for key, value in row.items():
        if key in DROP_FIELDS or key.startswith(DROP_PREFIXES):
            continue
        if value is None or value == "" or value == []:
            continue
        obj[key] = [_parse(v) for v in value] if isinstance(value, list) else _parse(value)
    return obj or None


def rows_to_objects(rows):
    return [obj for obj in (row_to_object(row) for row in rows) if obj is not None]
