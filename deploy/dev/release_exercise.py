"""The lab's side of the release exercise (deploy/dev/release-exercise.sh, ADR 0344).

Run in a server pod by ``iki-server shell``, never installed as an operator command. A live
test can pipe the same file to its deployment. ``IKI_RELEASE_STEP`` names the step:

- ``seed``: compound stocks of fixtures/compound_stocks 1.0.0, each with its supplier's
  certificate of analysis, as a scientist enters them;
- ``snapshot``: what the deployment holds, to compare after the rollback: the stocks' values
  and certificates, the installed plugin, and a digest of the audit history;
- ``use``: after the upgrade, the scientist enters another stock under 1.1.0;
- ``volumes``: two Compute admins ask for and approve a build of the execution fixture's
  reference volume, in each place its runs go, as a lab keeps its reference data;
- ``built``: those builds' states, and their volume versions';
- ``defect``: the check that finds 1.1.0's defect: each stock's molar concentration against
  its mass concentration and molecular weight. Prints what it found; exits 1 if it found
  nothing wrong, since the exercise needs the defect found.

``IKI_RELEASE_ARG`` is the step's argument: for ``snapshot``, an ISO time that limits the audit
digest to events up to then; for ``built``, the builds' HRIDs, comma-separated. Each step
prints one JSON line last.
"""

import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from django.apps import apps

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.entities import registry, services
from iki_server.entities.models import Entity
from iki_server.files import services as files
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
    Team,
)
from iki_server.runs import setups
from iki_server.runs.models import ManagedVolume, SetupBuild, SetupState

PLUGIN = "fixtures/compound_stocks"
TYPE = f"{PLUGIN}.CompoundStock"
APP: str = PLUGIN.replace("/", "__")
PROJECT = "Kinase inhibitor stocks"

#: Stocks made up for a kinase panel, in DMSO: (name, compound, g/mol, mg/mL, purity %, lot).
STOCKS = [
    ("IM-10mM-A", "Imatinib mesylate", 589.71, 5.897, 99.6, "IM-2291"),
    ("STS-1mM-A", "Staurosporine", 466.53, 0.4665, 98.9, "STS-0417"),
    ("DAS-10mM-A", "Dasatinib monohydrate", 506.02, 5.060, 99.2, "DAS-1182"),
]
#: The environment whose setup fills a volume in every place dev-ci's runs go (snapshot,
#: shared file system, bucket).
ENVIRONMENT = "fixtures/worker_execution.reference"

#: The stock entered after the upgrade.
LATER = ("ERL-10mM-A", "Erlotinib hydrochloride", 429.90, 4.299, 99.4, "ERL-3305")


def say(found: Any) -> None:  # noqa: ANN401 - JSON
    sys.stdout.write(json.dumps(found, sort_keys=True, default=str) + "\n")


def scientist() -> tuple[User, Project]:
    user = User.objects.filter(email="mei.tanaka@example.com").first()
    if user is None:
        user = User.objects.create_user("mei.tanaka@example.com", "Mei Tanaka")
    team, _ = Team.objects.get_or_create(name="Kinase Biology")
    project, _ = Project.objects.get_or_create(team=team, name=PROJECT)
    ProjectMembership.objects.get_or_create(
        project=project, user=user, defaults={"role": ProjectRole.ADMIN}
    )
    return user, project


def compute_admin(email: str, name: str) -> User:
    user = User.objects.filter(email=email).first()
    if user is None:
        user = User.objects.create_user(email, name)
    OrgRoleAssignment.objects.get_or_create(user=user, role=OrgRole.COMPUTE_ADMIN)
    return user


def volumes() -> dict[str, Any]:
    """Builds of the reference volume, each asked for by one Compute admin and approved by
    another, as a setup that asks for approval needs."""
    asks = compute_admin("priya.raman@example.com", "Priya Raman")
    approves = compute_admin("tom.okafor@example.com", "Tom Okafor")
    made = setups.request(asks, ENVIRONMENT, "Reference data for the release exercise")
    for build in made:
        if build.state == SetupState.AWAITING_APPROVAL:
            setups.approve(approves, build.pk)
    return {"requested": sorted(build.hrid for build in made)}


def built(hrids: list[str]) -> dict[str, Any]:
    found = {}
    for build in SetupBuild.objects.filter(hrid__in=hrids).order_by("hrid"):
        found[build.hrid] = {
            "state": build.state,
            "place": build.place,
            "manifests": build.manifests,
            "volumes": sorted(
                (v.name, v.state, v.handle) for v in ManagedVolume.objects.filter(build=build)
            ),
        }
    return found


def certificate(user: User, project: Project, stock: tuple[Any, ...]) -> str:
    _, compound, weight, _, purity, lot = stock
    text = (
        "compound,lot,molecular_weight_g_per_mol,purity_pct,method,released\n"
        f"{compound},{lot},{weight},{purity},HPLC-UV 254 nm,2026-11-30\n"
    ).encode()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / f"{lot}-CoA.csv"
        path.write_bytes(text)
        file = files.add_written(
            path,
            name=f"{lot} certificate of analysis.csv",
            media_type="text/csv",
            project=project,
            user=user,
            sha256=hashlib.sha256(text).hexdigest(),
        )
    return str(file.pk)


def enter(user: User, project: Project, stock: tuple[Any, ...]) -> str:
    name, compound, weight, mass, _, _ = stock
    saved = services.create(
        user,
        TYPE,
        project,
        {
            "name": name,
            "compound": compound,
            "solvent": "DMSO",
            "molecular_weight": {"value": weight, "unit": "g/mol"},
            "mass_concentration": {"value": mass, "unit": "mg/mL"},
            "certificate": certificate(user, project, stock),
        },
        reason="Stock made up for the kinase panel",
    )
    return Entity.objects.get(pk=saved.entity.pk).hrid


def stocks() -> dict[str, dict[str, Any]]:
    # The plugin's model, as whichever version is installed defines it.
    model: Any = apps.get_model(APP, "CompoundStock")
    names = {f.name for f in model._meta.concrete_fields}
    found = {}
    for row in model._default_manager.order_by("pk"):
        entity = Entity.objects.get(pk=row.pk)
        certificate = getattr(row, "certificate", None)
        found[entity.hrid] = {
            "name": row.name,
            "compound": row.compound,
            "solvent": row.solvent,
            "molecular_weight": row.molecular_weight,
            "mass_concentration": row.mass_concentration,
            "molar_concentration": getattr(row, "molar_concentration", None),
            "certificate_sha256": certificate.blob.sha256 if certificate else None,
            "revision": entity.revision,
            "has_molar_field": "molar_concentration" in names,
        }
    return found


def history(until: str) -> dict[str, Any]:
    events = AuditEvent.objects.all()
    if until:
        events = events.filter(occurred_at__lte=datetime.fromisoformat(until))
    ids = sorted(str(pk) for pk in events.values_list("pk", flat=True))
    return {"count": len(ids), "sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest()}


def snapshot() -> dict[str, Any]:
    plugin = registry.plugins().get(PLUGIN)
    installed = registry.installed() or {}
    return {
        "plugin_version": plugin.version if plugin else None,
        "lockfile_sha256": installed.get("lockfile_sha256"),
        "stocks": stocks(),
        "history": history(os.environ.get("IKI_RELEASE_ARG", "")),
        "volumes": built(
            list(SetupBuild.objects.filter(environment=ENVIRONMENT).values_list("hrid", flat=True))
        ),
    }


def defect() -> dict[str, Any]:
    """Each stock's molar concentration against the one its mass concentration and molecular
    weight give: g/L over g/mol is mol/L, so mmol/L is that times 1000."""
    wrong = {}
    for hrid, stock in stocks().items():
        expected = stock["mass_concentration"] / stock["molecular_weight"] * 1000
        recorded = stock["molar_concentration"]
        if recorded is None or abs(recorded - expected) > 1e-6 * expected:
            wrong[hrid] = {"expected_mmol_per_l": expected, "recorded_mmol_per_l": recorded}
    return wrong


step = os.environ["IKI_RELEASE_STEP"]
if step == "seed":
    user, project = scientist()
    say({"seeded": [enter(user, project, stock) for stock in STOCKS]})
elif step == "snapshot":
    say(snapshot())
elif step == "use":
    user, project = scientist()
    hrid = enter(user, project, LATER)
    entity = Entity.objects.get(hrid=hrid)
    row: Any = apps.get_model(APP, "CompoundStock")._default_manager.get(pk=entity.pk)
    say({"entered": hrid, "entity_id": str(entity.pk), "certificate_id": str(row.certificate_id)})
elif step == "volumes":
    say(volumes())
elif step == "built":
    say({"built": built(os.environ.get("IKI_RELEASE_ARG", "").split(","))})
elif step == "defect":
    wrong = defect()
    say({"wrong": wrong})
    if not wrong:
        sys.exit(1)
else:
    sys.exit(f"Unknown step {step}")
