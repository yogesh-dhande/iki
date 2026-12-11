"""A second fetch leaves the vendored files a running writer build is reading."""

import os
import selectors
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BUILDER = ROOT / "worker/crates/iki-writer/build-writer.sh"

CARGO = """
import os
import sys
from pathlib import Path

command, *args = sys.argv[1:]
if command == "vendor":
    serde = Path(args[-1]) / "serde-1.0.0"
    serde.mkdir()
    (serde / "Cargo.toml").write_text('[package]\\nname = "serde"\\n')
elif command in {"metadata", "build"}:
    config = next(arg for arg in args if arg.startswith("source.iki-writer-crates.directory="))
    vendor = Path(config.split('"')[1])
    os.chdir(vendor / "serde-1.0.0")
    if command == "build":
        if sys.argv[0].endswith("first.py"):
            print("reading the shared cache", flush=True)
            assert sys.stdin.readline() == "continue\\n"
        target = Path(args[args.index("--target-dir") + 1]) / "wasm32-unknown-unknown/release"
        target.mkdir(parents=True)
        # Cargo can keep a descriptor for a package and open its other files relative to it.
        (target / "writer.wasm").write_bytes(Path("Cargo.toml").read_bytes())
    else:
        assert Path("Cargo.toml").is_file()
else:
    raise AssertionError(command)
"""


def test_two_writer_builds_can_fetch_into_the_same_cargo_home(tmp_path: Path) -> None:
    crate = tmp_path / "writer"
    crate.mkdir()
    (crate / "Cargo.toml").write_text('[package]\nname = "writer"\n')
    (crate / "Cargo.lock").write_text('[[package]]\nname = "serde"\nversion = "1.0.0"\n')
    first_cargo = tmp_path / "first.py"
    second_cargo = tmp_path / "second.py"
    for script in (first_cargo, second_cargo):
        script.write_text(CARGO)
    command = [
        "sh",
        "-ec",
        '"$1" fetch "$2"; exec "$1" build "$2" "$3"',
        "writer-test",
        str(BUILDER),
        str(crate),
    ]
    env = {**os.environ, "CARGO_HOME": str(tmp_path / "cache")}
    env.pop("IKI_WRITER_TARGET_DIR", None)
    env.pop("IKI_CARGO_MIRROR", None)
    first_wasm = tmp_path / "first.wasm"
    second_wasm = tmp_path / "second.wasm"
    with subprocess.Popen(  # noqa: S603 - Iki's own build script and the test's Cargo
        [*command, str(first_wasm)],
        env={**env, "CARGO": f"{sys.executable} {first_cargo}"},
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    ) as first:
        assert first.stdout is not None and first.stdin is not None
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(first.stdout, selectors.EVENT_READ)
                assert ready.select(timeout=30), "The first build never reached Cargo"
                assert first.stdout.readline() == "reading the shared cache\n"
            second = subprocess.run(  # noqa: S603 - same command with another Cargo process
                [*command, str(second_wasm)],
                env={**env, "CARGO": f"{sys.executable} {second_cargo}"},
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            assert second.returncode == 0, second.stdout + second.stderr
            first.stdin.write("continue\n")
            first.stdin.flush()
            output, _ = first.communicate(timeout=30)
            assert first.returncode == 0, output
        finally:
            if first.poll() is None:
                first.kill()
    assert first_wasm.read_bytes() == second_wasm.read_bytes()
