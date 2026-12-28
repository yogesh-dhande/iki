"""Keep the PR jobs, post-merge suites, and required result in sync."""

import json
import os
import re
import runpy
import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from this_thread import replace_sleep

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
PUBLISH_RETRY = Path(__file__).resolve().parents[1] / "retry-sigstore.py"

CODE_CHECK = "needs.changes.outputs.code == 'true'"
SERVER_INPUTS = "needs.changes.outputs.server_image == 'true'"
MAIN_PUSH = "github.event_name == 'push' && github.ref == 'refs/heads/main'"

# Match the actual job conditions as well as their IDs. Changing the approved
# jobs or their filters requires changing this contract.
LIGHT_JOB_CONDITIONS = {
    "changes": None,
    "docs": "needs.changes.outputs.code == 'false'",
    "workflows": CODE_CHECK,
    "python-checks": CODE_CHECK,
    "contracts": CODE_CHECK,
    "lab-python": CODE_CHECK,
    "web": CODE_CHECK,
    "rust": CODE_CHECK,
    "worker-macos-keys": CODE_CHECK,
    "collector-windows": CODE_CHECK,
    "server-wasm": f"{CODE_CHECK} || {SERVER_INPUTS}",
    "server-image": f"{CODE_CHECK} || {SERVER_INPUTS}",
    "server-image-arm64": (
        f"{SERVER_INPUTS} && "
        "(github.event_name == 'pull_request' || github.event_name == 'merge_group')"
    ),
    "worker-image": CODE_CHECK,
    "plugin-images": CODE_CHECK,
    "dependencies": CODE_CHECK,
    "infrastructure": CODE_CHECK,
    "dependency-review": (
        f"{CODE_CHECK} && (github.event_name == 'pull_request' || "
        "(github.event_name == 'push' && "
        "github.event.before != '0000000000000000000000000000000000000000'))"
    ),
    "ci-ok": "always()",
}


def definition(path: Path) -> dict[str, Any]:
    # BaseLoader preserves the key "on", which YAML 1.1 treats as a boolean.
    data = yaml.load(path.read_text(), Loader=yaml.BaseLoader)  # noqa: S506
    assert isinstance(data, dict)
    return data


def workflow(name: str) -> dict[str, Any]:
    return definition(WORKFLOWS / name)


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.0.0-dryrun.42", "next"),
        ("1.2.3-rc.1", "next"),
        ("1.2.3", "latest"),
        ("1.2.3+build-7", "latest"),
    ],
)
def test_release_npm_dist_tag(tmp_path: Path, version: str, expected: str) -> None:
    jobs = workflow("release.yml")["jobs"]
    steps = jobs["version"]["steps"]
    (select,) = [step for step in steps if step.get("name") == "Select the npm dist-tag"]
    assert "if" not in select
    assert select["env"]["VERSION"] == "${{ steps.v.outputs.version }}"
    assert jobs["version"]["outputs"]["npm_tag"] == "${{ steps.npm-tag.outputs.tag }}"
    output = tmp_path / "output"
    subprocess.run(  # noqa: S603 - run only the workflow's tag selection
        ["/bin/bash", "-eu", "-c", select["run"]],
        env={"VERSION": version, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    assert output.read_text().strip() == f"tag={expected}"
    (dry_run,) = [s for s in jobs["npm"]["steps"] if "npm publish" in s.get("run", "")]
    (publish,) = [s for s in jobs["publish-npm"]["steps"] if "npm publish" in s.get("run", "")]
    assert "--dry-run" in dry_run["run"] and "--dry-run" not in publish["run"]
    for step in (dry_run, publish):
        assert '--tag "$NPM_TAG"' in step["run"]
        assert step["env"]["NPM_TAG"] == "${{ needs.version.outputs.npm_tag }}"


#: What runs a project's own build or test code, or its dependencies'.
BUILD_OR_TEST = re.compile(
    r"\b(?:pnpm (?:install|build|test|run|exec)|npm (?:install|ci|run|test|pack)|npx |yarn |"
    r"cargo (?:build|test|run)|vitest|vite build|uv (?:build|run|sync)|pytest|make )"
)


@pytest.mark.parametrize("name", ["release.yml", "publish.yml"])
def test_jobs_that_can_sign_or_publish_run_no_build_or_test_code(name: str) -> None:
    """A job holding the workflow's identity (id-token) signs, attests and publishes what
    jobs without one built and checked: no dependency's build or test code runs beside
    the identity."""
    allowed = {
        # The release manifest's own small dependency group, and nothing else.
        ("release.yml", "sign-release-manifest"): {"uv run"},
    }
    found = {}
    for job_name, job in workflow(name)["jobs"].items():
        if (job.get("permissions") or {}).get("id-token") != "write":
            continue
        runs = " ".join(step.get("run", "") for step in job.get("steps") or [])
        found[job_name] = {m[0].strip() for m in BUILD_OR_TEST.finditer(runs)}
    assert {k: v for k, v in found.items() if v - allowed.get((name, k), set())} == {}
    assert found, "no job signs"


def test_publishing_to_each_registry_waits_for_its_tag_only_environment() -> None:
    """npm, PyPI and crates.io each trust release.yml in one environment, which only v*
    tags deploy to: an edited workflow dispatched from a branch can't publish."""
    jobs = workflow("release.yml")["jobs"]
    publishing = {
        "publish-npm": ("npm", "npm publish"),
        "publish-python": ("pypi", "pypa/gh-action-pypi-publish@"),
        "publish-cli": ("pypi", "pypa/gh-action-pypi-publish@"),
        "publish-plugin-runtime": ("pypi", "pypa/gh-action-pypi-publish@"),
        "publish-iki-writer": ("crates-io", "rust-lang/crates-io-auth-action@"),
    }
    for name, (environment, publishes) in publishing.items():
        job = jobs[name]
        assert job["environment"] == environment, name
        assert any(
            "failure()" in step.get("if", "")
            and "trusted publisher" in step.get("run", "")
            and f"environment {environment}" in step["run"]
            for step in job["steps"]
        ), name
        assert job["if"] == "github.event_name == 'push' && needs.version.outputs.publish == 'true'"
        assert any(
            publishes in step.get("run", "") or step.get("uses", "").startswith(publishes)
            for step in job["steps"]
        ), name
    # Only those jobs publish: no other job names a registry's publishing.
    for name, job in jobs.items():
        if name in publishing:
            continue
        for step in job.get("steps") or []:
            text = step.get("run", "") + step.get("uses", "")
            assert "npm publish --ignore-scripts --access" not in text, name
            assert "crates-io-auth-action" not in text and "gh-action-pypi-publish" not in text
    # The npm job, whose dependencies' code runs, holds no identity; the job that
    # publishes its tarball holds nothing else.
    assert jobs["npm"]["permissions"] == {"contents": "read"}
    assert jobs["publish-npm"]["permissions"] == {"id-token": "write"}
    assert not any("actions/checkout@" in s.get("uses", "") for s in jobs["publish-npm"]["steps"])
    assert jobs["iki-writer"]["permissions"] == {"contents": "read"}


def test_package_release_plan(tmp_path: Path) -> None:
    release = workflow("release.yml")
    assert set(release["on"]) == {"push", "workflow_dispatch"}
    assert release["on"]["push"] == {"tags": ["v*.*.*"]}
    jobs = release["jobs"]
    (preflight,) = [
        step
        for step in jobs["version"]["steps"]
        if "require-publish-environments.sh" in step.get("run", "")
    ]
    assert preflight["if"] == "steps.v.outputs.publish == 'true'"
    assert jobs["version"]["permissions"]["actions"] == "read"
    assert jobs["python-wheels"]["permissions"] == {"contents": "read"}
    assert "iki-wasm" in jobs["python-wheels"]["needs"]
    assert any("pack-python.sh" in step.get("run", "") for step in jobs["python-wheels"]["steps"])
    npm = jobs["npm"]["strategy"]["matrix"]["package"]
    assert jobs["publish-npm"]["strategy"]["matrix"]["package"] == npm
    assert set(npm) == {"component", "science", "ui", "sdk"}
    assert any("check-sdk-pack.sh" in s.get("run", "") for s in jobs["npm"]["steps"])
    assert "python-wheels" in jobs["publish-npm"]["needs"]
    assert "python-wheels" in jobs["publish-python"]["needs"]
    assert "publish-python" in jobs["publish-cli"]["needs"]
    assert {"publish-cli", "publish-npm", "publish-plugin-runtime", "publish-iki-writer"} <= set(
        jobs["github-release"]["needs"]
    )
    plan = {
        json.loads((WORKFLOWS.parents[1] / "web/packages" / package / "package.json").read_bytes())[
            "name"
        ]: jobs["publish-npm"]["environment"]
        for package in npm
    }
    python = {"ikisci", "iki-spec", "iki-server", "iki-codegen", "iki-cli"}
    for job_name in ("publish-python", "publish-cli"):
        job = jobs[job_name]
        assert job["permissions"] == {"id-token": "write"}
        assert not any("checkout@" in step.get("uses", "") for step in job["steps"])
        assert job["steps"][0]["with"]["name"] == "python-wheels"
        upload = next(step for step in job["steps"] if step.get("id") == "upload")
        assert upload["with"] == {"packages-dir": "dist/"}
        projects = job.get("strategy", {}).get("matrix", {}).get("project", [job["env"]["PROJECT"]])
        for project in projects:
            # Run only the artifact selector. Each publisher receives exactly its own file.
            folder = tmp_path / project
            wheels = folder / "wheels"
            wheels.mkdir(parents=True)
            for name in python:
                (wheels / f"{name.replace('-', '_')}-1.2.3-py3-none-any.whl").write_text(name)
            subprocess.run(  # noqa: S603 - local wheel selection in an empty directory
                ["/bin/bash", "-eu", "-c", job["steps"][1]["run"]],
                env={"PROJECT": project},
                cwd=folder,
                check=True,
            )
            (selected,) = (folder / "dist").iterdir()
            assert selected.read_text() == project
            plan[project] = job["environment"]
    assert plan == {
        **dict.fromkeys(
            ("@ikisci/component", "@ikisci/science", "@ikisci/ui", "@ikisci/sdk"), "npm"
        ),
        **dict.fromkeys(python, "pypi"),
    }


@pytest.mark.parametrize(
    ("event", "ref_type", "tag", "deleted", "publish"),
    [
        ("push", "tag", True, False, True),
        ("push", "branch", True, False, False),
        ("pull_request", "tag", True, False, False),
        ("workflow_dispatch", "branch", True, False, False),
        ("workflow_dispatch", "tag", True, False, False),
        ("push", "tag", False, False, False),
        ("push", "tag", True, True, False),
    ],
)
def test_only_a_release_tag_push_publishes(
    tmp_path: Path, event: str, ref_type: str, tag: bool, deleted: bool, publish: bool
) -> None:
    root = WORKFLOWS.parents[1]
    version = definition(root / "deploy/helm/iki/Chart.yaml")["version"]
    job = workflow("release.yml")["jobs"]["version"]
    step = next(s for s in job["steps"] if s.get("id") == "v")
    assert job["outputs"]["publish"] == "${{ steps.v.outputs.publish }}"
    assert step["env"]["EVENT"] == "${{ github.event_name }}"
    assert step["env"]["REF_TYPE"] == "${{ github.ref_type }}"
    assert step["env"]["REF_NAME"] == "${{ github.ref_name }}"
    assert step["env"]["DELETED"] == "${{ github.event.deleted }}"
    output = tmp_path / "out"
    subprocess.run(  # noqa: S603 - run version selection with simulated GitHub refs
        ["/bin/bash", "-eu", "-c", step["run"]],
        cwd=root,
        check=True,
        env={
            "GITHUB_OUTPUT": str(output),
            "EVENT": event,
            "REF_TYPE": ref_type,
            "REF_NAME": ("v" if tag else "") + version,
            "DELETED": str(deleted).lower(),
            "INSTALLER_DRY_RUN": "false",
            "RUN": "93",
        },
    )
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert values["publish"] == str(publish).lower()
    assert values["version"] == (version if publish else "0.0.0-dryrun.93")


@pytest.mark.parametrize("policy", ["tag", "missing", "open", "branch", "extra", "other"])
def test_publish_environment_must_exist_and_only_allow_release_tags(
    tmp_path: Path, policy: str
) -> None:
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/bash
set -eu
[[ "$1" == api ]]
case "$2" in
  */deployment-branch-policies) echo "$RULES" ;;
  *) [[ -n "$ENVIRONMENT" ]] && echo "$ENVIRONMENT" ;;
esac
""")
    gh.chmod(0o755)
    rules = [
        {
            "type": "branch" if policy == "branch" else "tag",
            "name": "*" if policy == "other" else "v*",
        }
    ]
    environment = {
        "deployment_branch_policy": {
            "custom_branch_policies": policy != "open",
            "protected_branches": False,
        }
    }
    result = subprocess.run(  # noqa: S603 - the environment probe uses a local GitHub fixture
        [str(WORKFLOWS.parents[1] / "scripts/ci/require-publish-environments.sh"), "example/iki"],
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "ENVIRONMENT": "" if policy == "missing" else json.dumps(environment),
            "RULES": json.dumps(
                {"branch_policies": rules, "total_count": 2 if policy == "extra" else 1}
            ),
        },
        text=True,
        capture_output=True,
    )
    if policy == "tag":
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0 and "npm environment" in result.stderr


def test_release_sets_up_uv_before_building_the_runtime() -> None:
    # The science package's pnpm build runs build-wasm.sh, which also builds the wheel.
    release = workflow("release.yml")
    assert re.fullmatch(r"\d+\.\d+\.\d+", release["env"]["UV_VERSION"])
    jobs = release["jobs"]
    assert "science" in jobs["npm"]["strategy"]["matrix"]["package"]
    for job, command in (
        ("npm", "pnpm build"),
        ("plugin-runtime", "scripts/build-plugin-runtime.sh"),
    ):
        steps = jobs[job]["steps"]
        build = next(i for i, step in enumerate(steps) if command in step.get("run", ""))
        (setup,) = [s for s in steps[:build] if s.get("uses", "").startswith("astral-sh/setup-uv@")]
        assert re.fullmatch(r"astral-sh/setup-uv@[a-f0-9]{40}", setup["uses"])
        assert setup["with"]["version"] == "${{ env.UV_VERSION }}"
        if "if" in setup:
            assert job == "npm" and setup["if"] == "matrix.package == 'science'"


def test_image_publish_wraps_cosign_and_attestation_verification() -> None:
    commands = [
        line.strip()
        for job in workflow("publish.yml")["jobs"].values()
        for step in job.get("steps", [])
        for line in step.get("run", "").splitlines()
    ]
    wrapper = "scripts/ci/retry-sigstore.py"
    assert f'{wrapper} sign-image "$REF" "$IDENTITY"' in commands
    sigstore_calls = [
        command
        for command in commands
        if re.search(r"\b(?:cosign\s+[\w-]+|gh\s+attestation\s+verify)\b", command)
    ]
    assert any(command.startswith(f"{wrapper} cosign verify ") for command in sigstore_calls)
    assert (
        sum(command.startswith(f"{wrapper} gh attestation verify ") for command in sigstore_calls)
        == 2
    )
    assert all(command.startswith(f"{wrapper} ") for command in sigstore_calls)


@pytest.mark.parametrize(("filename", "chain_count"), [("publish.yml", 3), ("release.yml", 9)])
def test_every_attestation_retries_the_same_pinned_action_and_inputs(
    filename: str, chain_count: int
) -> None:
    first_attempts = []
    for job_name, job in workflow(filename)["jobs"].items():
        steps = job.get("steps", [])
        calls = [
            index
            for index, step in enumerate(steps)
            if step.get("uses", "").startswith("actions/attest")
        ]
        assert len(calls) % 3 == 0, job_name
        for index in range(0, len(calls), 3):
            start = calls[index]
            assert calls[index : index + 3] == [start, start + 2, start + 4], job_name
            first, wait, retry, wait_again, final = steps[start : start + 5]
            first_attempts.append(first)
            assert re.fullmatch(r"actions/attest(?:-build-provenance)?@[a-f0-9]{40}", first["uses"])
            assert first["uses"] == retry["uses"] == final["uses"]
            assert first["with"] == retry["with"] == final["with"]
            assert first["continue-on-error"] == retry["continue-on-error"] == "true"
            assert "continue-on-error" not in final
            assert job.get("continue-on-error", "false") == "false"
            assert wait["if"] == retry["if"] == f"steps.{first['id']}.outcome == 'failure'"
            assert wait_again["if"] == final["if"] == f"steps.{retry['id']}.outcome == 'failure'"
            assert (wait["run"], wait_again["run"]) == ("sleep 60", "sleep 180")
    assert len(first_attempts) == chain_count

    if filename == "publish.yml":
        assert [step["with"]["subject-digest"] for step in first_attempts] == [
            "${{ steps.index.outputs.digest }}",
            "${{ steps.built.outputs.amd64 }}",
            "${{ steps.built.outputs.arm64 }}",
        ]
        for step in first_attempts:
            assert step["with"]["subject-name"] == "${{ steps.name.outputs.image }}"
            assert step["with"]["push-to-registry"] == "true"


REKOR_OUTAGE = (
    'Error: signing bundle: Post "https://rekor.sigstore.dev/api/v1/log/entries": '
    'giving up after 2 attempt(s): status 500: {"code":500}\n'
)


@pytest.mark.parametrize(
    ("error", "attempts"),
    [
        (REKOR_OUTAGE, 5),
        ("(500) unexpected result from transparency log\n", 5),
        ('Get "https://ghcr.io/v2/": dial tcp: connection refused\n', 5),
        ("GET https://ghcr.io/v2/: unexpected status code 502 Bad Gateway\n", 5),
        ("failed to get attestations: HTTP 503: Service Unavailable\n", 5),
        ("failed to get attestations: HTTP 504: Gateway Timeout\n", 5),
        ("HTTP 403: unauthorized\n", 1),
        ("Error: no matching attestations: certificate identity mismatch\n", 1),
        ("signature verification failed: invalid signature (status 503 in the payload)\n", 1),
    ],
)
def test_publish_retries_only_transient_errors(
    monkeypatch: pytest.MonkeyPatch, error: str, attempts: int
) -> None:
    delays: list[float] = []
    calls: list[str] = []
    replace_sleep(monkeypatch, delays.append)
    retry = runpy.run_path(str(PUBLISH_RETRY))["retry"]

    def fail() -> subprocess.CompletedProcess[str]:
        calls.append(error)
        return subprocess.CompletedProcess(["publish"], 1, stderr=error)

    assert retry(fail) == 1
    assert len(calls) == attempts
    assert delays == [40, 80, 160, 320][: attempts - 1]


@pytest.mark.parametrize(
    "initial_result",
    [
        (1, "", "Error: no signatures found\n"),
        (1, "", "Error: no valid bundles exist in registry\n"),
        (0, '[{"critical":{"type":"https://slsa.dev/provenance/v1"}}]', ""),
    ],
)
def test_publish_reuses_a_verified_signature_on_retry_and_rerun(
    monkeypatch: pytest.MonkeyPatch, initial_result: tuple[int, str, str]
) -> None:
    signed = '[{"critical":{"type":"https://sigstore.dev/cosign/sign/v1"}}]'
    receipt = iter(
        [
            initial_result,
            (1, "", 'Put "https://ghcr.io/v2/": read tcp: connection reset by peer\n'),
            (0, signed, ""),
            (0, signed, ""),
        ]
    )
    called: list[tuple[str, ...]] = []
    delays: list[float] = []

    def fake_cosign(command: tuple[str, ...], **options: Any) -> subprocess.CompletedProcess[str]:
        assert options["check"] is False
        called.append(command)
        code, output, error = next(receipt)
        return subprocess.CompletedProcess(command, code, stdout=output, stderr=error)

    monkeypatch.setattr(subprocess, "run", fake_cosign)
    replace_sleep(monkeypatch, delays.append)
    module = runpy.run_path(str(PUBLISH_RETRY))
    sign_if_needed: Callable[[str, str], subprocess.CompletedProcess[str]] = module[
        "sign_if_needed"
    ]
    ref = "ghcr.io/example/worker@sha256:" + "a" * 64
    identity = "https://github.com/example/lab-tools/.github/workflows/publish.yml@refs/heads/main"

    def sign() -> subprocess.CompletedProcess[str]:
        return sign_if_needed(ref, identity)

    assert module["retry"](sign) == module["retry"](sign) == 0
    verify = (
        "cosign",
        "verify",
        ref,
        "--output",
        "json",
        "--certificate-identity",
        identity,
        "--certificate-oidc-issuer",
        "https://token.actions.githubusercontent.com",
    )
    assert called == [verify, ("cosign", "sign", "--yes", ref), verify, verify]
    assert delays == [40]


def test_ci_job_selection() -> None:
    ci = workflow("ci.yml")
    assert ci["on"]["pull_request"] == ""
    assert ci["on"]["push"] == {"branches": ["main"]}
    jobs = ci["jobs"]
    assert set(jobs) == LIGHT_JOB_CONDITIONS.keys() | {"newest", "post-merge"}
    for job, expected_condition in LIGHT_JOB_CONDITIONS.items():
        condition = jobs[job].get("if")
        if condition is not None:
            condition = " ".join(condition.split())
        assert condition == expected_condition, job

    # Only code pushes to main can start or supersede the post-merge suite, and only
    # while their commit is still main's newest code: a stale run that reached the
    # concurrency group would cancel a newer run's suites.
    newest = jobs["newest"]
    assert newest["if"] == f"{MAIN_PUSH} && {CODE_CHECK}"
    assert newest["needs"] == "changes"
    assert newest["permissions"] == {"contents": "read"}
    assert newest["outputs"] == {"newest": "${{ steps.check.outputs.newest }}"}
    check = newest["steps"][-1]
    assert check["id"] == "check"
    assert check["run"] == "scripts/ci/newest-on-main.sh"
    assert check["env"]["SHA"] == "${{ github.sha }}"
    post_merge = jobs["post-merge"]
    assert " ".join(post_merge["if"].split()) == (
        f"{MAIN_PUSH} && {CODE_CHECK} && needs.newest.outputs.newest == 'true'"
    )
    assert post_merge["needs"] == ["changes", "newest"]
    assert post_merge["uses"] == "./.github/workflows/post-merge.yml"
    assert post_merge["with"]["migrations"] == "${{ needs.changes.outputs.migrations }}"
    assert post_merge["concurrency"] == {
        "group": "ci-post-merge-${{ github.ref }}",
        "cancel-in-progress": "false",
    }
    assert ci["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    assert jobs["ci-ok"]["name"] == "CI passed"
    assert set(jobs["ci-ok"]["needs"]) == LIGHT_JOB_CONDITIONS.keys() - {"ci-ok"}


def test_dependency_review_compares_the_right_commits() -> None:
    action = workflow("ci.yml")["jobs"]["dependency-review"]["steps"][-1]
    assert action["uses"].startswith("actions/dependency-review-action@")
    inputs = action["with"]
    assert inputs["base-ref"] == "${{ github.event.pull_request.base.sha || github.event.before }}"
    assert inputs["head-ref"] == "${{ github.event.pull_request.head.sha || github.sha }}"


def test_dependency_review_uses_the_local_license_allowlist() -> None:
    workflow_config = WORKFLOWS.parent / "dependency-review-config.yml"
    local_allowlist = WORKFLOWS.parent.parent / "scripts/supply-chain/allowed-licenses.txt"
    allowed = {
        line.strip()
        for line in local_allowlist.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert set(yaml.safe_load(workflow_config.read_text())["allow-licenses"]) == allowed


def test_contract_shards_run_the_same_selection_with_the_same_worker_count() -> None:
    contracts = workflow("ci.yml")["jobs"]["contracts"]
    strategy = contracts["strategy"]
    shards = strategy["matrix"]["shard"]
    assert list(map(int, shards)) == list(range(1, len(shards) + 1))
    assert strategy["fail-fast"] == "false"
    run = contracts["steps"][-1]
    assert run["run"] == "make test-contracts"
    assert run["env"] == {
        "PYTEST_ADDOPTS": (
            "-p pytest_shards --shard plain:${{ matrix.shard }}/${{ strategy.job-total }}"
        ),
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "4",
    }


def test_post_merge_runs_all_suites() -> None:
    post_merge = workflow("post-merge.yml")
    assert post_merge["on"] == {
        "workflow_call": {"inputs": {"migrations": {"required": "true", "type": "string"}}}
    }
    jobs = post_merge["jobs"]
    assert set(jobs) == {
        "shard-durations",
        "python-tests",
        "python-summary",
        "pdf-archival",
        "dev-cluster",
    }
    assert all("if" not in job for job in jobs.values())
    assert jobs["python-tests"]["needs"] == "shard-durations"
    assert jobs["python-summary"]["needs"] == "python-tests"
    matrix = jobs["python-tests"]["strategy"]["matrix"]["include"]
    assert jobs["python-tests"]["timeout-minutes"] == "60"
    assert Counter((row["kind"], row["shard"], row["shards"]) for row in matrix) == Counter(
        (kind, str(shard), str(count))
        for kind, count in (("plain", 8), ("browser", 3), ("worker", 1))
        for shard in range(1, count + 1)
    )
    assert jobs["dev-cluster"]["strategy"]["matrix"]["target"] == ["dev-product-ci", "dev-ci"]
    # veraPDF, installed pinned, validates the copies the server writes.
    runs = [step.get("run") for step in jobs["pdf-archival"]["steps"]]
    assert runs[-2:] == ["scripts/ci/install-tools.sh verapdf", "make check-pdfa"]


def test_only_the_selected_shards_prepare_their_disposable_postgres() -> None:
    script = "scripts/ci/prepare-test-postgres.sh"
    found = {}
    for path in WORKFLOWS.glob("*.y*ml"):
        for job, config in definition(path)["jobs"].items():
            steps = config.get("steps", [])
            for index, step in enumerate(steps):
                if script not in step.get("run", ""):
                    continue
                assert step["run"] == script
                assert step["env"]["POSTGRES_CONTAINER"] == "${{ job.services.postgres.id }}"
                assert "continue-on-error" not in step
                assert index < next(i for i, s in enumerate(steps) if "pytest " in s.get("run", ""))
                assert (path.name, job) not in found
                found[path.name, job] = step.get("if")
    assert found == {
        ("post-merge.yml", "python-tests"): "matrix.kind == 'plain' || matrix.kind == 'browser'",
        ("nightly.yml", "postgres-17"): None,
    }


def test_science_timings_run_only_in_the_nightly_performance_job() -> None:
    nightly = workflow("nightly.yml")["jobs"]
    steps = [step.get("run") for step in nightly["science-performance"]["steps"]]
    assert steps.count("make check-science-timing") == 1
    assert "make check-performance" in steps
    pr = workflow("ci.yml")["jobs"]
    [query_check] = [
        step for step in pr["contracts"]["steps"] if step.get("run") == "make check-performance"
    ]
    assert query_check["if"] == "matrix.shard == 1"
    assert "check-science-timing" not in str(pr)


def test_nightly_postgres_17_shards_cover_the_full_server_suite() -> None:
    jobs = workflow("nightly.yml")["jobs"]
    postgres = jobs["postgres-17"]
    strategy = postgres["strategy"]
    assert strategy["fail-fast"] == "false"
    matrix = strategy["matrix"]["include"]
    assert Counter((row["kind"], row["shard"], row["shards"]) for row in matrix) == Counter(
        (kind, str(shard), str(count))
        for kind, count in (("plain", 6), ("browser", 4), ("worker", 1))
        for shard in range(1, count + 1)
    )
    run = next(step for step in postgres["steps"] if "pytest server/tests" in step.get("run", ""))
    assert "--ci-suite" not in run["run"]
    assert '-p pytest_shards --shard "$SHARD"' in run["run"]
    assert run["env"]["SHARD"] == "${{ matrix.kind }}:${{ matrix.shard }}/${{ matrix.shards }}"
    upload = postgres["steps"][-1]
    assert upload["with"]["name"] == (
        "nightly-${{ github.run_attempt }}-postgres-17-${{ matrix.kind }}-${{ matrix.shard }}"
    )
    assert postgres["timeout-minutes"] == "75"
    assert {row["python"] for row in matrix} == {"3.14"}
    assert '--shard-report "$RUNNER_TEMP/shard"' in run["run"]
    reports = postgres["steps"][-2]["with"]
    assert reports["name"] == "pg17-shard-${{ matrix.kind }}-${{ matrix.shard }}"
    assert reports["overwrite"] == "true"
    summary = jobs["postgres-17-summary"]
    assert summary["needs"] == "postgres-17"
    assert summary["steps"][1]["with"]["pattern"] == "pg17-shard-*"
    assert "shard_summary.py" in summary["steps"][-1]["run"]
    assert "--job postgres-17" in summary["steps"][-1]["run"]
    assert {"postgres-17", "postgres-17-summary"} <= set(jobs["report"]["needs"])


@pytest.mark.parametrize(
    ("workflow_name", "job", "shard"),
    [
        ("post-merge.yml", "python-tests", "${{ matrix.python }}-${{ matrix.shard }}"),
        ("nightly.yml", "tests", "nightly-${{ matrix.shard }}"),
        ("nightly.yml", "postgres-17", "postgres-17-${{ matrix.shard }}"),
    ],
)
def test_python_browser_shards_share_setup_and_upload_after_failures(
    workflow_name: str, job: str, shard: str
) -> None:
    steps = workflow(workflow_name)["jobs"][job]["steps"]
    setup = next(
        i
        for i, step in enumerate(steps)
        if step.get("uses") == "./.github/actions/python-test-setup"
    )
    assert steps[setup]["with"]["kind"] == "${{ matrix.kind }}"
    run = next(i for i, step in enumerate(steps) if "pytest " in step.get("run", ""))
    upload = next(
        i
        for i, step in enumerate(steps)
        if step.get("uses") == "./.github/actions/python-browser-traces"
    )
    assert setup < run < upload
    assert steps[setup]["id"] == "python"
    path = "${{ steps.python.outputs.trace-path }}"
    assert steps[run]["env"]["IKI_BROWSER_ARTIFACTS"] == path
    assert steps[upload]["if"] == "always() && matrix.kind == 'browser'"
    assert steps[upload]["with"] == {"path": path, "shard": shard}


def test_browser_traces_use_the_run_and_attempt_and_keep_three_days() -> None:
    actions = WORKFLOWS.parent / "actions"
    setup = definition(actions / "python-test-setup" / "action.yml")
    assert setup["outputs"]["trace-path"]["value"] == (
        "${{ inputs.kind == 'browser' && format('{0}/browser-failures/{1}/{2}', "
        "runner.temp, github.run_id, github.run_attempt) || '' }}"
    )

    (upload,) = definition(actions / "python-browser-traces" / "action.yml")["runs"]["steps"]
    assert upload["if"] == "always() && inputs.path != ''"
    assert upload["with"] == {
        "name": (
            "browser-failures-${{ github.run_id }}-${{ github.run_attempt }}-${{ inputs.shard }}"
        ),
        "path": "${{ inputs.path }}",
        "if-no-files-found": "ignore",
        "compression-level": "0",
        "retention-days": "3",
    }


@pytest.mark.parametrize(
    ("job", "conclusion", "expected"),
    [
        ("post-merge", "skipped", 0),
        ("post-merge", "cancelled", 0),
        ("post-merge", "failure", 0),
        ("contracts", "failure", 1),
        ("web", "failure", 1),
        ("collector-windows", "cancelled", 1),
    ],
)
def test_ci_passed_handles_skips_and_failures(job: str, conclusion: str, expected: int) -> None:
    ci_ok = workflow("ci.yml")["jobs"]["ci-ok"]
    (step,) = ci_ok["steps"]
    assert step["env"]["RESULTS"] == "${{ join(needs.*.result, ' ') }}"
    conclusions = {"docs": "skipped", job: conclusion}
    results = " ".join(conclusions.get(dependency, "success") for dependency in ci_ok["needs"])
    result = subprocess.run(  # noqa: S603 - execute the repository's aggregate check
        ["bash", "-c", step["run"]],  # noqa: S607 - bash on PATH
        env={**os.environ, "RESULTS": results},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected, result.stdout + result.stderr
