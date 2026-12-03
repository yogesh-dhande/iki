"""Plugin code from the server, for workers on people's computers (ADR 0059): the bundles
``iki deploy build`` wrote, listed with their SHA-256 and how to build each environment."""

import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_client import problem
from org_world import World, build_world
from test_workers import ROOMY, WorkerClient, queued, registration

from iki_cli import workers as bundles
from iki_server.entities import registry
from iki_server.runs import catalog
from iki_server.runs.models import ActionRun
from iki_spec.validate import load_plugin

pytestmark = pytest.mark.django_db

PLUGINS = Path(__file__).parents[2] / "spec" / "tests" / "plugins"
SHA = "c" * 40


@pytest.fixture
def world() -> Iterator[World]:
    catalog.compute.cache_clear()
    yield build_world()
    catalog.compute.cache_clear()


@pytest.fixture(autouse=True)
def keep_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.realtime import views

    monkeypatch.setattr(views, "close_old_connections", lambda: None)


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A deployment's build: protein at SHA, with its bundle, as `iki deploy build` writes."""
    directory = PLUGINS / "protein"
    loaded = load_plugin(directory, dependencies=[PLUGINS / "dna"])
    assert loaded.plugin is not None
    out = tmp_path / "bundles"
    out.mkdir()
    entry = {
        "name": "acme/protein",
        "version": loaded.plugin.version,
        "sha": SHA,
        "state": "active",
        "bundle": bundles.bundle("acme/protein", directory, out / f"acme__protein-{SHA}.tar.gz"),
        "environments": bundles.environments(loaded.plugin, directory),
    }
    # dna comes from a local directory here: nothing to fetch.
    record = {"plugins": [entry, {"name": "acme/dna", "version": "1.0.0", "local": "x"}]}
    monkeypatch.setattr(registry, "installed", lambda: record)
    monkeypatch.setattr(registry, "bundles", lambda: out)
    return entry


def pod(world: World, plugins: list[dict[str, Any]] | None = None) -> WorkerClient:
    made = WorkerClient(registration(world)).post(
        "/register",
        {"name": "laptop", "version": "0.1.0", "capacity": ROOMY, "plugins": plugins or []},
    )
    assert made.status_code == 201, made.content
    return WorkerClient(made.json()["id"])


def test_workers_see_which_plugins_to_fetch(world: World, installed: dict[str, Any]) -> None:
    listed = pod(world).call("GET", "/plugins")
    assert listed.status_code == 200, listed.content
    plugins = listed.json()["plugins"]
    assert [p["name"] for p in plugins] == ["acme/protein"]
    assert plugins[0]["sha"] == SHA
    assert plugins[0]["bundle"] == installed["bundle"]
    tools = plugins[0]["environments"]["protein-tools"]
    assert tools["kind"] == "python" and tools["requirements"] == "requirements.txt"
    assert tools["digest"] == installed["environments"]["protein-tools"]["digest"]


def test_a_worker_is_told_where_its_bundle_carries_the_plugin_runtime(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0288: an environment that declares the plugin runtime names the wheel its bundle
    carries, and the digest the worker must compute from it."""
    import shutil
    import tarfile

    from iki_spec import plugin_runtime

    directory = tmp_path / "protein"
    shutil.copytree(PLUGINS / "protein", directory)
    env = directory / "environments" / "protein-tools.yaml"
    env.write_text(
        env.read_text().replace(
            "requirements: requirements.txt }",
            "requirements: requirements.txt, iki_runtime: true }",
        )
    )
    loaded = load_plugin(directory, dependencies=[PLUGINS / "dna"])
    assert loaded.plugin is not None, loaded.problems
    out = tmp_path / "bundles"
    out.mkdir()
    bundle = out / f"acme__protein-{SHA}.tar.gz"
    entry = {
        "name": "acme/protein",
        "version": loaded.plugin.version,
        "sha": SHA,
        "state": "active",
        "bundle": bundles.bundle("acme/protein", directory, bundle, runtime=True),
        "environments": bundles.environments(loaded.plugin, directory),
    }
    monkeypatch.setattr(registry, "installed", lambda: {"plugins": [entry]})
    monkeypatch.setattr(registry, "bundles", lambda: out)
    (listed,) = pod(world).call("GET", "/plugins").json()["plugins"]
    tools = listed["environments"]["protein-tools"]
    wheel = plugin_runtime.wheel()
    assert tools["runtime"] == f".iki-runtime/{wheel.name}"
    with tarfile.open(bundle) as tar:
        member = tar.extractfile(tools["runtime"])
        assert member is not None
        assert hashlib.sha256(member.read()).hexdigest() == wheel.sha256


def test_a_worker_is_told_where_its_bundle_carries_iki_wasm_for_the_helm_reader(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0288: an environment with the plugin runtime's HELM reader names iki-wasm's
    module its bundle carries, whose SHA-256 the worker puts in the digest it computes."""
    import shutil
    import tarfile

    from iki_spec import plugin_runtime

    module = tmp_path / "carried" / "iki_wasm.wasm"
    module.parent.mkdir()
    module.write_bytes(b"\x00asm\x01\x00\x00\x00 iki-wasm")
    digest = hashlib.sha256(module.read_bytes()).hexdigest()
    monkeypatch.setattr(
        plugin_runtime, "wasm", lambda: plugin_runtime.Module(module, digest, digest)
    )
    directory = tmp_path / "protein"
    shutil.copytree(PLUGINS / "protein", directory)
    (directory / "requirements.txt").write_text("wasmtime==51.0.0 --hash=sha256:" + "b" * 64 + "\n")
    env = directory / "environments" / "protein-tools.yaml"
    env.write_text(
        env.read_text().replace(
            "requirements: requirements.txt }",
            "requirements: requirements.txt, iki_runtime: { helm: true } }",
        )
    )
    loaded = load_plugin(directory, dependencies=[PLUGINS / "dna"])
    assert loaded.plugin is not None, loaded.problems
    out = tmp_path / "bundles"
    out.mkdir()
    bundle = out / f"acme__protein-{SHA}.tar.gz"
    built = bundles.environments(loaded.plugin, directory)
    entry = {
        "name": "acme/protein",
        "version": loaded.plugin.version,
        "sha": SHA,
        "state": "active",
        "bundle": bundles.bundle(
            "acme/protein", directory, bundle, runtime=True, helm=True, pinned=True
        ),
        "environments": built,
    }
    monkeypatch.setattr(registry, "installed", lambda: {"plugins": [entry]})
    monkeypatch.setattr(registry, "bundles", lambda: out)
    (listed,) = pod(world).call("GET", "/plugins").json()["plugins"]
    tools = listed["environments"]["protein-tools"]
    assert tools["runtime_wasm"] == ".iki-runtime/iki_wasm.wasm"
    assert tools["digest"] == built["protein-tools"]["digest"]
    with tarfile.open(bundle) as tar:
        member = tar.extractfile(tools["runtime_wasm"])
        assert member is not None
        assert hashlib.sha256(member.read()).hexdigest() == digest


def test_workers_download_a_plugins_code(
    world: World, installed: dict[str, Any], tmp_path: Path
) -> None:
    got = pod(world).call("GET", f"/plugins/acme/protein/{SHA}")
    assert got.status_code == 200
    assert got["Content-Type"] == "application/gzip"
    body = b"".join(got.streaming_content)
    assert hashlib.sha256(body).hexdigest() == installed["bundle"]["sha256"]
    assert len(body) == installed["bundle"]["size"]


@pytest.mark.django_db(transaction=True)
def test_served_over_asgi_a_download_streams_without_blocking(
    world: World, installed: dict[str, Any]
) -> None:
    from asgiref.sync import async_to_sync
    from django.test import AsyncClient

    from iki_server.runs.worker_auth import sha256

    worker = pod(world)
    exchanged = worker.exchange()
    assert exchanged.status_code == 200, exchanged.content
    token = exchanged.json()["access_token"]
    path = f"/worker/v1/plugins/acme/protein/{SHA}"
    proof = worker.proof(
        worker.identities[worker.credential],
        "GET",
        f"https://testserver{path}",
        ath=sha256(token.encode()),
    )

    async def download() -> tuple[Any, bytes]:
        got: Any = await AsyncClient().get(
            path,
            secure=True,
            headers={"Authorization": f"DPoP {token}", "DPoP": proof},
        )
        return got, b"".join([chunk async for chunk in got.streaming_content])

    # Django warns (and pytest fails) if it had to consume a synchronous iterator.
    got, body = async_to_sync(download)()
    assert got.status_code == 200
    assert int(got["Content-Length"]) == installed["bundle"]["size"] == len(body)
    assert hashlib.sha256(body).hexdigest() == installed["bundle"]["sha256"]


@pytest.mark.parametrize(
    "path",
    [
        f"/plugins/acme/protein/{'d' * 40}",
        f"/plugins/acme/dna/{SHA}",
        "/plugins/acme/protein/..%2f..%2fetc",
    ],
)
def test_only_what_the_build_installs_is_downloaded(
    world: World, installed: dict[str, Any], path: str
) -> None:
    assert pod(world).call("GET", path).status_code == 404


def test_only_workers_see_or_download_plugin_code(world: World, installed: dict[str, Any]) -> None:
    for path in ("/plugins", f"/plugins/acme/protein/{SHA}"):
        problem(WorkerClient("iki_wkr_nope").call("GET", path), 401, "not_authenticated")


def test_a_worker_that_fetched_the_code_runs_what_was_launched_with_it(
    world: World, installed: dict[str, Any]
) -> None:
    run = queued(world)
    assert ActionRun.objects.get(pk=run["id"]).plugin_sha == SHA
    digest = installed["environments"]["protein-tools"]["digest"]
    fetched = pod(
        world, [{"name": "acme/protein", "sha": SHA, "environments": {"protein-tools": digest}}]
    )
    leased = fetched.lease()
    assert leased.status_code == 200, leased.content
    assert leased.json()["run"]["plugin"]["sha"] == SHA


def test_a_build_without_bundles_lists_nothing(world: World) -> None:
    listed = pod(world).call("GET", "/plugins")
    assert listed.status_code == 200 and listed.json() == {"plugins": []}


def test_a_worker_with_a_local_directorys_code_leases_only_while_its_still_installed(
    world: World, installed: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local directory has no commit, so its runs all carry the same "local" code: the
    bundle a worker fetched says which it has. Once another is installed, it takes none."""
    local = {k: v for k, v in installed.items() if k != "sha"}
    record = {"plugins": [local]}
    monkeypatch.setattr(registry, "installed", lambda: record)
    queued(world)
    digest = installed["environments"]["protein-tools"]["digest"]
    code = {"name": "acme/protein", "sha": None, "environments": {"protein-tools": digest}}
    stale = pod(world, [{**code, "bundle": "0" * 64}])
    assert stale.lease().status_code == 204
    current = pod(world, [{**code, "bundle": installed["bundle"]["sha256"]}])
    leased = current.lease()
    assert leased.status_code == 200, leased.content
    # A worker that ran local code without fetching it (IKI_PLUGINS_DIR) says no bundle.
    queued(world)
    assert pod(world, [code]).lease().status_code == 200
