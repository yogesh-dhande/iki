"""Creates a plasmid for each record of the GenBank file in the `file` param: its LOCUS
name, its definition, its topology and its bases, saying which record of which file it
came from."""

import hashlib
import json
import os
import re
from pathlib import Path

run = json.loads(Path(os.environ["IKI_INPUT"]).read_text(encoding="utf-8"))
file_id = run["params"]["file"]
text = Path(run["files"][file_id]["path"]).read_text(encoding="utf-8")
creates = []
for record in re.split(r"^//[ \t]*\r?\n?", text, flags=re.MULTILINE):
    locus = re.match(r"\s*LOCUS +(\S+)(.*)", record)
    if not locus:
        continue
    definition = re.search(r"^DEFINITION +(.*(?:\n {12}.*)*)", record, re.MULTILINE)
    version = re.search(r"^VERSION +(\S+)", record, re.MULTILINE)
    origin = record.partition("\nORIGIN")[2]
    creates.append(
        {
            "type": "acme/dna.Plasmid",
            "values": {
                "name": locus[1],
                "description": " ".join(definition[1].split()).removesuffix(".")
                if definition
                else "",
                "bases": re.sub(r"[^A-Za-z]", "", origin).upper(),
                "topology": "circular" if "circular" in locus[2].split() else "linear",
            },
            "origin": {
                "source": "GenBank file",
                "id": version[1] if version else locus[1],
                "file": file_id,
                "sha256": hashlib.sha256(record.encode()).hexdigest(),
            },
        }
    )
print(f"Read {len(creates)} records.")
output = {"apiVersion": "iki/v1", "kind": "RunOutput", "creates": creates}
Path(os.environ["IKI_OUTPUT"]).write_text(json.dumps(output), encoding="utf-8")
