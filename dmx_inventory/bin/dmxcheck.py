#!/usr/bin/env python
"""| dmxcheck: test the connection to the Data Management Service API.

Read-only. Makes one GET per check and writes nothing.

Usage:
    | dmxcheck                          version, identity, app, OpenAPI, list endpoints
    | dmxcheck types="pipelines"        limit the list endpoints checked
    | dmxcheck openapi=f                skip the OpenAPI document
    | dmxcheck auth=current_user        test as yourself, not the stored token
    | dmxcheck auth=jwt                 test with a short-lived token created for yourself
    | dmxcheck methods=t                also try every method (token and session,
                                        each user context) and recommend one
"""

import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)

from splunklib.searchcommands import (  # noqa: E402
    Configuration, GeneratingCommand, Option, dispatch, validators)

from dmx_inventory_lib import collector  # noqa: E402
from dmx_inventory_lib import connection_check  # noqa: E402
from dmx_inventory_lib.auth import release as release_auth  # noqa: E402
from dmx_inventory_lib.auth import MODES, AuthError, dmx_connection  # noqa: E402
from dmx_inventory_lib.config import load_config  # noqa: E402
from dmx_inventory_lib import splunk_adapters as sa  # noqa: E402

FIELDS = ("step", "check", "result", "target", "http_status", "duration_ms", "detail", "auth_mode")


@Configuration(distributed=False)
class DmxCheckCommand(GeneratingCommand):
    types = Option(require=False, default=None,
                   doc="Comma-separated list endpoints to check (default: [collector] types).")
    openapi = Option(require=False, default=True, validate=validators.Boolean(),
                     doc="Also fetch and summarise the OpenAPI document.")
    auth = Option(require=False, default=None, validate=validators.Set(*MODES),
                  doc="auto, token, current_user or jwt (default: [collector] auth).")
    methods = Option(require=False, default=False, validate=validators.Boolean(),
                     doc="Also try every method: stored token and your session, each user context.")

    def generate(self):
        info = self.metadata.searchinfo
        dmx = None
        try:
            local = sa.connect(info.splunkd_uri, session_key=info.session_key)
            config = load_config(local)
            types = collector.parse_types(self.types, config.get("collector", "types"))
            try:
                dmx, auth_mode = dmx_connection(sa, local, config, info.splunkd_uri, self.auth)
            except AuthError as exc:
                yield self._out({"step": 1, "check": "credentials", "result": "fail",
                                 "target": "storage/passwords", "detail": str(exc)})
                return
            rows = connection_check.run_checks(sa.make_http_get(dmx), config, auth_mode, types,
                                               include_openapi=self.openapi)
            for row in rows:
                row["auth_mode"] = auth_mode
                yield self._out(row)
            if self.methods:
                for row in connection_check.run_method_checks(
                        self._clients(local, config, info.splunkd_uri), config, types):
                    row["step"] = len(rows) + 1
                    rows.append(row)
                    yield self._out(row)
        except Exception as exc:  # report, don't hide
            self.logger.error("dmxcheck failed: %s", traceback.format_exc())
            yield self._out({"step": 0, "check": "dmxcheck", "result": "fail",
                             "detail": "%s: %s" % (type(exc).__name__, exc)})
        finally:
            release_auth(dmx)  # deletes the token created for auth=jwt

    @staticmethod
    def _clients(local, config, splunkd_uri):
        """Every credential available: the stored token (if any) and the caller's session."""
        clients = []
        try:
            token = sa.read_token(local, config.get("collector", "credential_realm"),
                                  config.get("collector", "credential_name"))
        except Exception:  # not allowed to read stored passwords: session only
            token = None
        if token:
            service = sa.connect(splunkd_uri, bearer_token=token,
                                 timeout=config.get_int("api", "timeout_seconds"))
            clients.append(("service_account_token", sa.make_http_get(service)))
        clients.append(("current_user", sa.make_http_get(local)))
        return clients

    @staticmethod
    def _out(row):
        return {key: row.get(key) for key in FIELDS}


dispatch(DmxCheckCommand, sys.argv, sys.stdin, sys.stdout, __name__)
