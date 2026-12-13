"""auth=jwt: create a short-lived Splunk authentication token, use it as the bearer, delete it."""

import pytest

from conftest import load_fixture
from test_splunk_adapters import sa, splunkd  # noqa: F401  (puts the bundled SDK on the path)

from dmx_inventory_lib import auth  # noqa: E402
from dmx_inventory_lib.config import Config  # noqa: E402


def test_jwt_mode_creates_uses_and_deletes_a_token(splunkd):  # noqa: F811
    import dmx_openapi_handler as h
    splunkd["openapi"] = load_fixture("openapi.json")
    splunkd["passwords"] = []  # nothing stored: the generated token is the only bearer
    request = {"method": "GET", "session": {"authtoken": "SK"}, "query": [["auth", "jwt"]],
               "server": {"rest_uri": splunkd["uri"], "hostname": "sh1"}}
    response = h.handle(request)
    assert response["status"] == 200, response["payload"]
    assert response["headers"]["X-DMX-Auth-Mode"] == "generated_jwt"
    created = splunkd["jwt_created"]
    assert len(created) == 1 and created[0]["name"] == ["svc_dmx"]
    assert created[0]["expires_on"] == ["+15m"] and created[0]["audience"] == ["dmx_inventory"]
    assert splunkd["jwt_revoked"] == [["tok-1"]]
    # The API was called with the generated token, not the session key.
    assert [a for _, p, a in splunkd["requests"] if p.endswith("/openapi/v1")] == ["Bearer DMXTOKEN"]
    # The token itself is never in the response.
    assert "DMXTOKEN" not in str(response["headers"])


def test_jwt_mode_reports_why_it_cannot_create_a_token(splunkd):  # noqa: F811
    splunkd["jwt_disabled"] = True
    local = sa.connect(splunkd["uri"], session_key="SK")
    with pytest.raises(auth.AuthError) as err:
        auth.dmx_connection(sa, local, Config(), splunkd["uri"], "jwt")
    assert "edit_tokens_own" in str(err.value) and "auth=current_user" in str(err.value)


def test_ttl_setting_and_release_is_idempotent(splunkd):  # noqa: F811
    local = sa.connect(splunkd["uri"], session_key="SK")
    service, mode = auth.dmx_connection(sa, local, Config({"collector": {"jwt_ttl_minutes": "5"}}),
                                        splunkd["uri"], "jwt")
    assert mode == "generated_jwt" and splunkd["jwt_created"][0]["expires_on"] == ["+5m"]
    auth.release(service)
    auth.release(service)
    auth.release(None)
    auth.release(local)
    assert splunkd["jwt_revoked"] == [["tok-1"]]
    assert auth.parse_mode("JWT") == "jwt"
