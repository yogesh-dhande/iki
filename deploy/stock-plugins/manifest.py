#!/usr/bin/env python3
"""Emit the immutable ConfigMap for an already verified, digest-pinned stock image."""

import argparse
import hashlib
import json
import re
from pathlib import Path

_LOCK = {"apiVersion": "iki/v1", "kind": "PluginLock", "plugins": []}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="ConfigMap name")
    parser.add_argument("image", help="Verified image reference pinned by digest")
    parser.add_argument("revision", help="Full commit from the verified image configuration")
    args = parser.parse_args()
    if not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", args.image):
        parser.error("Supply the verified image reference by digest.")
    if not re.fullmatch(r"[a-f0-9]{40}", args.revision):
        parser.error("Supply the verified image's full build revision.")
    directory = Path(__file__).resolve().parent
    lock = "".join(f"{key}: {value}\n" for key, value in _LOCK.items())
    print(  # noqa: T201 - manifest is the program output
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": args.name},
                "immutable": True,
                "data": {
                    "__init__.py": (directory / "stock_package.py").read_text("utf-8"),
                    "reconcile.py": (directory / "reconcile.py").read_text("utf-8"),
                    "image.json": json.dumps(
                        {"digest": args.image.split("@")[1], "revision": args.revision}
                    ),
                    "plugins.lock.yaml": lock,
                    "lock.json": json.dumps(
                        {
                            "lockfile_sha256": hashlib.sha256(lock.encode()).hexdigest(),
                            "lock": _LOCK,
                            "plugins": [],
                        }
                    ),
                },
            }
        )
    )


if __name__ == "__main__":
    main()
