"""The laptop drill's browser, pinned by the hashes in uv.lock: Playwright and what it
needs, as pip --require-hashes takes them.

    python3 laptop_drill_requirements.py uv.lock > requirements.txt
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path


def main() -> None:
    with Path(sys.argv[1]).open("rb") as stream:
        packages = {p["name"]: p for p in tomllib.load(stream)["package"]}
    wanted, seen = ["playwright"], []
    while wanted:
        name = wanted.pop()
        if name in seen:
            continue
        seen.append(name)
        wanted += [d["name"] for d in packages[name].get("dependencies", [])]
    for name in sorted(seen):
        package = packages[name]
        hashes = " ".join(f"--hash={w['hash']}" for w in package.get("wheels", []))
        sys.stdout.write(f"{name}=={package['version']} {hashes}\n")


if __name__ == "__main__":
    main()
