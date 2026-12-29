"""Register a sequence with a stable submission key and update its name."""

# ruff: noqa: T201 - command output

import argparse
from typing import Any

import iki


def register(client: iki.Client, body: dict[str, Any], key: str) -> str:
    # The SDK sends it again under the key through 429, 502, 503, 504, a dropped
    # connection and in_progress, and Iki makes it once.
    created = client.request("POST", "/entities", json=body, headers={"Idempotency-Key": key})
    return str(created["hrid"])


def rename(client: iki.Client, ref: str, name: str) -> None:
    entity = client.entities.get(ref)
    original = entity["values"].get("name")
    if original == name:
        return
    if original:
        raise SystemExit(f"{ref} already has a name. Check it before editing.")
    for attempt in range(2):
        try:
            client.entities.update(
                ref, {"name": name}, revision=entity["revision"], reason="Confirm the protein name"
            )
            return
        except iki.Stale:
            entity = client.entities.get(ref)
            current = entity["values"].get("name")
            if current == name:
                return
            if current != original or attempt:
                raise


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("project_id")
    parser.add_argument("key")
    parser.add_argument("sequence")
    parser.add_argument("name")
    parser.add_argument("--type", default="iki/protein.Protein")
    args = parser.parse_args()
    body = {"project": args.project_id, "type": args.type, "values": {"sequence": args.sequence}}
    try:
        with iki.Client(scopes=["read", "write"]) as client:
            ref = register(client, body, args.key)
            rename(client, ref, args.name)
            print(ref)
    except iki.RateLimited as error:
        delay = error.retry_after
        when = "later" if delay is None else f"after {delay} seconds"
        raise SystemExit(f"Rate limited. Retry {when} with the same key.") from error
    except iki.Unreachable as error:
        raise SystemExit("Iki didn't answer. Run it again with the same key.") from error
    except iki.ApiError as error:
        if error.status != 503 and error.code != "in_progress":
            raise
        raise SystemExit("Iki couldn't finish it yet. Run it again with the same key.") from error


if __name__ == "__main__":
    main()
