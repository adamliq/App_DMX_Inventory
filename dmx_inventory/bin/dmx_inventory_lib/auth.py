"""Choose the credentials used for DMX calls (shared by commands and REST handler).

Modes ([collector] auth, or auth= on the commands / ?auth= on the endpoint):
  auto          stored service-account token if there is one, otherwise the
                current user's own session (if allow_session_key_fallback)
  token         stored service-account token only
  current_user  the current user's own session; the stored token isn't read
"""

SERVICE_ACCOUNT = "service_account_token"
CURRENT_USER = "current_user"
MODES = ("auto", "token", CURRENT_USER)


class AuthError(Exception):
    pass


def parse_mode(value, default="auto"):
    mode = str(value or default or "auto").strip().lower()
    if mode not in MODES:
        raise AuthError("unknown auth mode %r; use one of %s" % (mode, ", ".join(MODES)))
    return mode


def dmx_connection(sa, local, config, splunkd_uri, requested=None):
    """Return (service, auth_mode) for DMX calls, or raise AuthError.

    ``sa`` is the splunk_adapters module (injected so tests can replace it);
    ``local`` is the caller's own session.
    """
    mode = parse_mode(requested, config.get("collector", "auth"))
    if mode == CURRENT_USER:
        return local, CURRENT_USER
    token = sa.read_token(local, config.get("collector", "credential_realm"),
                          config.get("collector", "credential_name"))
    if token:
        return (sa.connect(splunkd_uri, bearer_token=token,
                           timeout=config.get_int("api", "timeout_seconds")), SERVICE_ACCOUNT)
    if mode == "token":
        raise AuthError("auth=token but no service-account token is stored; store one (see Setup) "
                        "or use auth=current_user")
    if config.get_bool("collector", "allow_session_key_fallback"):
        return local, CURRENT_USER
    raise AuthError("no service-account token stored and allow_session_key_fallback is false; "
                    "store one (see Setup) or use auth=current_user")
