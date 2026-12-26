"""The first-party server image's lock (ADR 0400): every plugin in Iki's repository, pinned
to the release commit, as a lab's own lock would pin them."""

import hashlib
import subprocess
from pathlib import Path

import first_party_lock
import yaml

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
