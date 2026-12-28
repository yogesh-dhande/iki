"""Follow a run with a read-scoped service credential."""

# ruff: noqa: T201 - command output

import argparse
import os
import time
from urllib.parse import quote

import httpx2

from iki.auth import client_grant, normalize_url

ENDED = {"succeeded", "failed", "cancelled", "timed_out", "rejected", "declined"}


def follow(client: httpx2.Client, ref: str, credential: httpx2.BasicAuth) -> None:
    path = "/api/v1/runs/" + quote(ref, safe="")
    token = ""
    renew_at = 0.0

    def authorization() -> dict[str, str]:
        nonlocal token, renew_at
        if not token or time.monotonic() >= renew_at:
            token, renew_at = client_grant(client, credential, "read")
        return {"Authorization": "Bearer " + token}

    for attempt in range(5):
        try:
            with client.sse(path + "/events", headers=authorization()) as stream:
                stream.response.raise_for_status()
                for message in stream:
                    if message.event == "signed_out":
                        token = ""
                        break
                    if message.event in {"ready", "run", "resync"}:
                        response = client.get(path, headers=authorization())
                        run = response.raise_for_status().json()
                        print(run["hrid"], run["status"], flush=True)
                        if run["status"] in ENDED:
                            return
        except httpx2.HTTPStatusError as error:
            if error.response.status_code != 401 or attempt == 4:
                raise
            token = ""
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
    credential = httpx2.BasicAuth(os.environ["IKI_CLIENT_ID"], os.environ["IKI_CLIENT_SECRET"])
    with httpx2.Client(base_url=normalize_url(os.environ["IKI_ISSUER"]), timeout=60) as client:
        follow(client, args.run, credential)


if __name__ == "__main__":
    main()
