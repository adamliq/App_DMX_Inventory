"""Choose the credentials used for DMX calls (shared by commands and REST handler).

Modes ([collector] auth, or auth= on the commands / ?auth= on the endpoint):
  auto          stored service-account token if there is one, otherwise the
                current user's own session (if allow_session_key_fallback)
  token         stored service-account token only
  current_user  the current user's own session; the stored token isn't read
  jwt           a short-lived Splunk authentication token (a JWT) that the app
                creates for the current user, uses as a bearer token and
                deletes afterwards. This is the documented credential type
                for the API, without storing anything. The Splunk Cloud
                Services JWT that the API uses internally is obtained by
                Splunk's own dmx app and can't be supplied by a caller.
"""

SERVICE_ACCOUNT = "service_account_token"
CURRENT_USER = "current_user"
GENERATED_JWT = "generated_jwt"
JWT = "jwt"
MODES = ("auto", "token", CURRENT_USER, JWT)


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
    if mode == JWT:
        return _generated_jwt(sa, local, config, splunkd_uri), GENERATED_JWT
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


def _generated_jwt(sa, local, config, splunkd_uri):
    ttl = max(1, config.get_int("collector", "jwt_ttl_minutes"))
    try:
        username = sa.current_username(local)
        token, token_id = sa.create_jwt(local, username, ttl)
    except Exception as exc:
        raise AuthError("auth=jwt: couldn't create an authentication token for the current user (%s: %s). "
                        "Token authentication must be enabled (Settings > Tokens) and your role needs "
                        "edit_tokens_own; or use auth=current_user" % (type(exc).__name__, exc))
    service = sa.connect(splunkd_uri, bearer_token=token, timeout=config.get_int("api", "timeout_seconds"))

    def revoke():
        try:
            sa.revoke_jwt(local, username, token_id)
        except Exception:  # it expires on its own after jwt_ttl_minutes
            pass
    service.dmx_release = revoke
    return service


def release(service):
    """Delete a token created for auth=jwt. Safe to call with any service, or None."""
    revoke = getattr(service, "dmx_release", None)
    if revoke:
        service.dmx_release = None
        revoke()
