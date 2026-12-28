"""Check the release's installable Python graph and the files it carries."""

import json
import os
import sys
from email.parser import BytesParser
from importlib import metadata, util
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec/src/iki_spec"
DEPENDENCIES = {
    "ikisci": set(),
    "iki-spec": set(),
    "iki-codegen": {"iki-spec"},
    "iki-server": {"iki-spec"},
    "iki-cli": {"iki-spec", "iki-codegen", "iki-server", "ikisci"},
}


def check_resources(spec: Path) -> None:
    for name, expected in resources().items():
        if (spec / name).read_bytes() != expected:
            raise ValueError(f"Installed iki-spec differs from the release for {name}")


def resources() -> dict[str, bytes]:
    (runtime,) = (SPEC / "plugin_runtime").glob("iki_plugin_runtime-*.whl")
    files = {
        f"plugin_runtime/{runtime.name}": runtime.read_bytes(),
        "units/UCUM-LICENSE.md": (SPEC / "units/UCUM-LICENSE.md").read_bytes(),
        "iki_wasm.wasm": (SPEC / "iki_wasm.wasm").read_bytes(),
        "iki_wasm.wasm.sha256": (ROOT / "server/iki_wasm.wasm.sha256").read_bytes(),
        "rust-standard-library.html": (SPEC / "rust-standard-library.html").read_bytes(),
    }
    for module in ("plasmid-tools", "oligo-checks", "oligo-measurement", "dna-annotation"):
        path = f"modules/{module}.wasm"
        files[path] = (SPEC / path).read_bytes()
        files[f"{path}.notices.html"] = files["rust-standard-library.html"]
    return files


def check_wheels(directory: Path, contract: str) -> None:
    from packaging.requirements import Requirement
    from packaging.version import Version

    release = Version(contract)
    if (tag := os.environ.get("IKI_RELEASE_VERSION")) and Version(tag) != release:
        raise ValueError(f"Release v{tag} does not match OpenAPI {contract}")
    found: set[str] = set()
    for wheel in sorted(directory.glob("*.whl")):
        with ZipFile(wheel) as archive:
            names = archive.namelist()
            (info,) = [
                n.removesuffix("METADATA") for n in names if n.endswith(".dist-info/METADATA")
            ]
            package = BytesParser().parsebytes(archive.read(info + "METADATA"))
            name = str(package["Name"])
            if (
                name in found
                or name not in DEPENDENCIES
                or Version(str(package["Version"])) != release
            ):
                raise ValueError(f"Unexpected wheel for OpenAPI {contract}: {wheel.name}")
            found.add(name)
            for notice in ("LICENSE", "NOTICE"):
                if not archive.read(info + "licenses/" + notice):
                    raise ValueError(f"{wheel.name} needs {notice}")
            for path in names:
                if name == "iki-server" and path.endswith((".wasm", ".wasm.notices.html")):
                    raise ValueError(f"{wheel.name} duplicates the spec's {path}")
                if set(Path(path).parts) & {
                    "tests",
                    "fixtures",
                    "__pycache__",
                    ".git",
                    ".venv",
                } or path.endswith((".pyc", ".env", ".cwasm", "conftest.py")):
                    raise ValueError(f"{wheel.name} includes {path}")
            if name == "iki-spec":
                for path, data in resources().items():
                    if archive.read(f"iki_spec/{path}") != data:
                        raise ValueError(f"{wheel.name} differs from the release for {path}")
            edges = set()
            for raw in package.get_all("Requires-Dist", []):
                requirement = Requirement(raw)
                if requirement.name in DEPENDENCIES:
                    if str(requirement.specifier) != f"=={release}":
                        raise ValueError(f"{name} must pin {requirement.name} to {release}")
                    edges.add(requirement.name)
            if edges != DEPENDENCIES[name]:
                raise ValueError(f"Unexpected Iki dependencies of {name}: {edges}")
            # A constraint selects the exact artifact without adding it to the install.
            sys.stdout.write(f"{name} @ {wheel.resolve().as_uri()}\n")
    if found != DEPENDENCIES.keys():
        raise ValueError(f"Missing wheels: {DEPENDENCIES.keys() - found}")


def check_install(contract: str) -> None:
    import iki  # noqa: F401
    import iki_codegen  # noqa: F401
    from iki_spec import wasm

    server = sys.version_info >= (3, 14)
    if (util.find_spec("iki_server") is not None) != server:
        raise ValueError("iki-server must be installed only on Python 3.14 and later")
    if server:
        import psycopg

        import iki_server

        if not iki_server.__version__ or not psycopg.__version__:
            raise ValueError("The installed server needs its database driver")
    for name in DEPENDENCIES:
        if (server or name != "iki-server") and metadata.version(name) != contract:
            raise ValueError(f"Installed {name} must match OpenAPI {contract}")
    check_resources(wasm.WASM.parent)


if __name__ == "__main__":
    version = json.loads((ROOT / "web/packages/sdk/openapi.json").read_bytes())["info"]["version"]
    if "--installed" in sys.argv:
        check_install(version)
    else:
        check_wheels(Path(sys.argv[1]), version)
