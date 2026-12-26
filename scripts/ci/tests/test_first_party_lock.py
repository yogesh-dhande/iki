"""The first-party images' lock (ADR 0400): every plugin in Iki's repository, pinned to the
release commit, as a lab's own lock would pin them, and the compute file beside it that
binds their backend environments to the installation's one worker (ADR 0402)."""

import hashlib
import re
import subprocess
from pathlib import Path

import first_party_lock
import yaml
from deploy.installer import install, preflight

from iki_spec import lockfile, naming

ROOT = Path(__file__).resolve().parents[3]


def head() -> str:
    return subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],  # noqa: S607 - git from PATH
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_the_lock_pins_every_first_party_plugin_from_ikis_repository(tmp_path: Path) -> None:
    commit = head()
    text = first_party_lock.lock_text(ROOT, commit)
    assert first_party_lock.REPOSITORY == naming.IKI_REPOSITORY
    assert first_party_lock.plugins(ROOT, commit) == sorted(naming.FIRST_PARTY - {naming.CORE})
    path = tmp_path / lockfile.FILENAME
    path.write_text(text)
    loaded = lockfile.load_lock(path)
    assert loaded.ok, loaded.problems
    entries = yaml.safe_load(text)["plugins"]
    assert {e["sha"] for e in entries} == {commit}
    assert {e["state"] for e in entries} == {"active"}
    assert [e["path"] for e in entries] == [f"plugins/{n.split('/')[1]}" for n in
                                           first_party_lock.plugins(ROOT, commit)]  # fmt: skip
    # The same commit gives the same bytes, so the manifest's digest can be checked anywhere.
    assert first_party_lock.lock_text(ROOT, commit) == text


def test_the_command_writes_the_lock_and_prints_its_digest(tmp_path: Path) -> None:
    shown = subprocess.run(  # noqa: S603 - our script
        ["python3", "-IB", str(ROOT / "scripts/ci/first_party_lock.py"), str(tmp_path)],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        cwd=ROOT,
    ).stdout.strip()
    written = (tmp_path / "plugins.lock.yaml").read_text()
    assert shown == first_party_lock.sha256(written)


def test_the_cache_holds_the_commit_where_iki_deploy_build_looks_for_it(tmp_path: Path) -> None:
    commit = head()
    # A cache home with nothing in it yet, as on a fresh runner.
    cache = first_party_lock.seed_cache(ROOT, commit, tmp_path / "fresh" / "cache")
    key = hashlib.sha256(naming.IKI_REPOSITORY.encode()).hexdigest()[:24]
    assert cache == tmp_path / "fresh" / "cache" / "iki" / "git" / key
    found = subprocess.run(  # noqa: S603 - fixed argv
        ["git", f"--git-dir={cache}", "cat-file", "-t", commit],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert found == "commit"


def test_the_compute_file_is_beside_the_lock_from_the_same_commit(tmp_path: Path) -> None:
    subprocess.run(  # noqa: S603 - our script
        ["python3", "-IB", str(ROOT / "scripts/ci/first_party_lock.py"), str(tmp_path)],  # noqa: S607
        capture_output=True,
        check=True,
        cwd=ROOT,
    )
    written = (tmp_path / "compute.yaml").read_text()
    assert written == first_party_lock.compute_text(ROOT, head())


def runs_on() -> dict[str, set[str]]:
    """The first-party environments, by the tier their actions run on."""
    found: dict[str, set[str]] = {}
    for path in sorted(ROOT.glob("plugins/*/actions/*.yaml")):
        where = yaml.safe_load(path.read_text())["runs_on"]
        qualified = f"iki/{path.parts[-3]}.{where['environment']}"
        found.setdefault(where["tier"], set()).add(qualified)
    return found


def test_one_backend_template_runs_every_backend_environment_and_no_container_one() -> None:
    """The one-machine installation's worker runs every first-party backend action, and the
    container tier's say they need a deployment with one (ADR 0402)."""
    template, binding = yaml.safe_load_all((ROOT / first_party_lock.COMPUTE).read_text())
    tiers = runs_on()
    assert binding["templates"] == [{"template": template["name"]}]
    assert set(binding["environments"]) == tiers["backend"]
    assert binding["environments"] == sorted(binding["environments"])
    assert not set(binding["environments"]) & tiers["container"]
    assert len(tiers["container"]) == 5
    assert template["provisioner"] == "backend_pool"


def gib(quantity: str) -> float:
    number, unit = re.fullmatch(r"([0-9.]+)(Mi|Gi)", quantity).groups()  # type: ignore[union-attr]
    return float(number) / (1024 if unit == "Mi" else 1)


def test_the_template_is_the_installers_worker_and_fits_every_backend_job() -> None:
    template = next(yaml.safe_load_all((ROOT / first_party_lock.COMPUTE).read_text()))
    capacity = template["capacity"]
    # The worker the installer starts reports this much, so the server gives it these jobs.
    assert capacity["cpu"] == float(install.WORKER_CPU)
    assert gib(capacity["memory"]) * preflight.GIB == preflight.BACKEND_WORKER_MEMORY
    assert capacity["scratch_disk"] == install.WORKER_SCRATCH
    # A job gets its environment's resources, or more if its action asks (runs/services.py).
    backend = runs_on()["backend"]
    asked = []
    for path in sorted(ROOT.glob("plugins/*/environments/*.yaml")):
        found = yaml.safe_load(path.read_text())
        if f"iki/{path.parts[-3]}.{found['name']}" in backend:
            asked.append(found.get("resources") or {})
    for path in sorted(ROOT.glob("plugins/*/actions/*.yaml")):
        where = yaml.safe_load(path.read_text())["runs_on"]
        if where["tier"] == "backend":
            asked.append(where.get("resources") or {})
    assert max(float(r.get("cpu", 0)) for r in asked) <= capacity["cpu"]
    assert max(gib(r.get("memory", "0Gi")) for r in asked) == gib(capacity["memory"])


def test_a_shallow_checkout_seeds_the_cache(tmp_path: Path) -> None:
    # The publish job checks out only the commit it builds.
    shallow = tmp_path / "shallow"
    subprocess.run(  # noqa: S603 - fixed argv
        ["git", "clone", "--quiet", "--depth=1", f"file://{ROOT}", str(shallow)],  # noqa: S607
        check=True,
    )
    commit = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(shallow), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    cache = first_party_lock.seed_cache(shallow, commit, tmp_path / "cache")
    found = subprocess.run(  # noqa: S603 - fixed argv
        ["git", f"--git-dir={cache}", "cat-file", "-t", commit],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert found == "commit"
