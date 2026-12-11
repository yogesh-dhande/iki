"""iki-spec's build backend: a wheel or source distribution is built only with iki-wasm in it,
built afresh by scripts/build-wasm.sh from a checkout."""

import importlib.util
import stat
import subprocess
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

SPEC = Path(__file__).parents[1]


def backend() -> ModuleType:
    found = importlib.util.spec_from_file_location(
        "iki_spec_build", SPEC / "backend" / "iki_spec_build.py"
    )
    assert found is not None and found.loader is not None
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


def checkout(root: Path, script: str) -> Path:
    """A checkout's layout: the spec project, the worker's crates and the script."""
    project = root / "spec"
    (project / "src" / "iki_spec").mkdir(parents=True)
    (root / "worker").mkdir()
    (root / "scripts").mkdir()
    build = root / "scripts" / "build-wasm.sh"
    build.write_text(f"#!/bin/sh\nset -eu\n{script}\n")
    build.chmod(build.stat().st_mode | stat.S_IXUSR)
    return project


def test_iki_specs_package_is_built_by_its_own_backend() -> None:
    config = tomllib.loads((SPEC / "pyproject.toml").read_text())
    assert config["build-system"]["build-backend"] == "iki_spec_build"
    assert config["build-system"]["backend-path"] == ["backend"]
    # Carried by the source distribution, so a wheel builds from it too.
    assert "backend/iki_spec_build.py" in config["tool"]["uv"]["build-backend"]["source-include"]


def test_iki_wasm_is_only_ever_built() -> None:
    """Every copy of iki-wasm is a build's (scripts/build-wasm.sh, the images'). One committed
    would be a module no build replaces, shipped beside the one that's run."""
    root = SPEC.parent

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - argv built here
            ["git", *args],  # noqa: S607 - git from the PATH
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )

    assert git("ls-files", "*.wasm").stdout.split() == []
    for left in ("spec/src/iki_spec/iki_wasm.wasm", "server/src/iki_server/iki_wasm.wasm"):
        assert git("check-ignore", "--quiet", "--no-index", left).returncode == 0, left


def test_from_a_checkout_it_builds_iki_wasm_first(tmp_path: Path) -> None:
    wasm = "spec/src/iki_spec/iki_wasm.wasm"
    project = checkout(
        tmp_path,
        f'cd "$(dirname "$0")/.." && printf wasm > {wasm}\n'
        "mkdir -p spec/src/iki_spec/modules\n"
        f"cp {wasm} spec/src/iki_spec/modules/oligo-measurement.wasm\n"
        "printf notice > spec/src/iki_spec/modules/oligo-measurement.wasm.notices.html\n"
        "printf notice > spec/src/iki_spec/rust-standard-library.html",
    )
    (project / "src" / "iki_spec" / "iki_wasm.wasm").write_text("stale")
    for script, carried in backend().PLUGIN_MODULES.items():
        build = tmp_path / "scripts" / script
        build.write_text(
            f'#!/bin/sh\nset -eu\ncd "$(dirname "$0")/.."\nmkdir -p spec/src/iki_spec/modules\n'
            f"printf module > spec/src/iki_spec/modules/{carried}\n"
            f"printf notice > spec/src/iki_spec/modules/{carried}.notices.html\n"
        )
        build.chmod(build.stat().st_mode | stat.S_IXUSR)

    built = backend().ensure_wasm(project)

    assert built.read_text() == "wasm"
    modules = project / "src" / "iki_spec" / "modules"
    assert {p.name for p in modules.glob("*.wasm")} == {
        "oligo-measurement.wasm",
        *backend().PLUGIN_MODULES.values(),
    }


def test_a_failed_wasm_build_fails_the_package_build(tmp_path: Path) -> None:
    project = checkout(tmp_path, "exit 3")
    (project / "src" / "iki_spec" / "iki_wasm.wasm").write_text("stale")
    with pytest.raises(subprocess.CalledProcessError):
        backend().ensure_wasm(project)


def test_without_a_checkout_iki_wasm_must_be_there(tmp_path: Path) -> None:
    """A source distribution's: it carries the module, or no wheel is built from it."""
    project = tmp_path / "iki_spec-0.1.0"
    (project / "src" / "iki_spec").mkdir(parents=True)
    with pytest.raises(RuntimeError, match=r"iki-spec needs iki-wasm .* isn't there"):
        backend().ensure_wasm(project)
    (project / "src" / "iki_spec" / "iki_wasm.wasm").write_bytes(b"\0asm")
    with pytest.raises(RuntimeError, match=r"iki-spec needs oligo-measurement\.wasm"):
        backend().ensure_wasm(project)
    resources = project / "src" / "iki_spec"
    modules = resources / "modules"
    modules.mkdir()
    for carried in ("oligo-measurement.wasm", *backend().PLUGIN_MODULES.values()):
        module = modules / carried
        with pytest.raises(RuntimeError, match=rf"iki-spec needs {carried}"):
            backend().ensure_wasm(project)
        module.write_bytes(b"")
        with pytest.raises(RuntimeError, match=rf"iki-spec needs {carried}"):
            backend().ensure_wasm(project)
        module.write_bytes(b"\0asm")
        with pytest.raises(RuntimeError, match=rf"iki-spec needs {carried}.notices.html"):
            backend().ensure_wasm(project)
        (modules / f"{carried}.notices.html").write_text("notice")
    with pytest.raises(RuntimeError, match=r"iki-spec needs rust-standard-library\.html"):
        backend().ensure_wasm(project)
    (resources / "rust-standard-library.html").write_text("notice")
    assert backend().ensure_wasm(project).is_file()


def test_a_checkout_whose_plugin_module_isnt_built_builds_no_package(tmp_path: Path) -> None:
    """A checkout's script that leaves no module (one missing from the checkout, say) can't
    give a wheel without it either."""
    project = checkout(
        tmp_path,
        'cd "$(dirname "$0")/.." && printf wasm > spec/src/iki_spec/iki_wasm.wasm\n'
        "mkdir -p spec/src/iki_spec/modules\n"
        "printf wasm > spec/src/iki_spec/modules/oligo-measurement.wasm\n"
        "printf notice > spec/src/iki_spec/modules/oligo-measurement.wasm.notices.html\n"
        "printf notice > spec/src/iki_spec/rust-standard-library.html",
    )
    with pytest.raises(RuntimeError, match=r"iki-spec needs plasmid-tools\.wasm"):
        backend().ensure_wasm(project)


def test_iki_spec_carries_the_writer_sdk_from_its_checkout(tmp_path: Path) -> None:
    """The iki-writer SDK (ADR 0230), which `iki deploy build` gives plugins' writers:
    copied from the checkout's crate, or else already there."""
    project = checkout(tmp_path, "true")
    crate = tmp_path / "worker" / "crates" / "iki-writer"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "iki-writer"\n')
    (crate / "Cargo.lock").write_text("version = 4\n")
    (crate / "iki-writer.crate.sha256").write_text(f"{'0' * 64}  iki-writer-0.1.0.crate\n")
    (crate / "build-writer.sh").write_text("#!/bin/sh\n")
    (crate / "src" / "lib.rs").write_text("//! The SDK.\n")
    (crate / "target").mkdir()
    sdk = backend().ensure_writer_sdk(project)
    assert sorted(p.relative_to(sdk).as_posix() for p in sdk.rglob("*") if p.is_file()) == [
        "Cargo.lock",
        "Cargo.toml",
        "build-writer.sh",
        "iki-writer.crate.sha256",
        "src/lib.rs",
    ]
    outside = tmp_path / "sdist" / "iki_spec-0.1.0"
    (outside / "src" / "iki_spec").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="iki-writer SDK"):
        backend().ensure_writer_sdk(outside)


def test_iki_spec_carries_the_plugin_runtimes_wheel_from_its_checkout(tmp_path: Path) -> None:
    """ADR 0288: a checkout builds it with its script; a source distribution must carry
    exactly one, or no wheel of iki-spec is built from it."""
    project = checkout(tmp_path, "true")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "pyproject.toml").write_text("[project]\n")
    build = tmp_path / "scripts" / "build-plugin-runtime.sh"
    build.write_text(
        '#!/bin/sh\nset -eu\ncd "$(dirname "$0")/.."\nd=spec/src/iki_spec/plugin_runtime\n'
        'mkdir -p "$d" && rm -f "$d"/*.whl\n'
        'printf PK > "$d"/iki_plugin_runtime-1.0.0-py3-none-any.whl\n'
    )
    build.chmod(build.stat().st_mode | stat.S_IXUSR)
    carried = project / "src" / "iki_spec" / "plugin_runtime"
    carried.mkdir()
    (carried / "iki_plugin_runtime-0.9.0-py3-none-any.whl").write_text("stale")
    assert (
        backend().ensure_plugin_runtime(project).name == "iki_plugin_runtime-1.0.0-py3-none-any.whl"
    )
    build.write_text("#!/bin/sh\nexit 3\n")
    with pytest.raises(subprocess.CalledProcessError):
        backend().ensure_plugin_runtime(project)

    sdist = tmp_path / "unpacked" / "iki_spec-0.1.0"
    (sdist / "src" / "iki_spec" / "plugin_runtime").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="needs one iki-plugin-runtime wheel"):
        backend().ensure_plugin_runtime(sdist)
    wheel = (
        sdist / "src" / "iki_spec" / "plugin_runtime" / "iki_plugin_runtime-1.0.0-py3-none-any.whl"
    )
    wheel.write_bytes(b"PK")
    assert backend().ensure_plugin_runtime(sdist) == wheel
