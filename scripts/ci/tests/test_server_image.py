"""The PR gate builds the server image on both native release platforms."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"


def test_amd64_producer_verifies_the_export_before_uploading_it() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "build-server-wasm.yml").read_text())
    job = workflow["jobs"]["build"]
    assert job["runs-on"] == "ubuntu-24.04"
    steps = job["steps"]
    export = next(s for s in steps if s.get("uses", "").startswith("docker/build-push-action@"))
    verify = next(
        s
        for s in steps
        if shlex.split(s.get("run", ""))
        == ["scripts/verify-server-wasm.sh", "$RUNNER_TEMP/server-wasm"]
    )
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(export) < steps.index(verify) < steps.index(upload)
    assert {"if", "continue-on-error"}.isdisjoint(verify)
    assert export["with"]["target"] == "server-wasm-artifacts"
    assert export["with"]["platforms"] == "linux/amd64"
    assert export["with"]["outputs"] == "type=local,dest=" + upload["with"]["path"]
    assert upload["with"]["path"] == "${{ runner.temp }}/server-wasm"
    assert job["outputs"]["artifact-id"] == "${{ steps." + upload["id"] + ".outputs.artifact-id }}"
    events = workflow.get("on", workflow.get(True))
    assert events["workflow_call"]["inputs"]["artifact-prefix"]["default"] == "server-wasm"
    assert upload["with"]["name"] == "${{ inputs.artifact-prefix }}-${{ github.run_attempt }}"
    output = events["workflow_call"]["outputs"]["artifact-id"]
    assert output["value"] == "${{ jobs.build.outputs.artifact-id }}"


def test_installer_drills_use_the_native_amd64_wasm_export() -> None:
    workflow = yaml.safe_load((WORKFLOWS / "installer-vm.yml").read_text())
    jobs = workflow["jobs"]
    assert jobs["server-wasm"]["uses"] == "./.github/workflows/build-server-wasm.yml"
    # Nightly also calls the laptop drill, which uses the default artifact prefix.
    assert jobs["server-wasm"]["with"]["artifact-prefix"] == "installer-server-wasm"
    job = jobs["test"]
    assert job["needs"] == "server-wasm"
    steps = job["steps"]
    download = next(s for s in steps if s.get("uses", "").startswith("actions/download-artifact@"))
    assert download["with"]["artifact-ids"] == "${{ needs.server-wasm.outputs.artifact-id }}"
    (drill,) = (s for s in steps if "test-installer-vm.sh" in s.get("run", ""))
    assert drill["run"] == "bash scripts/ci/test-installer-vm.sh"
    assert "if" not in drill
    assert steps.index(download) < steps.index(drill)
    assert drill["env"]["IKI_SERVER_WASM"] == download["with"]["path"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["strategy"]["matrix"] == {
        "scenario": ["server", "personal", "external-17", "external-18", "move"]
    }
    tools = next(step for step in steps if "cloud-image-utils" in step.get("run", ""))
    assert "if" not in tools
    assert "qemu-system-x86" in tools["run"]
    assert steps.index(tools) < steps.index(drill)


@pytest.mark.parametrize("guest", ["guest", "external"])
def test_overlap_imports_the_packaged_installer(guest: str, tmp_path: Path) -> None:
    script = (ROOT / f"scripts/ci/installer-vm-{guest}.sh").read_text()
    before, _ = script.split("python3 -B ../installer_vm_check.py overlap", 1)
    command = next(line for line in before.splitlines() if line.endswith(" ../deploy/installer"))
    package = tmp_path / "installed"
    package.mkdir()
    (tmp_path / "deploy").mkdir()
    other = tmp_path / "upgrade"
    other.mkdir()
    subprocess.run(  # noqa: S603 - run the guest's package link in the fixture
        ["bash", "-ec", command],  # noqa: S607
        cwd=package if guest == "guest" else other,
        env={**os.environ, "installed": str(package)},
        check=True,
    )
    assert (tmp_path / "deploy/installer").samefile(package)


@pytest.mark.parametrize(
    ("guest", "prepared", "check"),
    [
        ("guest", "chmod 600 ../fixture.key", "strace -f"),
        ("personal", 'cd "$name"', "python3 -IB preflight.py"),
        ("external", "chmod 600 /root/drill/tls.key", "python3 -IB install.py install"),
    ],
)
def test_guest_checks_443_after_setup(guest: str, prepared: str, check: str) -> None:
    driver = (ROOT / "scripts/ci/test-installer-vm.sh").read_text()
    assert '"ports.sh": root_path / "scripts/ci/installer-vm-ports.sh"' in driver
    assert "ss -K" not in driver
    script = (ROOT / f"scripts/ci/installer-vm-{guest}.sh").read_text()
    assert script.index(prepared) < script.index("bash ../ports.sh") < script.index(check)


@pytest.mark.parametrize("status", ["free", "taken", "unknown"])
def test_port_check_stops_the_drill_and_names_the_listener(status: str) -> None:
    script = ROOT / "scripts/ci/installer-vm-ports.sh"
    run = subprocess.run(  # noqa: S603 - run the drill with a stand-in for ss
        [  # noqa: S607
            "bash",
            "-ec",
            """
ss() {
  [[ "$*" == "-Hltpn sport = :443" ]] || exit 3
  case "$status" in
    free) return 0 ;;
    taken) echo 'LISTEN 0 128 127.0.0.2:443 *:* users:(("fixture",pid=42,fd=6))' ;;
    unknown) return 2 ;;
  esac
}
source "$1"
echo preflight
""",
            "guest",
            script,
        ],
        env={**os.environ, "status": status},
        capture_output=True,
        text=True,
        check=False,
    )
    if status == "free":
        assert run.returncode == 0
        assert run.stdout.strip() == "preflight"
    else:
        assert run.returncode == 1
        assert not run.stdout
        assert "Installer drill" in run.stderr and "TCP 443" in run.stderr
        if status == "taken":
            assert "127.0.0.2:443" in run.stderr and "fixture" in run.stderr


@pytest.mark.parametrize("scenario", ["server", "personal", "external-17", "move-source"])
def test_only_the_server_drill_exercises_ubuntu_automatic_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    script = (ROOT / "scripts/ci/test-installer-vm.sh").read_text()
    writer = script.split('with Path("user-data").open("w") as config:\n', 1)[1]
    writer = writer.split('\nPath("meta-data")', 1)[0]
    source = tmp_path / "guest.sh"
    source.write_text("echo drill\n")
    monkeypatch.chdir(tmp_path)
    code = 'with Path("user-data").open("w") as config:\n' + writer
    exec(code, {"Path": Path, "base64": __import__("base64"),  # noqa: S102 - the drill's own
                "scenario": scenario,
                "files": {"guest.sh": source}, "command": "[bash, guest.sh]"})  # fmt: skip
    config = yaml.safe_load((tmp_path / "user-data").read_text())
    if scenario == "server":
        assert "bootcmd" not in config
    else:
        [mask] = config["bootcmd"]
        assert mask[:3] == ["systemctl", "mask", "--now"]
        assert {"apt-daily-upgrade.timer", "apt-daily.timer", "unattended-upgrades.service"} <= set(
            mask
        )
    assert config["write_files"][0]["path"].endswith("/iki-installer-drill/guest.sh")
    assert config["runcmd"] == [["bash", "guest.sh"]]


@pytest.mark.parametrize(
    ("job_name", "platform"),
    [("server-image", "linux/amd64"), ("server-image-arm64", "linux/arm64")],
)
def test_server_gate_builds_and_runs_the_final_image(job_name: str, platform: str) -> None:
    ci = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
    release = yaml.safe_load((WORKFLOWS / "publish.yml").read_text())
    matrix = release["jobs"]["build"]["strategy"]["matrix"]["include"]
    server = next(row for row in matrix if row.get("image") == "iki-server")
    native = next(row for row in matrix if row.get("platform") == platform)

    job = ci["jobs"][job_name]
    assert job["runs-on"] == native["runner"]
    assert job["permissions"] == {"contents": "read"}
    assert set(job["needs"]) == {"changes", "server-wasm"}
    server_input = "needs.changes.outputs.server_image == 'true'"
    code_or_server_input = f"needs.changes.outputs.code == 'true' || {server_input}"
    if platform == "linux/arm64":
        assert job["if"] == (
            f"{server_input} && "
            "(github.event_name == 'pull_request' || github.event_name == 'merge_group')"
        )
    else:
        assert job["if"] == code_or_server_input
    # PyYAML reads an unquoted `on` key as True. Neither event is filtered by path.
    events = ci.get("on", ci.get(True))
    for event in ("pull_request", "merge_group"):
        assert {"paths", "paths-ignore"}.isdisjoint(events[event] or {})
    producer = ci["jobs"]["server-wasm"]
    assert producer["if"] == code_or_server_input
    assert producer["uses"] == "./.github/workflows/build-server-wasm.yml"
    assert {job_name, "server-wasm"} <= set(ci["jobs"]["ci-ok"]["needs"])
    assert (
        ci["jobs"]["changes"]["outputs"]["server_image"] == "${{ steps.diff.outputs.server_image }}"
    )

    downloader = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert downloader["with"] == {
        "artifact-ids": "${{ needs.server-wasm.outputs.artifact-id }}",
        "path": "${{ runner.temp }}/server-wasm",
    }
    commands = [shlex.split(step.get("run", "")) for step in job["steps"]]
    build = next(parts for parts in commands if parts[:3] == ["docker", "buildx", "build"])
    assert build[build.index("--file") + 1] == server["file"]
    assert build[build.index("--platform") + 1] == platform
    assert build[-1] == server["context"]
    assert "--load" in build and "--target" not in build and "--push" not in build
    artifact = "$RUNNER_TEMP/server-wasm"
    assert build[build.index("--build-context") + 1] == f"server-wasm-artifacts={artifact}"
    verifier = ["scripts/verify-server-wasm.sh", artifact]
    verify_at = commands.index(verifier)
    assert job["steps"].index(downloader) < verify_at < commands.index(build)
    assert {"if", "continue-on-error"}.isdisjoint(job["steps"][verify_at])

    tag = build[build.index("--tag") + 1]
    smoke = ["scripts/ci/smoke-server-image.sh", tag, platform, artifact]
    assert commands.index(build) < commands.index(smoke)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed Git command
        ["git", "-C", str(repo), *args],  # noqa: S607 - Git on PATH
        text=True,
        check=True,
        capture_output=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "user.email", "ci@example.com")
    _git(tmp_path, "config", "user.name", "CI")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "Base")
    return tmp_path


def _commit(repo: Path, path: str) -> str:
    dest = repo / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("Changed by the CI test.", encoding="utf-8")
    _git(repo, "add", "--", path)
    _git(repo, "commit", "--quiet", "-m", f"Change {path}")
    return _git(repo, "rev-parse", "HEAD")


def _classify(repo: Path, base: str, head: str, event: str = "pull_request") -> dict[str, str]:
    command = ROOT / "scripts" / "ci" / "changes.sh"
    output = subprocess.run(  # noqa: S603 - the repository's own script
        [str(command)],
        cwd=repo,
        env={**os.environ, "BASE": base, "HEAD": head, "EVENT": event, "GITHUB_OUTPUT": os.devnull},
        text=True,
        check=True,
        capture_output=True,
    ).stdout
    return dict(line.split("=", 1) for line in output.splitlines())


@pytest.mark.parametrize(
    ("path", "code", "server_image"),
    [
        ("server/Dockerfile", "true", "true"),
        ("server/README.md", "false", "true"),
        ("cli/README.md", "false", "true"),
        ("spec/backend/build.py", "true", "true"),
        ("codegen/README.md", "false", "true"),
        ("sdk/python/README.md", "false", "true"),
        ("server/src/iki_server/web/navigation.json", "true", "true"),
        ("web/app/package.json", "true", "true"),
        ("worker/.cargo/config.toml", "true", "true"),
        ("worker/crates/iki-wasm/README.md", "false", "true"),
        ("uv.lock", "true", "true"),
        ("pnpm-lock.yaml", "true", "true"),
        (".dockerignore", "true", "true"),
        ("scripts/verify-server-wasm.sh", "true", "true"),
        ("scripts/ci/smoke-server-image.sh", "true", "true"),
        ("examples/plugins/assays/README.md", "true", "true"),
        ("plugins/plasmid/data/dna-annotation.wasm.sha256", "true", "true"),
        (".github/workflows/build-server-wasm.yml", "true", "true"),
        ("server-build.toml", "true", "true"),
        ("SERVER-PACKAGE.md", "false", "true"),
        ("new-build-assets/entrypoint.sh", "true", "true"),
        ("new-package/README.md", "false", "true"),
        ("docs/guide.md", "false", "false"),
        (".agents/skills/iki-install/SKILL.md", "true", "true"),
        ("README.md", "false", "false"),
        ("deploy/dev/sso.py", "true", "false"),
    ],
)
def test_server_inputs_trigger_image_jobs(
    repo: Path, path: str, code: str, server_image: str
) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, path)
    result = _classify(repo, base, head)
    assert result["code"] == code
    assert result["server_image"] == server_image


def test_moving_an_input_out_of_the_build_context_triggers_the_arm_gate(repo: Path) -> None:
    base = _commit(repo, "server/README.md")
    _git(repo, "mv", "server/README.md", "README.md")
    _git(repo, "commit", "--quiet", "-m", "Move the server README")
    head = _git(repo, "rev-parse", "HEAD")
    assert _classify(repo, base, head, "merge_group") == {
        "code": "false",
        "server_image": "true",
        "migrations": "false",
    }


def test_an_unknown_base_runs_both_job_groups(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    assert _classify(repo, "0000000", head) == {
        "code": "true",
        "server_image": "true",
        "migrations": "true",
    }


@pytest.mark.parametrize(
    ("path", "migrations"),
    [
        ("web/app/src/App.tsx", "false"),
        ("docs/guide.md", "false"),
        (".agents/skills/iki-install/SKILL.md", "false"),
        ("plugins/dna/migrations/0012_test.py", "true"),
        ("plugins/dna/plugin.yaml", "true"),
        ("deploy/dev/fixtures/plugins/worker_execution/plugin.yaml", "true"),
        ("server/src/iki_plugin_iki__core/migrations/0001_initial.py", "true"),
        ("server/src/iki_server/plugins/build.py", "true"),
        ("spec/src/iki_spec/core/party.yaml", "true"),
        ("codegen/src/iki_codegen/models.py", "true"),
        ("uv.lock", "true"),
        (".github/workflows/ci.yml", "true"),
    ],
)
def test_migration_inputs(repo: Path, path: str, migrations: str) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    head = _commit(repo, path)
    assert _classify(repo, base, head)["migrations"] == migrations


def test_server_drill_reports_failed_checks_and_keeps_the_exit_code(tmp_path: Path) -> None:
    guest = (ROOT / "scripts/ci/installer-vm-guest.sh").read_text()
    section = guest[guest.index("options=(") : guest.index("# apt-config")]
    package = tmp_path / "package"
    package.mkdir()
    run = subprocess.run(  # noqa: S603 - the packaged preflight is stubbed
        [  # noqa: S607
            "bash",
            "-euc",
            """name=fixture
runuser() {
  echo '{"checks":[{"id":"ports","passed":false,"detail":"Free TCP 443."}]}'
  return 7
}
"""
            + section,
        ],
        cwd=package,
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == 7
    assert "FAIL ports: Free TCP 443." in run.stderr


@pytest.mark.parametrize("status", [0, 7])
def test_guest_failure_diagnostics_are_bounded_and_preserve_status(status: int) -> None:
    script = ROOT / "scripts/ci/installer-vm-finish.sh"
    run = subprocess.run(  # noqa: S603 - all guest commands are shell fixtures
        [  # noqa: S607
            "bash",
            "-euc",
            """
k3s() { return 1; }
timeout() {
  [[ "$1 $2 $3 $4" == "-k 2s 15s k3s" ]] || return 125
  case "$*" in
    *" logs "*) echo "OperationalError: private data"; return 124 ;;
    *" -n iki "*) echo "DeadlineExceeded"; return 124 ;;
  esac
  for i in {1..100}; do echo "fixture $i"; done
  return 124
}
sync() { :; }
systemctl() { echo "$*"; }
source "$1"
exit "$2"
""",
            "guest",
            script,
            str(status),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == status
    assert run.stdout.endswith(f"IKI_INSTALLER_DRILL_RC={status}\npoweroff --force --force\n")
    if status:
        assert run.stdout.count("fixture ") == 90
        assert "fixture 100" in run.stdout
        assert "DeadlineExceeded" in run.stdout
        assert run.stdout.count("OperationalError") == 2
        assert "private data" not in run.stdout + run.stderr
    else:
        assert "fixture" not in run.stdout


@pytest.mark.parametrize(
    ("kvm", "failure", "rc"), [(False, "", 2), (True, "", 0), (True, "personal", 1)]
)
def test_arm_guests_require_kvm_and_share_one_build(
    tmp_path: Path, kvm: bool, failure: str, rc: int
) -> None:
    script = ROOT / "scripts/ci/test-installer-vm.sh"
    run = subprocess.run(  # noqa: S603 - stand-ins for KVM, the build and guest launches
        [  # noqa: S607
            "bash",
            "-c",
            """
uname() { echo aarch64; }
python3() {
  if [[ "$*" == *"/dev/kvm"* ]]; then [[ "$kvm" == yes ]]; else command python3 "$@"; fi
}
bash() {
  if [[ $1 == scripts/ci/installer-drill-inputs.sh ]]; then
    [[ $3 == arm64 ]] || exit 9
    echo "$2" >> "$fixture/builds"
    return
  fi
  [[ $1 == scripts/ci/test-installer-vm.sh ]] || exit 10
  [[ $IKI_INSTALLER_DRILL_INPUTS == "$(cat "$fixture/builds")" ]] || exit 11
  grep -q "^mirror-$IKI_INSTALLER_DRILL_SCENARIOS " "$IKI_INSTALLER_DRILL_INPUTS/ports" || exit 13
  # No guest can finish until all four have started.
  touch "$fixture/$IKI_INSTALLER_DRILL_SCENARIOS"
  for _ in {1..200}; do
    if [[ -f $fixture/personal && -f $fixture/server &&
          -f $fixture/external-17 && -f $fixture/external-18 ]]; then
      [[ $IKI_INSTALLER_DRILL_SCENARIOS != "$failure" ]] || exit 7
      return
    fi
    sleep 0.01
  done
  exit 12
}
source "$0" --parallel
""",
            script,
        ],
        env={
            **os.environ,
            "fixture": str(tmp_path),
            "failure": failure,
            "kvm": "yes" if kvm else "no",
        },
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert run.returncode == rc, run.stdout + run.stderr
    if not kvm:
        assert "needs working KVM" in run.stderr
        assert not (tmp_path / "builds").exists()
        return
    assert len((tmp_path / "builds").read_text().splitlines()) == 1
    for guest in ("server", "personal", "external-17", "external-18"):
        assert f"Installer guest {guest} RC={7 if failure == guest else 0}" in run.stdout
