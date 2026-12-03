"""A fixture action that reads the bytes of the CSV the file trigger passed."""

import json
import os
from pathlib import Path

run = json.loads(Path(os.environ["IKI_INPUT"]).read_text(encoding="utf-8"))
source = Path(run["files"][run["params"]["file"]]["path"])
size = len(source.read_bytes())
receipt = Path(os.environ["IKI_OUT_DIR"]) / "read-receipt.txt"
receipt.write_text(f"{size} bytes\n", encoding="utf-8")
output = {"apiVersion": "iki/v1", "kind": "RunOutput", "metrics": {"bytes_read": size}}
Path(os.environ["IKI_OUTPUT"]).write_text(json.dumps(output), encoding="utf-8")
