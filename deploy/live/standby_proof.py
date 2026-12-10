"""Run selected phases of a recovery standby proof from the operator's private scenario."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field
from standby_run import PROOF_STAGES, execute, proof_stages, teardown

if TYPE_CHECKING:
    from iki_live import Tools

ROOT = Path(__file__).resolve().parents[2]


class Identity(BaseModel):
    token_command: str
    region: str
    role: str = ""
    project: str = ""


class Scenario(BaseModel):
    provider: Literal["aws", "gcp"]
    deployment: str = Field(pattern=r"^ikic-[a-z0-9-]+$")
    source: Identity
    recovery: Identity
    phases: dict[str, tuple[tuple[str, ...], ...]]
    teardown: tuple[tuple[str, ...], ...] = Field(min_length=1)


def _tools(scenario: Scenario, identity: Identity, work: Path) -> Tools:
    if scenario.provider == "aws":
        from aws_inventory import Aws, Settings

        return Aws(
            replace(
                Settings.from_env(),
                role_arn=identity.role,
                token_command=identity.token_command,
                workdir=work,
                name=scenario.deployment,
                region=identity.region,
            )
        )
    from test_gcp_live import Gcp
    from test_gcp_live import Settings as GoogleSettings

    return Gcp(
        replace(
            GoogleSettings.from_env(),
            project=identity.project,
            token_command=identity.token_command,
            workdir=work,
            name=scenario.deployment,
            region=identity.region,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument(
        "--stage", required=True, choices=[n for n, _ in PROOF_STAGES] + ["teardown"]
    )
    parser.add_argument("--seconds", required=True, type=int)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("The remaining stage time must be positive.")
    scenario = Scenario.model_validate_json(args.scenario.read_text())
    phases = proof_stages(scenario.phases)
    for command in (
        *(args for stage in phases for args in stage.commands),
        *scenario.teardown,
    ):
        if len(command) < 2 or command[0] not in ("source", "recovery"):
            parser.error("Prefix each phase command with its source or recovery identity.")
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    is_probe = args.stage in ("preflight", "probe")
    receipt = work / ("probes.json" if is_probe else "full.json")
    identities = {"source": scenario.source, "recovery": scenario.recovery}
    scopes = {
        scope: _tools(scenario, identity, work / scope) for scope, identity in identities.items()
    }
    prefix = f"IKI_{scenario.provider.upper()}"
    for scope, tool in scopes.items():
        identity = identities[scope]
        tool.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        tool.env.update(
            {
                f"{prefix}_NAME": scenario.deployment,
                f"{prefix}_REGION": identity.region,
                f"{prefix}_WORKDIR": str(tool.root),
                f"{prefix}_ROLE_ARN": identity.role,
                f"{prefix}_PROJECT": identity.project,
                f"{prefix}_TOKEN_COMMAND": identity.token_command,
            }
        )
        window = tool.root / f"{scenario.provider}-window.json"
        if not window.exists():
            window.write_text(json.dumps({"start": datetime.now(UTC).isoformat()}))

    def run(*operation: str, timeout: float) -> subprocess.CompletedProcess[str]:
        scope, *command = operation
        result = scopes[scope].run(*command, timeout=timeout, check=False)
        if result.returncode:
            path = work / "provider-errors.log"
            with path.open("a") as stream:
                stream.write(result.stderr)
        return result

    def account(stage: str) -> None:
        command = ("make", f"{scenario.provider}-live-cost")
        for scope, tool in scopes.items():
            result = tool.run(*command, timeout=600, cwd=ROOT)
            path = work / f"{stage}-{scope}-cost.txt"
            path.write_text(result.stdout)

    try:
        for tool in scopes.values():
            tool.token.start()
        if args.stage == "teardown":
            if failed := teardown(run, scenario.teardown, account):
                raise SystemExit(f"Check the remaining provider inventory for {', '.join(failed)}")
        else:
            names = {args.stage}
            for phase in reversed(phases):
                if phase.name in names:
                    names.update(phase.needs)
            selected = tuple(phase for phase in phases if phase.name in names)
            outcomes = execute(
                selected, receipt=receipt, run=run, account=account, timeout=args.seconds
            )
            sys.stdout.write(
                json.dumps({name: vars(outcome) for name, outcome in outcomes.items()}) + "\n"
            )
            if outcomes[args.stage].result != "passed":
                raise SystemExit(1)
    finally:
        for tool in scopes.values():
            tool.stop()


if __name__ == "__main__":
    main()
