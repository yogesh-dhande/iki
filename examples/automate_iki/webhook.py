"""Verify a saved delivery with its original headers and raw request body."""

# ruff: noqa: T201 - command output

import argparse
import base64
import hmac
import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path


def verify(secret: str, headers: Mapping[str, str], body: bytes) -> str:
    fields = {name.lower(): value for name, value in headers.items()}
    message_id = fields["webhook-id"]
    timestamp = fields["webhook-timestamp"]
    if abs(time.time() - int(timestamp)) > 300:
        raise ValueError("Delivery timestamp outside the five-minute window")
    if not secret.startswith("whsec_"):
        raise ValueError("Invalid webhook secret")
    key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    if len(key) != 32:
        raise ValueError("Invalid webhook secret")
    signed = f"{message_id}.{timestamp}.".encode() + body
    expected = b"v1," + base64.b64encode(hmac.digest(key, signed, "sha256"))
    if not any(
        hmac.compare_digest(expected, s) for s in fields["webhook-signature"].encode().split()
    ):
        raise ValueError("Invalid webhook signature")
    return message_id


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("headers", type=Path)
    args = parser.parse_args()
    headers = json.loads(args.headers.read_text())
    body = sys.stdin.buffer.read()
    message_id = verify(os.environ["IKI_WEBHOOK_SECRET"], headers, body)
    print(message_id, json.loads(body)["type"])


if __name__ == "__main__":
    main()
