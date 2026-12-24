"""`iki move`: moving a deployment's work to another, such as a personal install's to the
lab's server (ADR 0380).

Where it's from: ``start`` turns read-only mode on, writes a bundle of each project and a
signed manifest, and saves them in a folder; ``end`` (with the other deployment's receipt)
or ``abandon`` turns it off. Where it goes: ``import`` sends that folder and shows each
project's plan, ``apply`` applies them as reviewed, ``retry`` resumes what didn't apply and
``receipt`` saves what the source ends the move with. ``status`` works on both.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from iki_cli import transfer

if TYPE_CHECKING:
    from iki import Client

MANIFEST = "move.json"
SIGNATURE = "move.json.sig"


def add_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    move = subparsers.add_parser(
        "move",
        help="Move a deployment's work to another, such as your personal Iki's to the lab's.",
        description=(
            "Move every project of this deployment (but samples) to another, with their "
            "history, files, signatures and audit trail. The deployment it's from is "
            "read-only until the move ends. Needs an Org Admin on both, with a token's admin "
            "scope."
        ),
    )
    commands = move.add_subparsers(dest="move_command", metavar="COMMAND")

    start = commands.add_parser(
        "start",
        help="Where it's from: go read-only, bundle every project and save the move.",
        description=(
            "Turns read-only mode on, naming the move, writes a whole-project bundle of each "
            "project but samples, and saves them with the move's signed manifest in a "
            "folder, to take to the deployment the work moves to. You must be the Admin of "
            "every project."
        ),
    )
    start.add_argument("--reason", required=True, help="Why the work moves.")
    start.add_argument("--to", type=Path, help="The folder to save it in (default: iki-move-<id>).")
    _common(start)
    start.set_defaults(handler=run_start)

    status = commands.add_parser("status", help="Where a move stands, on either deployment.")
    status.add_argument("move", nargs="?", help="The move's ID; the latest otherwise.")
    _common(status)
    status.set_defaults(handler=run_status)

    end = commands.add_parser(
        "end",
        help="Where it's from: end the move once the other deployment has it all.",
        description=(
            "Ends the move with the receipt the deployment it moved to gives (`iki move "
            "receipt` there): this deployment leaves read-only mode."
        ),
    )
    end.add_argument("move", help="The move's ID.")
    end.add_argument("--receipt", type=Path, required=True, help="The receipt's file.")
    end.add_argument("--reason", required=True, help="Why: the audit log keeps it.")
    _common(end)
    end.set_defaults(handler=run_end)

    abandon = commands.add_parser(
        "abandon",
        help="Stop a move: where it's from, leave read-only and keep the work; where it goes, "
        "discard what isn't applied.",
    )
    abandon.add_argument("move", help="The move's ID.")
    abandon.add_argument("--reason", required=True, help="Why: the audit log keeps it.")
    _common(abandon)
    abandon.set_defaults(handler=run_abandon)

    imported = commands.add_parser(
        "import",
        help="Where it goes: send a move's folder and show each project's plan.",
        description=(
            "Checks the move's signature with the key this deployment trusts for where it's "
            "from, makes a project for each in the team (or finds the one an earlier import "
            "of it went into), sends each bundle and waits for its plan. Nothing changes "
            "until you apply them. Importing the same move again resumes it."
        ),
    )
    imported.add_argument("folder", type=Path, help="The folder `iki move start` saved.")
    imported.add_argument("--team", required=True, help="The team for its projects: ID or name.")
    imported.add_argument(
        "--name",
        action="append",
        default=[],
        metavar="SLUG=NAME",
        help="Name a project here, by its slug there, when the team has its name. Repeat.",
    )
    imported.add_argument(
        "--people-mapping",
        type=Path,
        help="A reviewed CSV mapping the source's people to people here, for every project.",
    )
    _common(imported)
    imported.set_defaults(handler=run_import)

    apply = commands.add_parser(
        "apply",
        help="Where it goes: apply the move's plans as you reviewed them.",
        description=(
            "Applies each project's plan in the move's order, each whole or not at all, and "
            "projects that refer to each other together. If a plan changed since you "
            "reviewed them, nothing is applied."
        ),
    )
    apply.add_argument("move", help="The move's ID.")
    apply.add_argument("--plan", required=True, help="The move's plan `iki move import` printed.")
    apply.add_argument("--reason", required=True, help="Why: the audit log keeps it.")
    _common(apply)
    apply.set_defaults(handler=run_apply)

    people = commands.add_parser(
        "people",
        help="Where it goes: give the move a reviewed email mapping of its people, or take "
        "it away, and show the plans again.",
        description=(
            "One mapping says who the source's people are here for all the move's projects. "
            "Each project not applied is planned again with it, so review the plans again "
            "and apply them with the new plan."
        ),
    )
    people.add_argument("move", help="The move's ID.")
    given = people.add_mutually_exclusive_group(required=True)
    given.add_argument(
        "--mapping", type=Path, help="The CSV: a source and a target column, a line per person."
    )
    given.add_argument("--remove", action="store_true", help="Take the move's mapping away.")
    _common(people)
    people.set_defaults(handler=run_people)

    retry = commands.add_parser(
        "retry",
        help="Where it goes: plan again what isn't applied, sending what didn't arrive.",
    )
    retry.add_argument("move", help="The move's ID.")
    retry.add_argument("folder", type=Path, help="The folder `iki move start` saved.")
    _common(retry)
    retry.set_defaults(handler=run_retry)

    receipt = commands.add_parser(
        "receipt",
        help="Where it goes: save what this deployment applied, to end the move with.",
    )
    receipt.add_argument("move", help="The move's ID.")
    receipt.add_argument("--to", type=Path, required=True, help="The file to save it in.")
    _common(receipt)
    receipt.set_defaults(handler=run_receipt)
    move.set_defaults(handler=lambda args: _help(move))


def _help(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return 0


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", help="The Iki to call; IKI_URL or your sign-in otherwise.")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=6 * 3600,
        help="How long to wait for Iki, in seconds (default: six hours).",
    )


def _run(command: str, args: argparse.Namespace, work: Any) -> int:  # noqa: ANN401
    from iki import ApiError, IkiError

    try:
        with transfer.client(args.url) as api:
            return int(work(api))
    except ApiError as error:
        if error.code == "stale_plan":
            sys.stderr.write(
                f"iki move {command}: a plan changed since you reviewed them, so nothing was "
                "applied. Review them again with `iki move status`, then apply with the new "
                "plan.\n"
            )
            return 1
        return transfer.failed(f"move {command}", error)
    except (IkiError, transfer.Stop, OSError, ValueError) as error:
        return transfer.failed(f"move {command}", error)


# --- Where it's from -------------------------------------------------------------------------


def run_start(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        move = api.request("POST", "/moves", json={"reason": args.reason})
        sys.stderr.write(
            f"Move {move['id']} started: this Iki is read-only until it ends or is "
            "abandoned. Writing a bundle of each project...\n"
        )
        move = transfer.wait(
            lambda: api.request("GET", f"/moves/{move['id']}"),
            lambda m: m["state"] != "exporting",
            timeout=args.timeout,
            what="Writing the move's bundles",
        )
        if move["state"] != "ready":
            raise transfer.Stop(
                f"The move {move['state']}: {move['error']} Abandon it with `iki move "
                f"abandon {move['id']} --reason ...`, then start again."
            )
        folder = args.to or Path(f"iki-move-{move['id'][:8]}")
        folder.mkdir(parents=True, exist_ok=True)
        signed = api.request("GET", f"/moves/{move['id']}/manifest")
        (folder / MANIFEST).write_text(signed["manifest"], encoding="utf-8")
        (folder / SIGNATURE).write_text(signed["signature"] + "\n", encoding="utf-8")
        for project in move["projects"]:
            export = project["export"]
            transfer.download(
                api,
                f"/bundles/{export['id']}/content",
                name=export["file_name"],
                sha256=export["sha256"],
                to=folder,
                what=export["file_name"],
            )
        if args.json:
            transfer.dump({**move, "saved_to": str(folder)}, out)
            return 0
        _print_outgoing(move, out)
        source = json.loads(signed["manifest"])["source"]
        print(
            f"\nThis deployment, {source['label']}, signed it. The deployment it moves to "
            "must trust its key, as given to it by someone it trusts:\n"
            f"  {source['deployment_id']}={source['key']}",
            file=out,
        )
        print(
            f"\nSaved in {folder}. Take it to the deployment the work moves to, and there:\n"
            f"  iki move import {folder} --team TEAM",
            file=out,
        )
        return 0

    return _run("start", args, work)


def _print_outgoing(move: dict[str, Any], out: TextIO) -> None:
    print(f"Move {move['id']} from here: {move['state']}", file=out)
    print(f"  Why: {move['reason']}", file=out)
    for project in move["projects"]:
        export = project["export"]
        size = f"{export['size']:,} bytes" if export.get("size") else export["state"]
        print(f"  {project['name']}: {export['file_name']} ({size})", file=out)
    for skipped in move["skipped"]:
        print(f"  {skipped['name']} stays here: it's a sample project.", file=out)
    if move.get("error"):
        print(f"  {move['error']}", file=out)
    if move.get("finished_at"):
        print(
            f"  {move['state'].title()} by {move['finished_by']['name']}: {move['finish_reason']}",
            file=out,
        )


def run_end(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
        move = api.request(
            "POST", f"/moves/{args.move}/end", json={"reason": args.reason, "receipt": receipt}
        )
        if args.json:
            transfer.dump(move, out)
        else:
            _print_outgoing(move, out)
            print("This Iki is no longer read-only for the move.", file=out)
        return 0

    return _run("end", args, work)


def run_abandon(args: argparse.Namespace, out: TextIO | None = None) -> int:
    from iki import NotFound

    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        body = {"reason": args.reason}
        try:
            move = api.request("POST", f"/moves/{args.move}/abandon", json=body)
            here = False
        except NotFound:
            move = api.request("POST", f"/move-imports/{args.move}/abandon", json=body)
            here = True
        if args.json:
            transfer.dump(move, out)
        elif here:
            _print_incoming(move, out)
        else:
            _print_outgoing(move, out)
            print("This Iki keeps its work, and is no longer read-only for the move.", file=out)
        return 0

    return _run("abandon", args, work)


# --- Where it goes ---------------------------------------------------------------------------


def _team(api: Client, given: str) -> str:
    import uuid

    try:
        return str(uuid.UUID(given))
    except ValueError:
        pass
    found = [t for t in transfer.every(api, "/teams") if given in (t["name"], t.get("slug"))]
    if len(found) != 1:
        raise transfer.Stop(f"No one team is named {given}: give the team's ID.")
    return str(found[0]["id"])


def _archives(folder: Path, document: dict[str, Any]) -> dict[str, Path]:
    """Each bundle of the move in the folder, by its project's ID there."""
    out = {}
    for project in document["projects"]:
        path = folder / Path(project["bundle"]["file"]).name
        if not path.is_file():
            raise transfer.Stop(f"{path} is missing: the folder holds each of the move's bundles.")
        out[project["id"]] = path
    return out


def _send(api: Client, started: dict[str, Any], archives: dict[str, Path]) -> None:
    for upload in started["uploads"]:
        path = archives[upload["source_project"]]
        if transfer.sha256_of(path) != upload["sha256"]:
            raise transfer.Stop(f"{path} isn't the bundle the move's manifest names.")
        sys.stderr.write(f"Sending {path.name}...\n")
        transfer.send_archive(api, upload, path)


def _planned(api: Client, move_id: str, timeout: float) -> dict[str, Any]:
    def settled(move: dict[str, Any]) -> bool:
        for project in move["projects"]:
            made = project["bundle_import"]
            if project["state"] != "applied" and (
                made is None or made["state"] in ("uploading", "scanning", "planning")
            ):
                return False
        return True

    return transfer.wait(
        lambda: api.request("GET", f"/move-imports/{move_id}"),
        settled,
        timeout=timeout,
        what="Planning the move's projects",
    )


def run_import(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        manifest = (args.folder / MANIFEST).read_text(encoding="utf-8")
        signature = (args.folder / SIGNATURE).read_text(encoding="utf-8").strip()
        document = json.loads(manifest)
        archives = _archives(args.folder, document)
        names = {}
        for pair in args.name:
            slug, sep, name = pair.partition("=")
            if not sep or not slug or not name:
                raise transfer.Stop("Give --name as SLUG=NEW NAME.")
            names[slug] = name
        mapping = None
        if args.people_mapping:
            mapping = {
                "name": args.people_mapping.name,
                "csv": args.people_mapping.read_text(encoding="utf-8"),
            }
        started = api.request(
            "POST",
            "/move-imports",
            json={
                "manifest": manifest,
                "signature": signature,
                "team": _team(api, args.team),
                "names": names,
                **({"people_mapping": mapping} if mapping else {}),
            },
        )
        _send(api, started, archives)
        return _show_plans(api, started["id"], args, out)

    return _run("import", args, work)


def _show_plans(api: Client, move_id: str, args: argparse.Namespace, out: TextIO) -> int:
    move = _planned(api, move_id, args.timeout)
    if args.json:
        transfer.dump(move, out)
        return 0 if move["plan"] else 1
    _print_incoming(move, out, plans=True)
    if move["plan"]:
        print(
            "\nReview each project's plan, then apply them all:\n"
            f'  iki move apply {move["id"]} --plan {move["plan"]} --reason "..."',
            file=out,
        )
        return 0
    return 1


def _print_incoming(move: dict[str, Any], out: TextIO, *, plans: bool = False) -> None:
    source = move["source"]
    print(f"Move {move['id']} from {source['label']}: {move['state']}", file=out)
    print(f"  Started there by {source['started_by']['name']}: {source['reason']}", file=out)
    if mapping := move.get("people_mapping"):
        print(
            f"  People mapped by {mapping['name'] or 'a mapping'} "
            f"({len(mapping['entries'])} line{'' if len(mapping['entries']) == 1 else 's'})",
            file=out,
        )
    group = None
    for project in move["projects"]:
        together = " (applied together with the one before)" if project["group"] == group else ""
        group = project["group"]
        print(
            f"  {project['name']} -> {project['project']['name']}: {project['state']}{together}",
            file=out,
        )
        if plans and project.get("regulated_source") and project["state"] != "applied":
            print("    This project will require reasons for corrections.", file=out)
        if project["why"]:
            print(f"    {project['why']}", file=out)
        if plans and project["bundle_import"] and project["state"] != "applied":
            transfer.print_plan(project["bundle_import"], out, indent="    ")


def run_apply(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        api.request(
            "POST",
            f"/move-imports/{args.move}/apply",
            json={"plan": args.plan, "reason": args.reason},
        )
        move = transfer.wait(
            lambda: api.request("GET", f"/move-imports/{args.move}"),
            lambda m: m["state"] != "applying",
            timeout=args.timeout,
            what="Applying the move",
        )
        if args.json:
            transfer.dump(move, out)
        else:
            _print_incoming(move, out)
            if move["state"] == "complete":
                print(
                    "\nEvery project is applied. Save the receipt, and end the move where "
                    f"it's from with it:\n  iki move receipt {move['id']} --to receipt.json",
                    file=out,
                )
            else:
                print(f"\nFix what stopped, then: iki move retry {move['id']} FOLDER", file=out)
        return 0 if move["state"] == "complete" else 1

    return _run("apply", args, work)


def run_people(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        path = f"/move-imports/{args.move}/people-mapping"
        if args.remove:
            api.request("DELETE", path)
        else:
            api.request(
                "PUT",
                path,
                json={
                    "name": args.mapping.name,
                    "csv": args.mapping.read_text(encoding="utf-8"),
                },
            )
        return _show_plans(api, args.move, args, out)

    return _run("people", args, work)


def run_retry(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        document = json.loads((args.folder / MANIFEST).read_text(encoding="utf-8"))
        if document["id"] != args.move:
            raise transfer.Stop(f"{args.folder} holds move {document['id']}, not {args.move}.")
        started = api.request("POST", f"/move-imports/{args.move}/retry")
        if started["uploads"]:
            _send(api, started, _archives(args.folder, document))
        return _show_plans(api, args.move, args, out)

    return _run("retry", args, work)


def run_receipt(args: argparse.Namespace, out: TextIO | None = None) -> int:
    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        receipt = api.request("GET", f"/move-imports/{args.move}/receipt")
        args.to.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        if args.json:
            transfer.dump(receipt, out)
        elif receipt["complete"]:
            print(
                f"Saved {args.to}. Where it's from:\n"
                f'  iki move end {args.move} --receipt {args.to.name} --reason "..."',
                file=out,
            )
        else:
            print(f"Saved {args.to}, but not every project is applied yet.", file=out)
        return 0 if receipt["complete"] else 1

    return _run("receipt", args, work)


def run_status(args: argparse.Namespace, out: TextIO | None = None) -> int:
    from iki import NotFound

    out = out if out is not None else sys.stdout

    def work(api: Client) -> int:
        here: dict[str, Any] | None = None
        outgoing: dict[str, Any] | None = None
        if args.move:
            try:
                here = api.request("GET", f"/move-imports/{args.move}")
            except NotFound:
                outgoing = api.request("GET", f"/moves/{args.move}")
        else:
            incoming = api.request("GET", "/move-imports", params={"limit": 1})["items"]
            leaving = api.request("GET", "/moves", params={"limit": 1})["items"]
            here = incoming[0] if incoming else None
            outgoing = leaving[0] if leaving and not here else None
            if here and leaving and leaving[0]["started_at"] > here["created_at"]:
                here, outgoing = None, leaving[0]
            if here is None and outgoing is None:
                raise transfer.Stop("There's no move to or from this Iki.")
        if args.json:
            transfer.dump(here or outgoing, out)
        elif here is not None:
            _print_incoming(here, out, plans=here["state"] in ("review", "stopped"))
            if here["state"] == "review":
                print(
                    f"\nApply them: iki move apply {here['id']} --plan {here['plan']} "
                    '--reason "..."',
                    file=out,
                )
        elif outgoing is not None:
            _print_outgoing(outgoing, out)
        return 0

    return _run("status", args, work)
