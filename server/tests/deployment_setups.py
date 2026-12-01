"""Deployment fixtures shared by the API and browser tests."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from fake_idp import FakeIdP
from first_party_dependencies import PRODUCT_PLUGINS, ROOT
from org_world import World, build_world
from test_calculations import _weighing
from test_plugin_migrations import iki, migrate, sync
from test_signatures import provider, ready
from test_slurm import POLICY, with_cluster
from test_states import ANALYST, roles

from iki_server.scim import tokens

CALCULATION = "acme/protein.compute_properties"
CALCULATION_REASON = "The laboratory is validating a new calculation."


def enable_scim(world: World) -> str:
    return tokens.create(by=world.users["org_admin"])


def require_second_factor(world: World, idp: FakeIdP) -> None:
    found = provider(
        idp.issuer,
        client_id=idp.client_id,
        authorization_endpoint=idp.discovery()["authorization_endpoint"],
        signing_assurance="oidc_amr",
    )
    found.client_secret = idp.client_secret
    found.save()
    ready(world, found)
    roles(world, editor=(ANALYST,))


def calculation_path(world: World) -> str:
    return f"/projects/{world.project.pk}/calculations/{CALCULATION}"


def disable_calculation(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _weighing(monkeypatch)
    disabled = Api(world.browser("admin")).post(
        f"{calculation_path(world)}/disable",
        {"reason": CALCULATION_REASON},
        headers={"If-None-Match": "*"},
    )
    assert disabled.status_code == 200, disabled.content


def configure_slurm(request: pytest.FixtureRequest) -> dict[str, Any]:
    request.getfixturevalue("settings").IKI_IMAGE_POLICY = POLICY
    return with_cluster(request)


def install_product_plugins(build: Path, database: str) -> None:
    """Install the shipped catalog in a separate database, with no lab plugins."""
    built = iki("plugin", "build", *PRODUCT_PLUGINS.values(), "--output", build, cwd=ROOT)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)


@dataclass
class DeploymentSetup:
    name: str
    world: World
    scim_token: str | None = None
    idp: FakeIdP | None = None


@dataclass(frozen=True)
class ProductDeployment:
    build: Path
    database: str


@pytest.fixture
def deployment_setup(request: pytest.FixtureRequest) -> DeploymentSetup | ProductDeployment:
    """Set up one deployment choice named by an indirect pytest parameter."""
    if request.param == "product-only":
        build = request.getfixturevalue("tmp_path") / "build"
        database = request.getfixturevalue("database")
        install_product_plugins(build, database)
        return ProductDeployment(build, database)
    world = build_world()
    setup = DeploymentSetup(request.param, world)
    if setup.name == "scim":
        setup.scim_token = enable_scim(world)
    elif setup.name == "second-factor":
        setup.idp = request.getfixturevalue("fake_idp")
        assert setup.idp is not None
        require_second_factor(world, setup.idp)
    elif setup.name == "calculation-off":
        disable_calculation(world, request.getfixturevalue("monkeypatch"))
    elif setup.name == "slurm":
        configure_slurm(request)
    else:
        raise ValueError(f"Unknown deployment setup: {setup.name}")
    return setup
