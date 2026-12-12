"""What `iki bundle` and `iki move` share: sending archives, waiting, and printing plans.

They call the API with your sign-in (``iki.login``) or ``IKI_TOKEN``, at ``--url`` or
``IKI_URL``: exporting, importing and moving need an Org Admin, and a token's admin scope.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

if TYPE_CHECKING:
    from iki import Client

#: How often to ask whether something finished, in seconds.
POLL = 2.0


class Stop(Exception):  # noqa: N818 - how a command stops, with what to say
    pass


def client(url: str | None) -> Client:
    from iki import Client

    return Client(url, timeout=120)


def wait(
    read: Callable[[], dict[str, Any]],
    done: Callable[[dict[str, Any]], bool],
    *,
    timeout: float,
    what: str,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        found = read()
        if done(found):
            return found
        if time.monotonic() > deadline:
            raise Stop(f"{what} is taking longer than {timeout:.0f} s: check again later.")
        sleep(POLL)


def send_archive(api: Client, made: Mapping[str, Any], path: Path) -> None:
    """Sends an archive's parts to the import that asked for them, and completes it."""
    from iki import _uploads

    parts = made["parts"]
    if not parts:
        raise Stop(f"Iki asked for no part of {path.name}.")
    import_id = made.get("bundle_import") or made["id"]
    upload = {"parts": parts, "part_size": parts[0]["size"]}
    with path.open("rb") as source:
        _uploads._send_parts(api, f"/imports/{import_id}", upload, source, 0)  # type: ignore[arg-type]
    api.request("POST", f"/imports/{import_id}/complete")


def sha256_of(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def download(api: Client, content: str, *, name: str, sha256: str, to: Path, what: str) -> Path:
    from importlib import import_module

    sdk = import_module("iki.client")
    return Path(sdk._download(api, content, name=name, sha256=sha256, to=to, what=what))


def dump(value: Any, out: TextIO) -> None:  # noqa: ANN401 - JSON
    json.dump(value, out, indent=2, ensure_ascii=False)
    out.write("\n")


def every(api: Client, path: str) -> list[dict[str, Any]]:
    """Every item of a list the API pages (ADR 0291)."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = api.request("GET", path, params={"limit": 100, "cursor": cursor})
        items += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return items


def _n(count: int, word: str, plural: str | None = None) -> str:
    return f"{count:,} {word if count == 1 else (plural or word + 's')}"


def print_plan(made: Mapping[str, Any], out: TextIO, *, indent: str = "") -> None:
    """An import's plan, as a terminal reads it."""
    source = made.get("source") or {}
    plan = made.get("plan")
    p = indent
    project = source.get("project") or {}
    print(f"{p}{made.get('name', '')}: {made['state']}", file=out)
    if source:
        where = source.get("label") or source.get("deployment", "")
        known = source.get("deployment_id")
        print(
            f"{p}  From {where}"
            + (f" (deployment {known})" if known else "")
            + (f", project {project.get('name')}" if project.get("name") else ""),
            file=out,
        )
        print(
            f"{p}  Exported by {source.get('exported_by', {}).get('name', '')}: "
            f"{source.get('reason', '')}",
            file=out,
        )
    if made.get("error"):
        print(f"{p}  {made['error']}", file=out)
    if not plan:
        return
    c = plan["counts"]
    print(
        f"{p}  Entities: {c['new']:,} new, {c['update']:,} updated, {c['skip']:,} here already, "
        f"{c['conflict']:,} in conflict"
        + (f" ({c['renumbered']:,} renumbered)" if c.get("renumbered") else "")
        + f"; {_n(c['revisions'], 'revision')} added",
        file=out,
    )
    print(
        f"{p}  People: {c['people']:,}"
        + (f", {_n(c['placeholders'], 'placeholder')}" if c.get("placeholders") else ""),
        file=out,
    )
    files = plan["files"]
    print(
        f"{p}  Files: {files['files']:,} ({files['here']:,} here, {files['carried']:,} carried, "
        f"{files['registered']:,} registered where they are)",
        file=out,
    )
    if c.get("runs") or c.get("runs_here"):
        print(f"{p}  Runs: {c.get('runs', 0):,} new, {c.get('runs_here', 0):,} here", file=out)
    outside = plan["outside"]
    if outside["count"]:
        print(
            f"{p}  Outside references: {outside['count']:,} ({outside['here']:,} here"
            + (
                f", {outside['arriving']:,} arriving with the move"
                if outside.get("arriving")
                else ""
            )
            + ")",
            file=out,
        )
    for name, section in sorted((plan.get("sections") or {}).items()):
        if section:
            shown = ", ".join(f"{k} {v}" for k, v in section.items() if isinstance(v, int))
            if shown:
                print(f"{p}  {name}: {shown}", file=out)
    for key in plan.get("signing_keys") or []:
        print(f"{p}  Trusts signing key {key['key']} for {key['deployment']}", file=out)
    for warning in plan.get("warnings") or []:
        print(f"{p}  Note: {warning}", file=out)
    for problem in plan.get("problems") or []:
        print(f"{p}  Problem: {problem}", file=out)
    print(f"{p}  {'Can be applied.' if plan['applicable'] else 'Can not be applied.'}", file=out)


def failed(command: str, error: BaseException, err: TextIO | None = None) -> int:
    err = err if err is not None else sys.stderr
    print(f"iki {command}: {error}", file=err)
    return 1
