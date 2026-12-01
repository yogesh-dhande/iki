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
from test_signatures import provider, ready, second_factor_provider
from test_slurm import POLICY, hpc, with_cluster
from test_states import ANALYST, roles

from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.runs import calculations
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


def declares_the_calculation(plugins: Path) -> None:
    """The fixture plugins as a deployment builds them with :data:`CALCULATION` declared, for
    a server of its own (``iki_test_plugins.ensure_built``): its process can't take the
    in-process declaration :func:`disable_calculation`'s tests make."""
    protein = plugins / "protein"
    # A calculation runs by itself, so no trigger runs it (ADR 0310).
    for trigger in ("weigh_new_proteins", "weigh_changed_proteins"):
        (protein / "triggers" / f"{trigger}.yaml").unlink()
    action = protein / "actions" / "compute_properties.yaml"
    action.write_text(
        action.read_text(encoding="utf-8") + "keeps:\n  protein:\n    reads: [sequence]\n",
        encoding="utf-8",
    )


def turn_off_calculation(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """:func:`disable_calculation` for a browser test, whose server declares the calculation
    (:func:`declares_the_calculation`): declared in this process too, and turned off through
    the service, as the API's test client can't run beside Playwright's event loop."""
    _weighing(monkeypatch)
    calculations.disable(
        world.users["admin"], world.project, CALCULATION, reason=CALCULATION_REASON, expected=None
    )


def signs_with_a_second_factor(world: World) -> None:
    """:func:`require_second_factor` for a browser test, which never reaches the provider:
    it asks for a second factor, and the editor is the project's analyst, granted directly
    (see :func:`turn_off_calculation`)."""
    ready(world, second_factor_provider())
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["editor"]),
        role=ANALYST,
        granted_by=world.users["admin"],
    )
    permissions.forget(world.users["editor"])


def configure_slurm(request: pytest.FixtureRequest) -> dict[str, Any]:
    request.getfixturevalue("settings").IKI_IMAGE_POLICY = POLICY
    return with_cluster(request)


def with_slurm(compute: dict[str, Any]) -> dict[str, Any]:
    """``compute`` as :func:`configure_slurm` deploys it, for a server of its own: colabfold
    runs on the `hpc1` cluster's `gpu` partition."""
    return {
        **compute,
        "templates": {**compute["templates"], "hpc-gpu": hpc()},
        "bindings": {
            **compute["bindings"],
            "acme/prediction.colabfold": {
                "environment": "acme/prediction.colabfold",
                "templates": [["hpc-gpu", 0]],
            },
        },
    }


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
