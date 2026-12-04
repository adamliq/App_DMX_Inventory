"""Choose the credentials used for DMX calls (shared by commands and REST handler)."""

SERVICE_ACCOUNT = "service_account_token"


def dmx_connection(sa, local, config, splunkd_uri, fallback_mode):
    """Return (service, auth_mode) for DMX calls, or (None, None) if none is allowed.

    ``sa`` is the splunk_adapters module (injected so tests can replace it).
    The stored service-account token wins; otherwise, if allowed, the caller's
    own session (``local``) is used and reported as ``fallback_mode``.
    """
    token = sa.read_token(local, config.get("collector", "credential_realm"),
                          config.get("collector", "credential_name"))
    if token:
        return (sa.connect(splunkd_uri, bearer_token=token,
                           timeout=config.get_int("api", "timeout_seconds")), SERVICE_ACCOUNT)
    if config.get_bool("collector", "allow_session_key_fallback"):
        return local, fallback_mode
    return None, None
