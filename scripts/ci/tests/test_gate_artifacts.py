"""Exercise the branch's gate with disposable build manifests and artifacts."""

import hashlib
import json
import os
import platform
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "check_test_prerequisites.py"
WASM = b"\x00asm\x01\x00\x00\x00"
PARSER_COPIES = (
    "web/app/wasm/iki_wasm.wasm",
    "web/packages/science/wasm/iki_wasm.wasm",
    "spec/src/iki_spec/iki_wasm.wasm",
)
# scripts/build-wasm.sh also builds the file previews' readers (ADR 0226).
PREVIEWS = "web/app/wasm/iki_previews.wasm"


def write(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


#: scripts/build-wasm.sh also builds the plugin runtime's wheel into iki-spec (ADR 0288).
RUNTIME = "spec/src/iki_spec/plugin_runtime/iki_plugin_runtime-0.1.0-py3-none-any.whl"


def build_wasm(root: Path) -> None:
    """Deliver what scripts/build-wasm.sh builds: the parser's copies, the previews and
    the plugin runtime's wheel."""
    for name in (*PARSER_COPIES, PREVIEWS):
        write(root, name, WASM)
    write(root, RUNTIME, b"PK")


def run_check(root: Path, group: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this repository's gate script
        [sys.executable, str(SCRIPT), group], cwd=root, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "target",
    [
        "check-scale",
        "check-scale-import",
        "check-scale-grid",
        "check-scale-publish-search",
        "check-scale-queue",
        "check-scale-files",
        "check-scale-notebook-search",
        "check-scale-realtime",
        "check-scale-bundles",
    ],
)
def test_scale_targets_fail_before_pytest_without_wasm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    shutil.copyfile(SCRIPT.parents[2] / "Makefile", tmp_path / "Makefile")
    write(tmp_path, "scripts/ci/check_test_prerequisites.py", SCRIPT.read_bytes())
    # Simulate a build that reported success without delivering its output.
    write(tmp_path, "scripts/build-wasm.sh", b"#!/bin/sh\nexit 0\n").chmod(0o755)
    write(
        tmp_path,
        "uv",
        b'#!/bin/sh\nif [ "$2" = "--locked" ]; then\n'
        b'  shift 3\n  exec "$TEST_PYTHON" "$@"\nfi\n'
        b": >pytest-ran\n",
    ).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("TEST_PYTHON", sys.executable)

    make = shutil.which("make")
    assert make is not None
    result = subprocess.run(  # noqa: S603 - the repository Makefile and a stub for uv
        [make, target], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0, result.stdout
    assert "spec/src/iki_spec/iki_wasm.wasm is missing or empty" in result.stderr
    assert not (tmp_path / "pytest-ran").exists()


def test_builds_modules_declared_on_this_branch(tmp_path: Path) -> None:
    build_wasm(tmp_path)
    assert run_check(tmp_path, "wasm").returncode == 0
    runtime = tmp_path / RUNTIME
    runtime.unlink()
    missing_runtime = run_check(tmp_path, "wasm")
    assert missing_runtime.returncode != 0
    assert "plugin runtime wheel" in missing_runtime.stderr
    write(tmp_path, RUNTIME, b"PK")
    sdk = tmp_path / "spec/src/iki_spec/iki_wasm.wasm"
    sdk.write_bytes(b"")
    missing_shared = run_check(tmp_path, "wasm")
    assert missing_shared.returncode != 0 and "scripts/build-wasm.sh" in missing_shared.stderr
    sdk.write_bytes(WASM)
    module = "plugins/sample/data/sample.wasm"
    copy = "spec/src/iki_spec/modules/sample.wasm"
    write(
        tmp_path, module + ".sha256", f"{hashlib.sha256(WASM).hexdigest()}  sample.wasm\n".encode()
    )
    missing_builder = run_check(tmp_path, "wasm")
    assert missing_builder.returncode != 0
    assert "scripts/build-sample-wasm.sh" in missing_builder.stderr
    build = write(tmp_path, "scripts/build-sample-wasm.sh", b"#!/bin/sh\nexit 0\n")
    build.chmod(0o755)
    missing_module = run_check(tmp_path, "wasm")
    assert missing_module.returncode != 0
    assert module in missing_module.stderr
    build.write_text(
        f"#!/bin/sh\nmkdir -p spec/src/iki_spec/modules\n"
        f"cp web/app/wasm/iki_wasm.wasm {module}\ncp {module} {copy}\n"
    )
    assert run_check(tmp_path, "wasm").returncode == 0
    build.write_text("#!/bin/sh\nexit 0\n")
    write(tmp_path, copy, WASM + b"wrong build")
    mismatch = run_check(tmp_path, "wasm")
    assert mismatch.returncode != 0
    assert copy in mismatch.stderr
    write(
        tmp_path, module + ".sha256", f"{hashlib.sha256(WASM).hexdigest()}  other.wasm\n".encode()
    )
    wrong_pin = run_check(tmp_path, "wasm")
    assert wrong_pin.returncode != 0 and f"Invalid pin in {module}.sha256" in wrong_pin.stderr


@pytest.mark.parametrize(
    ("plugin", "name"), [("dna", "oligo-checks"), ("plasmid", "plasmid-tools")]
)
def test_mirrored_modules_use_the_release_pin_on_its_build_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, name: str
) -> None:
    monkeypatch.chdir(tmp_path)
    build_wasm(tmp_path)
    filename = f"{name}.wasm"
    plugin_copy = write(tmp_path, f"plugins/{plugin}/data/{filename}", WASM)
    package_copy = write(tmp_path, f"spec/src/iki_spec/modules/{filename}", WASM)
    pin = plugin_copy.with_suffix(".wasm.sha256")
    pin.write_text(f"{hashlib.sha256(WASM).hexdigest()}  {filename}\n")
    builder = write(tmp_path, f"scripts/build-{name}-wasm.sh", b"#!/bin/sh\nexit 0\n")
    builder.chmod(0o755)
    check = runpy.run_path(str(SCRIPT))["wasm"]

    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    check()
    for installed in (plugin_copy, package_copy):
        installed.write_bytes(WASM + b"other build")
    with pytest.raises(SystemExit, match=pin.name):
        check()

    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    check()
    package_copy.write_bytes(WASM)
    with pytest.raises(SystemExit, match=filename):
        check()


@pytest.mark.parametrize(
    ("missing", "fix"),
    [
        ("app/manifest.json", "make web"),
        ("viewers/assets/bundle.js", "make web"),
        ("app/assets/deferred.wasm", "make web"),
        ("app/assets/nested.wasm", "make web"),
        ("node_modules/axe-core/axe.min.js", "pnpm install --frozen-lockfile"),
        ("web/packages/sample/dist/story.js", "make web"),
        ("web/packages/sample/dist/helper.js", "make web"),
        ("web/packages/sample/dist/fonts/example.woff2", "make web"),
        ("web/packages/sample/dist/stories/viewer.js", "make web"),
        ("web/packages/sample/dist/stories/assets/shared.js", "make web"),
        ("web/packages/sample/dist/stories/assets/shared.css", "make web"),
        ("web/packages/sample/dist/viewer.css", "make web"),
        ("web/packages/sample/stories/example.pdb", "make web"),
        ("web/packages/sample/wasm/parser.wasm", "make web"),
    ],
)
def test_all_web_prerequisites(tmp_path: Path, missing: str, fix: str) -> None:
    static = tmp_path / "server/src/iki_server/web/static"
    for area in ["app", "viewers"]:
        manifest = {"index.ts": {"isEntry": True, "file": "assets/bundle.js"}}
        if area == "app":
            manifest["worker"] = {"file": "assets/deferred.wasm"}
            write(static, "app/assets/deferred.wasm", WASM)
            manifest["worker-entry"] = {"file": "assets/worker.js"}
            write(static, "app/assets/worker.js", b"fetch(`/static/app/assets/nested.wasm`)")
            write(static, "app/assets/nested.wasm", WASM)
        write(static / area, "manifest.json", json.dumps(manifest).encode())
        write(static / area, "assets/bundle.js", b"export {};")
    write(tmp_path, "node_modules/axe-core/axe.min.js", b"axe()")
    package = tmp_path / "web/packages/sample"
    write(
        package,
        "stories/sample.html",
        b'<link rel="stylesheet" href="../dist/viewer.css"><script type="module">'
        b'import "../dist/stories/viewer.js"; fetch("./example.pdb");</script>',
    )
    write(package, "dist/viewer.css", b"body {}")
    write(package, "dist/stories/viewer.js", b'import "./assets/shared.js";')
    write(
        package,
        "dist/stories/assets/shared.js",
        b'new URL("shared.css?no-inline",import.meta.url);',
    )
    write(package, "dist/stories/assets/shared.css", b".viewer {}")
    write(package, "stories/example.pdb", b"Story fixture")
    exports = {
        "./story": {"default": "./dist/story.js"},
        "./fonts.css": {"default": "./dist/fonts.css"},
    }
    write(package, "package.json", json.dumps({"exports": exports}).encode())
    write(package, "dist/story.js", b'import { shared } from "./helper.js";')
    write(
        package,
        "dist/helper.js",
        b'export const shared = new URL("../wasm/parser.wasm", import.meta.url);',
    )
    write(package, "wasm/parser.wasm", WASM)
    write(package, "dist/fonts.css", b'@font-face { src: url("fonts/example.woff2") }')
    write(package, "dist/fonts/example.woff2", b"font")
    assert run_check(tmp_path, "web").returncode == 0
    ((tmp_path if missing.startswith(("node_modules/", "web/")) else static) / missing).unlink()
    failure = run_check(tmp_path, "web")
    assert failure.returncode != 0 and missing in failure.stderr and fix in failure.stderr


def test_builds_packaged_module_and_checks_delivered_bytes(tmp_path: Path) -> None:
    build_wasm(tmp_path)
    write(tmp_path, "worker/crates/iki-wasm/standalone/sample/Cargo.toml", b"[package]")
    write(tmp_path, "plugins/sample/data/unrelated.sha256", b"lock for a different asset")
    marker = "sample.wasm.sha256"
    lock = write(
        tmp_path, f"plugins/sample/data/{marker}", hashlib.sha256(WASM).hexdigest().encode()
    )
    builder = "scripts/build-sample-wasm.sh"
    missing_builder = run_check(tmp_path, "wasm")
    assert missing_builder.returncode != 0 and builder in missing_builder.stderr
    script = write(tmp_path, builder, b"#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    package = tmp_path / "spec/src/iki_spec/modules"
    module = package / "sample.wasm"
    missing = run_check(tmp_path, "wasm")
    assert missing.returncode != 0 and "spec/src/iki_spec/modules/sample.wasm" in missing.stderr
    script.write_text(
        "#!/bin/sh\nmkdir -p spec/src/iki_spec/modules\n"
        "cp web/app/wasm/iki_wasm.wasm spec/src/iki_spec/modules/sample.wasm\n"
    )
    notice = package / "sample.wasm.notices.html"
    missing_notice = run_check(tmp_path, "wasm")
    assert missing_notice.returncode != 0 and notice.name in missing_notice.stderr
    notice.write_text("<p>Rust library notice</p>")
    assert run_check(tmp_path, "wasm").returncode == 0
    assert module.read_bytes() == WASM
    lock.write_text("0" * 64)
    mismatch = run_check(tmp_path, "wasm")
    assert mismatch.returncode != 0 and marker in mismatch.stderr
    lock.unlink()
    no_lock = run_check(tmp_path, "wasm")
    assert no_lock.returncode != 0 and marker in no_lock.stderr


def test_the_gate_checks_the_three_parser_copies(tmp_path: Path) -> None:
    build_wasm(tmp_path)
    for name in PARSER_COPIES:
        (tmp_path / name).unlink()
        missing = run_check(tmp_path, "wasm")
        assert missing.returncode != 0 and name in missing.stderr
        write(tmp_path, name, WASM)
    write(tmp_path, PARSER_COPIES[1], WASM + b"different")
    mismatch = run_check(tmp_path, "wasm")
    assert mismatch.returncode != 0 and PARSER_COPIES[1] in mismatch.stderr


def test_the_gate_checks_the_previews_module(tmp_path: Path) -> None:
    build_wasm(tmp_path)
    assert run_check(tmp_path, "wasm").returncode == 0
    previews = tmp_path / PREVIEWS
    for broken in (None, b"", b"<html>not a module</html>"):
        if broken is None:
            previews.unlink()
        else:
            previews.write_bytes(broken)
        failure = run_check(tmp_path, "wasm")
        assert failure.returncode != 0 and PREVIEWS in failure.stderr
        assert "scripts/build-wasm.sh" in failure.stderr
    previews.write_bytes(WASM)
    assert run_check(tmp_path, "wasm").returncode == 0


def test_oligo_factory_outputs_and_pin_follow_the_actual_build_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    build_wasm(tmp_path)
    name = "oligo-measurement.wasm"
    package = write(tmp_path, f"spec/src/iki_spec/modules/{name}", WASM)
    plugin = write(tmp_path, f"plugins/dna/data/{name}", WASM)
    notice = write(tmp_path, f"spec/src/iki_spec/modules/{name}.notices.html", b"notice")
    pin = write(tmp_path, f"plugins/dna/data/{name}.sha256", f"{'0' * 64}  {name}\n".encode())
    build = write(
        tmp_path,
        "scripts/build-oligo-wasm.sh",
        b'#!/bin/sh\ntest "$1" = --check && cmp web/app/wasm/iki_wasm.wasm "$2"\n',
    )
    build.chmod(0o755)
    check = runpy.run_path(str(SCRIPT))["wasm"]
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    check()  # The release pin and this native build may differ.
    for path in (package, plugin, notice, pin):
        saved = path.read_bytes()
        path.unlink()
        with pytest.raises(SystemExit, match=path.name):
            check()
        path.write_bytes(saved)
    plugin.write_bytes(WASM + b"wrong mirror")
    with pytest.raises(SystemExit, match=name):
        check()
    # Identically replacing both native outputs must also fail.
    package.write_bytes(plugin.read_bytes())
    with pytest.raises(SystemExit, match=r"build-oligo-wasm\.sh"):
        check()
    package.write_bytes(WASM)
    plugin.write_bytes(WASM)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    with pytest.raises(SystemExit, match=r"oligo-measurement\.wasm\.sha256"):
        check()
    pin.write_text(f"{hashlib.sha256(WASM).hexdigest()}  {name}\n")
    check()
