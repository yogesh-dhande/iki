"""Follow a run with a read-scoped bearer token."""

# ruff: noqa: T201 - command output

import argparse
import os
import time
from urllib.parse import quote

import httpx2

from iki.auth import normalize_url

ENDED = {"succeeded", "failed", "cancelled", "timed_out", "rejected", "declined"}


def follow(client: httpx2.Client, ref: str) -> None:
    path = "/api/v1/runs/" + quote(ref, safe="")
    for attempt in range(5):
        try:
            with client.sse(path + "/events") as stream:
                stream.response.raise_for_status()
                for message in stream:
                    if message.event in {"ready", "run", "resync"}:
                        run = client.get(path).raise_for_status().json()
                        print(run["hrid"], run["status"], flush=True)
                        if run["status"] in ENDED:
                            return
        except httpx2.TransportError:
            if attempt == 4:
                raise
        if attempt < 4:
            time.sleep(2**attempt)
    raise SystemExit("The stream closed. Check the run before reconnecting.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run")
    args = parser.parse_args()
    with httpx2.Client(
        base_url=normalize_url(os.environ["IKI_URL"]),
        headers={"Authorization": "Bearer " + os.environ["IKI_TOKEN"]},
        timeout=60,
    ) as client:
        follow(client, args.run)


if __name__ == "__main__":
    main()
