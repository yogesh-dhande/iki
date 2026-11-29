"""Registering primers (ADR 0323), by the action's first argument:

- ``register``: one primer, from its bases or its HELM.
- ``import``: each row of a CSV file of primers: a ``name``, and ``bases`` or ``helm``,
  and if it has them ``direction``, ``description``, ``vendor`` and ``order_number``.

Each is written as its HELM (``strands``), referring to the monomers it's made of by their
identity, the registry's, so the oligo plugin computes its weight, formula and bases, and
the dna plugin's own calculation its melting temperatures and checks. One registered
already, as a primer, is found again; one registered as another kind of oligonucleotide is
refused, naming it, since a molecule is one registry entry.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Mapping
from typing import Any

import iki_action as iki
import strands

PRIMER = "iki/dna.Primer"
#: The most an import registers at once.
MAX_IMPORT = 2_000
#: A row's fields a CSV file may give, besides its bases or HELM.
COLUMNS = ("name", "direction", "description", "vendor", "order_number")
DIRECTIONS = ("forward", "reverse")


def _strand(bases: str, helm: str) -> dict[str, Any]:
    try:
        return strands.primer_values(bases=bases or None, helm=helm or None)
    except strands.StrandError as why:
        raise iki.Refused(str(why)) from None


def register(run: iki.Run) -> iki.Output:
    params = run["params"]
    values: dict[str, Any] = _strand(params.get("bases") or "", params.get("helm") or "")
    for name in ("name", "description", "direction", "purpose"):
        if params.get(name):
            values[name] = params[name]
    (target,) = run["inputs"].get("target") or [None]
    if target is not None:
        values["target"] = iki.ref(target)
    out = run.output()
    out.create(PRIMER, values)
    print(f"{values.get('name') or 'A primer'}: {values['helm']}")
    return out


def _rows(text: str) -> list[tuple[int, dict[str, str], str]]:
    """Each row: its line number, its values by column in lower case, and the row as the
    file wrote it, for its digest."""
    lines = text.splitlines(keepends=True)
    reader = csv.DictReader(io.StringIO(text))
    fields = {(f or "").strip().lower() for f in reader.fieldnames or []}
    if not fields & {"bases", "helm"}:
        raise iki.Refused("Its first line names its columns, and one of them is bases or helm.")
    out = []
    start = reader.line_num
    for row in reader:
        end = reader.line_num
        values = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k}
        out.append((start + 1, values, "".join(lines[start:end])))
        start = end
    return out


def import_file(run: iki.Run) -> iki.Output:
    params = run["params"]
    file_id = params["file"]
    path = run.file(file_id)
    with path.open(encoding="utf-8-sig", newline="") as written:
        text = written.read()
    rows = _rows(text)
    if len(rows) > MAX_IMPORT:
        raise iki.Refused(f"It has {len(rows):,} primers: import up to {MAX_IMPORT:,} at once.")
    out = run.output()
    problems: list[str] = []
    seen: dict[str, int] = {}
    made = 0
    for line, row, raw in rows:
        if not any(row.values()):
            continue
        called = f"Line {line}" + (f" ({row['name']})" if row.get("name") else "")
        try:
            values = strands.primer_values(
                bases=row.get("bases") or None, helm=row.get("helm") or None
            )
        except strands.StrandError as why:
            problems.append(f"{called}: {why}")
            continue
        direction = row.get("direction", "").lower()
        if direction and direction not in DIRECTIONS:
            problems.append(f"{called}: its direction is {direction!r}, not forward or reverse.")
            continue
        if values["helm"] in seen:
            problems.append(f"{called} is line {seen[values['helm']]}'s primer again.")
            continue
        seen[values["helm"]] = line
        values.update(
            {k: row[k] for k in COLUMNS if row.get(k) and k != "direction"},
            **({"direction": direction} if direction else {}),
        )
        out.create(
            PRIMER,
            values,
            origin={
                "source": "CSV file",
                "id": (row.get("name") or f"Line {line}")[:255],
                "file": file_id,
                "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            },
        )
        made += 1
    if problems and params.get("on_error") != "skip":
        more = f" And {len(problems) - 10:,} more." if len(problems) > 10 else ""
        raise iki.Refused(
            f"{len(problems):,} of its primers can't be imported, so none was. "
            + " ".join(problems[:10])
            + more
        )
    if not made:
        raise iki.Refused("None of its rows could be imported. " + " ".join(problems[:10]))
    for problem in problems[:100]:
        out.message(problem, "warning")
    out.metric("primers", made)
    out.metric("skipped", len(problems))
    return out


COMMANDS: Mapping[str, Any] = {"register": register, "import": import_file}


if __name__ == "__main__":
    iki.main(COMMANDS)
