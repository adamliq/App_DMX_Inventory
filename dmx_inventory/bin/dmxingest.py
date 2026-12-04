#!/usr/bin/env python
"""| dmxingest: collect from the results of any search.

Use it when the objects are fetched by something other than | dmxcollect:
the | rest command, a lookup you uploaded, or JSON pasted into makeresults.
The rows go through the same pipeline as | dmxcollect: secret scrubbing,
normalizing, snapshot and change events, KV store update.

The search must return the COMPLETE set of objects of that type: anything
missing is reported as removed. With no input rows nothing is written unless
allow_empty=t.

Usage:
    | rest splunk_server=local /servicesNS/nobody/dmx/v1/data/pipelines count=0
    | dmxingest object_type=pipelines

    | inputlookup my_exported_pipelines.csv | dmxingest object_type=pipelines dry_run=t

A row whose _raw is a JSON object is taken as that object; otherwise the
row's fields are the object.
"""

import json
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)

from splunklib.searchcommands import (  # noqa: E402
    Configuration, EventingCommand, Option, dispatch, validators)

from dmx_inventory_lib import collector  # noqa: E402
from dmx_inventory_lib.client import StaticClient  # noqa: E402
from dmx_inventory_lib.config import OBJECT_TYPES, SINGULAR, load_config  # noqa: E402
from dmx_inventory_lib.ingest import rows_to_objects  # noqa: E402
from dmx_inventory_lib.writer import EventWriter  # noqa: E402
from dmx_inventory_lib import splunk_adapters as sa  # noqa: E402

AUTH_MODE = "search_results"
METHOD = "spl search results"


def _row(record):
    return {k: json.dumps(v, sort_keys=True, default=str) if isinstance(v, (dict, list)) else v
            for k, v in record.items()}


@Configuration()
class DmxIngestCommand(EventingCommand):
    object_type = Option(require=True, validate=validators.Set(*OBJECT_TYPES),
                         doc="What the rows are: pipelines, destinations or datasets.")
    dry_run = Option(require=False, default=False, validate=validators.Boolean(),
                     doc="Show the normalized objects only; write nothing.")
    allow_empty = Option(require=False, default=False, validate=validators.Boolean(),
                         doc="Accept zero input rows as 'everything was removed'.")

    def transform(self, records):
        buffered = getattr(self, "_buffered", None)
        if buffered is None:
            buffered = self._buffered = []
        buffered.extend(dict(r) for r in records)
        if not self._finished:
            return
        for row in self._ingest(buffered):
            yield row

    def _ingest(self, rows):
        info = self.metadata.searchinfo
        singular = SINGULAR[self.object_type]
        try:
            objects = rows_to_objects(rows)
            if not objects and not self.allow_empty:
                yield {"object_type": singular, "status": "error",
                       "error": "no input rows: nothing written. The search before | dmxingest must return "
                                "every object; if there really are none, add allow_empty=t"}
                return
            local = sa.connect(info.splunkd_uri, session_key=info.session_key)
            config = load_config(local)
            client = StaticClient({self.object_type: objects})
            if self.dry_run:
                for record in collector.preview(client, [self.object_type], config):
                    record.update(auth_mode=AUTH_MODE, method=METHOD)
                    yield _row(record)
                return
            writer = EventWriter(sa.make_submit(local, config.get("collector", "index")),
                                 config.get_int("collector", "max_batch_bytes"))
            stores = collector.Stores(
                {self.object_type: sa.KvCollection(local, "dmx_%s_current" % self.object_type)},
                sa.KvCollection(local, "dmx_collector_state"))
            owner = "%s:%s" % (info.server_name or "unknown", info.sid)
            event, summary = collector.run(client, stores, writer, config, [self.object_type], owner,
                                           AUTH_MODE, method=METHOD)
            for row in summary:
                row.update(collection_id=event["collection_id"], auth_mode=AUTH_MODE, method=METHOD)
                yield _row(row)
        except Exception as exc:  # report, don't hide
            self.logger.error("dmxingest failed: %s", traceback.format_exc())
            yield {"object_type": singular, "status": "error", "error": "%s: %s" % (type(exc).__name__, exc)}


dispatch(DmxIngestCommand, sys.argv, sys.stdin, sys.stdout, __name__)
