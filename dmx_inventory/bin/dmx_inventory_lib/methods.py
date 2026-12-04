"""Choose a working method for a collection run.

A method is a credential (stored token or the caller's session) plus the
user context in the URL (the caller's username, ``nobody`` or ``-``). Only a
token with the caller's username is documented; the others are fallbacks.
"""

from .connection_check import AUTH_LABELS, CONTEXTS, PASS, Checker, check_resource


class Method:
    def __init__(self, auth_mode, context, user_value, http_get):
        self.auth_mode = auth_mode
        self.context = context
        self.user_value = user_value
        self.http_get = http_get

    @property
    def name(self):
        return "%s + %s" % (AUTH_LABELS.get(self.auth_mode, self.auth_mode), self.context)


def candidates(config, clients):
    """Yield methods in preference order.

    ``clients`` is [(auth_mode, http_get, username)], where username is a
    string, None, or a function returning one. A function is only called when
    that candidate is reached, so a fallback credential makes no request
    unless the ones before it failed.
    """
    if not config.needs_user():
        for auth, get, _ in clients:
            yield Method(auth, "configured", None, get)
        return
    for context, value in CONTEXTS:
        for auth, get, user in clients:
            if context == "user":
                if callable(user):
                    user = user()
                if user:
                    yield Method(auth, "user", user, get)
            else:
                yield Method(auth, context, value, get)


def select(config, clients, probe_type):
    """Return (method_or_None, tried). Each candidate costs one GET of one object."""
    tried = []
    for method in candidates(config, clients):
        try:
            path = config.endpoint_path(probe_type, method.user_value)
        except ValueError as exc:
            tried.append({"method": method.name, "ok": False, "error": str(exc)})
            continue
        row = check_resource(Checker(method.http_get), config, probe_type, path)
        ok = row["result"] == PASS
        entry = {"method": method.name, "ok": ok, "http_status": row["http_status"]}
        if not ok:
            entry["error"] = row["detail"]
        tried.append(entry)
        if ok:
            return method, tried
    return None, tried
