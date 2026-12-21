"""Exercise resumable cloud stages using the live tools, real waits and short-lived tokens."""

import json
import os
import shlex
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import standby_proof
from iki_live import Token, Tools
from standby_run import PROOF_STAGES, execute, proof_stages, teardown

FAKE_CLOUD = """
import os
import sys
from pathlib import Path

verb, action, *arguments = sys.argv[1:]
token = Path(os.environ["IKI_STANDBY_TOKEN_FILE"]).read_text()
if not token.startswith("standby-fixture-"):
    sys.exit("fake cloud did not receive a refreshed test token")
work = Path(os.environ["IKI_STANDBY_REHEARSAL"])
with (work / "calls").open("a") as result:
    print(verb, action, file=result)
if action == "attach" and not (work / "repaired").exists():
    sys.exit("the server is currently unable to handle the request")
if action == "delete" and not (work / "deleted").exists():
    (work / "deleted").touch()
    sys.exit("ERROR: PERMISSION_DENIED: backupdr.backupPlanAssociations.get")
"""


@pytest.mark.parametrize("provider", ["aws", "gcloud"])
def test_run_rehearses_independent_phases_and_resumes_attach(
    provider: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failed attachment does not prevent the independent release or history proof."""
    token_script = tmp_path / "mint.py"
    token_script.write_text("import time\nprint(f'standby-fixture-{time.monotonic_ns()}')\n")
    cloud_script = tmp_path / "cloud.py"
    cloud_script.write_text(FAKE_CLOUD)
    monkeypatch.setattr(Token, "REFRESH", 0.05)
    monkeypatch.setattr(Token, "MAX_AGE", 1.0)
    token = Token(shlex.join([sys.executable, str(token_script)]), "IKI_STANDBY_TOKEN")
    cluster = os.environ.get("IKI_TEST_STANDBY_CONTEXT")
    namespace = os.environ.get("IKI_TEST_STANDBY_NAMESPACE")
    tools = Tools(
        tmp_path,
        token,
        {
            "IKI_STANDBY_TOKEN_FILE": str(token.path),
            "IKI_STANDBY_REHEARSAL": str(tmp_path),
            "KUBECONFIG": os.environ.get("KUBECONFIG", str(Path.home() / ".kube/config")),
        },
        set(),
    )

    def run(*argv: str, timeout: float) -> CompletedProcess[str]:
        if argv[0] == "kubectl":
            return tools.run(*argv, timeout=timeout)
        return tools.run(sys.executable, str(cloud_script), *argv, timeout=timeout)

    def commands(action: str) -> tuple[tuple[str, ...], ...]:
        return ((provider, action),)

    phases = {name: commands(name) for name, _ in PROOF_STAGES}
    phases["promotion-attached"] = ((provider, "prepare-release"), (provider, "attach"))
    if cluster and namespace:
        phases["promotion-attached"] += (
            (
                "kubectl",
                "--context",
                cluster,
                "-n",
                namespace,
                "rollout",
                "status",
                "deployment/recovery",
                "--timeout=20s",
            ),
        )
    stages = proof_stages(phases)
    billed: list[str] = []
    receipt = tmp_path / "proof.json"
    token.start()
    try:
        first_token = token.read()
        after = execute(stages, receipt=receipt, run=run, account=billed.append, timeout=30)
        assert after["promotion-attached"].completed == 1
        assert after["promotion-attached"].result == "AssertionError"
        assert after["history"].result == after["release"].result == "passed"
        assert token.read() != first_token
        (tmp_path / "repaired").touch()
        outcomes = execute(stages, receipt=receipt, run=run, account=billed.append, timeout=30)
        assert all(result.result == "passed" for result in outcomes.values())
        calls = (tmp_path / "calls").read_text().splitlines()
        assert calls.count(f"{provider} prepare-release") == 1
        assert calls.count(f"{provider} attach") == 2
        assert billed.count("promotion-attached") == 2
        removals = ((provider, "delete"), (provider, "inventory"))
        assert teardown(run, removals, billed.append) == [f"{provider} delete"]
        assert (tmp_path / "calls").read_text().endswith(f"{provider} inventory\n")
        assert teardown(run, removals, billed.append) == []
        assert billed[-1] == "teardown"
    finally:
        tools.stop()


@pytest.mark.parametrize("provider", ["aws", "gcp"])
def test_proof_driver_is_rehearsed_with_separate_identities(
    provider: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_script = tmp_path / "mint.py"
    token_script.write_text("import time\nprint(f'standby-fixture-{time.monotonic_ns()}')\n")
    cloud_script = tmp_path / "cloud.py"
    cloud_script.write_text(FAKE_CLOUD)
    monkeypatch.setattr(Token, "REFRESH", 0.05)
    monkeypatch.setattr(Token, "MAX_AGE", 1.0)

    class FakeTool(Tools):
        def run(
            self,
            *argv: str,
            input: str | None = None,
            check: bool = True,
            timeout: float = 600,
            cwd: Path | None = None,
        ) -> CompletedProcess[str]:
            if argv[0] == "kubectl":
                return super().run(*argv, input=input, check=check, timeout=timeout, cwd=cwd)
            return super().run(
                sys.executable,
                str(cloud_script),
                *argv,
                input=input,
                check=check,
                timeout=timeout,
                cwd=cwd,
            )

    def construct(
        _scenario: standby_proof.Scenario, identity: standby_proof.Identity, work: Path
    ) -> FakeTool:
        token = Token(identity.token_command, "IKI_STANDBY_TOKEN")
        return FakeTool(
            work,
            token,
            {
                "IKI_STANDBY_TOKEN_FILE": str(token.path),
                "IKI_STANDBY_REHEARSAL": str(tmp_path),
                "KUBECONFIG": os.environ.get("KUBECONFIG", str(Path.home() / ".kube/config")),
            },
            set(),
        )

    monkeypatch.setattr(standby_proof, "_tools", construct)
    name = "aws" if provider == "aws" else "gcloud"
    phases = {phase: [["source", name, phase]] for phase, _ in PROOF_STAGES}
    phases["promotion-attached"] = [
        ["recovery", name, "prepare-release"],
        ["recovery", name, "attach"],
    ]
    cluster = os.environ.get("IKI_TEST_STANDBY_CONTEXT")
    namespace = os.environ.get("IKI_TEST_STANDBY_NAMESPACE")
    if cluster and namespace:
        phases["promotion-attached"].append(
            [
                "recovery",
                "kubectl",
                "--context",
                cluster,
                "-n",
                namespace,
                "rollout",
                "status",
                "deployment/recovery",
                "--timeout=20s",
            ]
        )
    identity = {"token_command": shlex.join([sys.executable, str(token_script)]), "region": "test"}
    seed_access = None
    if provider == "gcp":
        phases["promotion-attached"][1] = ["recovery", "restore-gcp-seed", name, "attach"]
        seed_access = {
            "source_instance": "ikic-source",
            "clone": "ikic-source-seed",
            "restore_at": "2026-01-01T00:00:00Z",
            "backup_run": 123,
            "recovery_service_account": "restorer@recovery-project.iam.gserviceaccount.com",
        }
    scenario = tmp_path / "scenario.json"
    scenario.write_text(
        json.dumps(
            {
                "provider": provider,
                "deployment": "ikic-standby-proof",
                "source": {**identity, "project": "source-project"},
                "recovery": {**identity, "project": "recovery-project"},
                "gcp_seed_access": seed_access,
                "phases": phases,
                "teardown": [["recovery", name, "delete"], ["source", name, "inventory"]],
            }
        )
    )
    report = tmp_path / "report"

    def phase(stage: str) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "standby_proof",
                str(scenario),
                "--work",
                str(report),
                "--stage",
                stage,
                "--seconds",
                "30",
            ],
        )
        standby_proof.main()

    phase("probe")
    assert not (report / "full.json").exists()
    phase("steady")
    with pytest.raises(SystemExit, match="1"):
        phase("promotion-attached")
    phase("release")
    phase("history")
    (tmp_path / "repaired").touch()
    phase("promotion-attached")
    full = json.loads((report / "full.json").read_text())
    assert all(record["result"] == "passed" for record in full.values())
    calls = (tmp_path / "calls").read_text()
    assert calls.count(f"{name} prepare-release\n") == 1
    if provider == "gcp":
        assert calls.count("gcloud sql\n") == 2
        events = [
            json.loads(line)["action"]
            for line in (report / "seed-access.jsonl").read_text().splitlines()
        ]
        assert events == ["seed_backup_read_granted", "seed_backup_read_removed"] * 2
    assert (report / "promotion-attached-source-cost.txt").is_file()
    assert (report / "promotion-attached-recovery-cost.txt").is_file()
    with pytest.raises(SystemExit, match="remaining provider inventory"):
        phase("teardown")
    phase("teardown")
    assert (report / "teardown-recovery-cost.txt").is_file()
