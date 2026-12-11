#!/usr/bin/env python3
"""Retry a publish command when the client reports a transient transport failure."""

import json
import re
import subprocess
import sys
import time
from collections.abc import Callable

HTTP_5XX = re.compile(
    r"\b(?:HTTP(?:/\d(?:\.\d)?)? |status(?: code)?[: ]+)5\d\d\b|"
    r"\(5\d\d\) unexpected result from transparency log\b",
    re.I,
)
NETWORK_FAILURE = re.compile(
    r'\b(?:GET|HEAD|POST|PUT|PATCH|DELETE) "?https?://[^\s"]+"?: [^\n]*'
    r"\b(?:i/o timeout|context deadline exceeded|connection (?:refused|reset by peer)|"
    r"network is unreachable|temporary failure in name resolution|no such host|"
    r"TLS handshake timeout|EOF)\b",
    re.I,
)
VERIFICATION_FAILURE = re.compile(
    r"no matching (?:signatures|attestations):|(?:signature|certificate) verification failed|"
    r"failed to verify (?:the )?(?:signature|certificate)|"
    r"invalid signature|certificate identity mismatch",
    re.I,
)
# These exact Cosign v3 diagnostics mean there is no signature to reuse. A missing
# image, invalid signature or a failed identity check still fails the publish job.
UNSIGNED = {
    "Error: no signatures found",
    "Error: no valid bundles exist in registry",
    "Error: no matching signatures exist",
}
SIGNATURE_TYPES = {"https://sigstore.dev/cosign/sign/v1", "cosign container image signature"}


def run(*command: str, capture_stdout: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the publish workflow supplies the command and arguments
        command,
        stdout=subprocess.PIPE if capture_stdout else None,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        check=False,
    )


def sign_if_needed(ref: str, identity: str) -> subprocess.CompletedProcess[str]:
    # Check on every attempt in case a previous upload succeeded before its response was lost.
    existing = run(
        "cosign",
        "verify",
        ref,
        "--output",
        "json",
        "--certificate-identity",
        identity,
        "--certificate-oidc-issuer",
        "https://token.actions.githubusercontent.com",
        capture_stdout=True,
    )
    if existing.returncode == 0:
        # Cosign 3.1.5 can also return verified SBOMs or provenance in this output.
        verified = json.loads(existing.stdout)
        if any(item["critical"]["type"] in SIGNATURE_TYPES for item in verified or ()):
            sys.stdout.write(f"Already signed by {identity}: {ref}\n")
            return existing
    elif UNSIGNED.isdisjoint(existing.stderr.splitlines()):
        return existing
    return run("cosign", "sign", "--yes", ref)


def retry(operation: Callable[[], subprocess.CompletedProcess[str]]) -> int:
    result = operation()
    for attempt, delay in enumerate((40, 80, 160, 320), 1):
        if (
            result.returncode == 0
            or VERIFICATION_FAILURE.search(result.stderr)
            or not (HTTP_5XX.search(result.stderr) or NETWORK_FAILURE.search(result.stderr))
        ):
            break
        sys.stderr.write(result.stderr)
        sys.stderr.write(f"Transient publish error on attempt {attempt}. Retrying in {delay}s.\n")
        time.sleep(delay)
        result = operation()
    sys.stderr.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        sys.exit("Usage: retry-sigstore.py COMMAND [ARG ...] or sign-image REF IDENTITY")
    if args[0] == "sign-image":
        ref, identity = args[1:]
        sys.exit(retry(lambda: sign_if_needed(ref, identity)))
    sys.exit(retry(lambda: run(*args)))
