"""Read the small published examples with python -I -S check.py.

For these fixed examples only. Real recipients need an archive size policy,
their own trust anchors, full RFC 8785 support and a maintained Ed25519 library.
"""

import base64
import hashlib
import json
import tarfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FIRST = HERE / "first"
Point = tuple[int, int]


def check(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(what)


# Public verification only, RFC 8032 sections 5.1.3 and 5.1.7. The Python
# standard library supplies the hashes but has no Ed25519 verifier.
P = 2**255 - 19
D = -121665 * pow(121666, -1, P) % P
ORDER = 2**252 + 27742317777372353535851937790883648493


def point(encoded: bytes) -> Point:
    n = int.from_bytes(encoded, "little")
    y, sign = n % 2**255, n >> 255
    check(len(encoded) == 32 and y < P, "encoded point")
    square = (y * y - 1) * pow(1 + D * y * y, -1, P) % P
    x = pow(square, (P + 3) // 8, P)
    if x * x % P != square:
        x = x * pow(2, (P - 1) // 4, P) % P
    check(x * x % P == square and (x != 0 or sign == 0), "point on curve")
    return (x if x % 2 == sign else P - x), y


def add(a: Point, b: Point) -> Point:
    x, y = a
    u, v = b
    t = D * x * y * u * v % P
    return (x * v + y * u) * pow(1 + t, -1, P) % P, (y * v + x * u) * pow(1 - t, -1, P) % P


def multiply(n: int, a: Point) -> Point:
    result = (0, 1)
    while n:
        if n & 1:
            result = add(result, a)
        a = add(a, a)
        n >>= 1
    return result


def decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def verify(key: str, signature: bytes, message: bytes) -> None:
    public = decode(key.removeprefix("ed25519:"))
    r, s = signature[:32], int.from_bytes(signature[32:], "little")
    check(len(signature) == 64 and s < ORDER, "signature encoding")
    h = hashlib.sha512(r + public + message).digest()
    base = point(bytes.fromhex("58" + "66" * 31))
    right = add(point(r), multiply(int.from_bytes(h, "little") % ORDER, point(public)))
    check(multiply(s, base) == right, "Ed25519 signature")


def signed(item: dict[str, Any], trusted: set[str], tag: str) -> dict[str, Any]:
    message = item["document"].encode()
    doc: dict[str, Any] = json.loads(message)
    check(doc["format"] == tag and doc["key"] == item["key"] in trusted, tag)
    verify(doc["key"], decode(item["signature"]), message)
    return doc


def evidence(item: dict[str, Any], trusted: set[str]) -> dict[str, Any]:
    doc = signed(item, trusted, "iki/signature/v1")
    raw = item["content"].encode()
    check(hashlib.sha256(raw).hexdigest() == doc["record"]["content_sha256"], "signed content")
    content: dict[str, Any] = json.loads(raw)
    check(content["format"] == "iki/signed-content/v3", "content format")
    check(content["record"] == doc["record"]["id"], "signed record")
    check(content["revision"] == doc["record"]["revision"], "signed revision")
    return content


def report(packet: dict[str, Any], trusted: set[str]) -> None:
    check(packet["format"] == "iki/signed-report/v1" and len(packet["signatures"]) == 3, "report")
    for item in packet["signatures"]:
        content = evidence(item, trusted)
        since = signed(item["since"], trusted, "iki/read-through/v1")
        check(since["signature"] == json.loads(item["document"])["id"], "signature ID")
        check(since["record"] == content["record"] == packet["record"]["id"], "report ID")
        check(since["revision"] == content["revision"], "read-through revision")
        values = content["values"]
        for change in since["changes"]:
            check(change["kind"] == "rename", "field rename")
            values[change["to"]] = values.pop(change["from"])
        check(values[packet["report_field"]] == packet["report"], "issued findings")


def lines(data: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in data.splitlines()]


def archive(path: Path, key: str) -> dict[str, bytes]:
    # ADR 0397. Read in place and check both signed lists in archive order.
    with tarfile.open(path, "r:gz") as tar:
        files = {}
        for member in tar:
            stream = tar.extractfile(member)
            if not member.isfile() or member.name in files or stream is None:
                raise ValueError(member.name)
            files[member.name] = stream.read()
    verify(key, files["bundle.json.sig"], files["bundle.json"])
    manifest = json.loads(files["bundle.json"])
    check(manifest["format"] == "bundle/v2" and manifest["source"]["key"] == key, "manifest")
    fixed = manifest["members"]
    check(fixed[-1]["path"] == "contents.ndjson", "last fixed member")
    payloads = lines(files["contents.ndjson"])
    names = [p["path"] for p in payloads]
    check(names == sorted(names), "payload order")
    listed = fixed + payloads
    check(list(files) == ["bundle.json", "bundle.json.sig", *(m["path"] for m in listed)], "order")
    for row in listed:
        data = files[row["path"]]
        check(len(data) == row["size"], "size")
        check(hashlib.sha256(data).hexdigest() == row["sha256"], row["path"])
    return files


def history(files: dict[str, bytes], name: str) -> dict[str, list[dict[str, Any]]]:
    records: dict[str, list[dict[str, Any]]] = {row["id"]: [] for row in lines(files[name])}
    member = "entity-history.ndjson" if name == "entities.ndjson" else "entry-history.ndjson"
    for row in lines(files[member]):
        revisions = records[row["record"]]
        check(row["revision"]["number"] == len(revisions) + 1, member)
        revisions.append(row)
    return records


def read_pack(path: Path, key: str) -> None:
    files = archive(path, key)
    manifest = json.loads(files["bundle.json"])
    trusted = {k["key"] for k in manifest["signing_keys"]}
    records = history(files, "entities.ndjson")
    signatures = lines(files["signatures.ndjson"])
    check(len(signatures) == len(trusted) == 2, "key rotation")
    for item in signatures:
        content = evidence(item, trusted)
        check(item["record"] == content["record"], "record")
        revision = records[item["record"]][item["revision"] - 1]
        check(revision["revision"]["number"] == content["revision"], "revision")
        [table] = revision["tables"]
        for field, value in content["values"].items():
            check(table["values"][field] == value, field)
        for digest in content["files"].values():
            check(hashlib.sha256(files["blobs/sha256/" + digest]).hexdigest() == digest, "file")
    if path.name == "inspection.tar.gz":
        copies = lines(files["inspection.ndjson"])
        check(len(copies) == len(records) == 2, "inspection copies")
        for copy in copies:
            check(copy["record"] in records and files[copy["path"]].startswith(b"%PDF-"), "PDF")
    else:
        entries = history(files, "entries.ndjson")
        check(any(len(r) >= 2 for r in entries.values()), "registry history")
        events = lines(files["audit.ndjson"])
        log = {
            line["audit_id"]: line
            for line in lines((path.parent / "audit-log.ndjson").read_bytes())
        }
        check(len(events) == len(log) > 0, "audit events")
        check(manifest["audit"]["events"] == len(events), "audit count")
        for event in events:
            # ADR 0423. This sample has only ASCII keys and simple numbers.
            event.pop("deployment", None)
            event.pop("deployment_id", None)
            data = json.dumps(event, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            check(
                hashlib.sha256(data.encode()).hexdigest() == log[event["id"]]["event_sha256"],
                "event",
            )


if __name__ == "__main__":
    trust = json.loads((FIRST / "trust.json").read_bytes())
    for name in ("project.tar.gz", "inspection.tar.gz"):
        read_pack(FIRST / name, trust["bundle"])
    report(json.loads((FIRST / "report.json").read_bytes()), set(trust["report"]))
