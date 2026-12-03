"""Run long enough to exercise scale-down while the worker holds the lease."""

import json
import os
import time
from pathlib import Path

time.sleep(40)
Path(os.environ["IKI_OUTPUT"]).write_text(
    json.dumps(
        {
            "apiVersion": "iki/v1",
            "kind": "RunOutput",
            "creates": [
                {
                    "type": "fixtures/worker_execution.ExecutionSample",
                    "values": {"storage": "Created by the idle worker"},
                }
            ],
        }
    ),
    encoding="utf-8",
)
