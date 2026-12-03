"""Send a deployment upgrade proposal to the candidate's operator API."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def add_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = commands.add_parser(
        "preflight", help="Check one deployment upgrade hop and print the JSON report."
    )
    parser.add_argument("request", type=Path, help="The deployment preflight request JSON.")
    parser.add_argument(
        "--url", help="The candidate API URL (defaults to IKI_URL or your sign-in)."
    )
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    from httpx2 import HTTPError

    from iki import Client, IkiError

    try:
        request = json.loads(args.request.read_text(encoding="utf-8"))
        with Client(args.url, timeout=75) as client:
            report = client.request("POST", "/deployment/preflight", json=request)
        if report.get("schema_version") != "iki.deployment-preflight/v1":
            raise ValueError("Expected an iki.deployment-preflight/v1 report.")
        code = {"approved": 0, "intermediates_required": 1, "refused": 1, "incomplete": 2}[
            report["verdict"]
        ]
    except (IkiError, HTTPError, OSError, ValueError, KeyError, AttributeError) as error:
        sys.stderr.write(f"iki deploy preflight: {error}\n")
        return 2
    json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return code
