"""The actions installed plugins provide, and whether this deployment can run each one.

Actions come from the plugins' manifests (:mod:`iki_server.entities.registry`).
Which can run here comes from the deployment's compute (ADR 0041): the
``compute.json`` that ``iki deploy build`` writes beside the plugins. A
self-hosted action runs on a machine a team registered, so it needs no
template; every other action needs its environment bound on its tier.
``IKI_COMPUTE_FILE`` points at another file (development and tests).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from iki_server.entities import registry
from iki_server.runs import secrets
from iki_spec.compute import Compute, ImageBinding, Template, compute_from_dict
from iki_spec.model import Action, Environment

__all__ = [
    "Availability",
    "action",
    "actions",
    "availability",
    "compute",
    "customer_image",
    "customer_image_for",
    "environment",
    "unset_settings",
]

COMPUTE_FILE = "compute.json"


def actions() -> dict[str, Action]:
    """Every installed action, by qualified name, in name order."""
    found = {a.qualified_name: a for p in registry.plugins().values() for a in p.actions.values()}
    return dict(sorted(found.items()))


def action(name: str) -> Action | None:
    return actions().get(name)


def environment(of: Action) -> Environment:
    return registry.plugins()[of.plugin].environments[of.environment]


def customer_image(env: Environment, deployment: Compute | None = None) -> ImageBinding | None:
    """A deployment's image for this installed plugin revision, if the environment asks."""
    if not env.customer_image_required:
        return None
    deployment = compute() if deployment is None else deployment
    return deployment.image_binding(
        f"{env.plugin}.{env.name}", registry.plugins()[env.plugin].version
    )


def customer_image_for(of: Action) -> ImageBinding | None:
    """A provisioned action's customer image. Native actions use their usual packages."""
    if of.tier not in {"container", "vm"}:
        return None
    return customer_image(environment(of))


def unset_settings(of: Action) -> list[str]:
    """Of the plugin settings `of` can't run without (ADR 0169), those this deployment left
    unset, or set blank. A self-hosted run gets them too, so it needs them as much."""
    if not of.requires_settings:
        return []
    try:
        values = registry.settings(of.plugin)
    except ImproperlyConfigured:
        values = {}
    return [name for name in of.requires_settings if values.get(name) in (None, "", [])]


def labels(of: Action) -> list[str]:
    """What a self-hosted machine must have to run `of` here (ADR 0112): what its
    environment names, and what this deployment's binding of it adds. None on other
    tiers."""
    if of.tier != "self_hosted":
        return []
    binding = compute().bindings.get(f"{of.plugin}.{of.environment}")
    return sorted({*environment(of).labels, *(binding.labels if binding else ())})


@cache
def compute() -> Compute:
    """The deployment's compute templates and bindings; none when it has no compute.json."""
    file = _compute_file()
    if file is None or not file.is_file():
        return Compute()
    return compute_from_dict(json.loads(file.read_text("utf-8")))


def _compute_file() -> Path | None:
    configured = os.environ.get("IKI_COMPUTE_FILE")
    if configured:
        return Path(configured)
    spec = find_spec("iki_installed_plugins")
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(next(iter(spec.submodule_search_locations))).parent / COMPUTE_FILE


@dataclass(frozen=True)
class Availability:
    available: bool
    #: Why not, for people: shown where they'd launch it.
    reason: str | None = None
    #: The templates its jobs may run on, best first.
    templates: tuple[Template, ...] = ()


def availability(of: Action, *, pinned_image: bool = False) -> Availability:
    if of.plugin in registry.detached():
        return Availability(False, detached(of.plugin))
    unset = unset_settings(of)
    if unset:
        names = _list(unset)
        return Availability(
            False,
            f"It needs the {of.plugin} plugin's {names} setting{'s' if len(unset) > 1 else ''}, "
            "which this deployment hasn't set. An Iki administrator can set "
            f"{'it' if len(unset) == 1 else 'them'} in the plugin's settings, in the "
            "deployment's config repository.",
        )
    if of.tier == "self_hosted":
        return Availability(True)
    missing = [s.name for s in of.secrets if s.required and not secrets.is_set(of.plugin, s.name)]
    if missing:
        keys = ", ".join(f"`{secrets.key(of.plugin, name)}`" for name in missing)
        return Availability(
            False,
            f"It needs {_list(missing)}, which this deployment hasn't set. An Iki "
            f"administrator can add {'it' if len(missing) == 1 else 'them'} to the run "
            f"secrets as {keys}.",
        )
    if of.network and not settings.IKI_EGRESS_PROXY_URL:
        return Availability(
            False,
            f"It reaches {_hosts(of.network)} on the internet, and this deployment gives runs "
            "no network access. An Iki administrator can turn on the egress proxy.",
        )
    if of.apis:
        from iki_server.runs import outside

        why = outside.unavailable(of)
        if why is not None:
            return Availability(False, why)
    deployment = compute()
    qualified = f"{of.plugin}.{of.environment}"
    if of.tier == "container" and all(t.tier != "container" for t in deployment.templates.values()):
        # Such as an installation on one machine, which runs backend actions alone (ADR 0401).
        return Availability(
            False,
            "It runs in a container image of its own, on the container tier, which this "
            "deployment doesn't have. Run it on a deployment with a container tier.",
        )
    if of.tier in {"container", "vm"} and not pinned_image:
        env = environment(of)
        if env.customer_image_required and customer_image(env, deployment) is None:
            version = registry.plugins()[of.plugin].version
            return Availability(
                False,
                f"`{qualified}` needs a deployment-supplied image for plugin version {version}. "
                "A compute admin can add an EnvironmentImageBinding with a digest-pinned image "
                "in the deployment's compute.yaml.",
            )
    binding = deployment.bindings.get(qualified)
    bound = [
        (priority, deployment.templates[name])
        for name, priority in (binding.templates if binding else ())
        if name in deployment.templates and deployment.templates[name].tier == of.tier
    ]
    if not bound:
        return Availability(
            False,
            f"This deployment has no {of.tier}-tier machines for `{qualified}`. A compute "
            "admin can bind it in the deployment's compute.yaml.",
        )
    ordered = sorted(bound, key=lambda pair: (pair[0], _size(pair[1])))
    # A Slurm partition whose time limit is too short, or whose compute nodes can't reach
    # the egress proxy, doesn't run it (ADR 0133).
    allowed = tuple(t for _, t in ordered if t.why_not(of) is None)
    if not allowed:
        why = "; ".join(str(t.why_not(of)) for _, t in ordered)
        return Availability(
            False,
            f"This deployment can't run it: {why}. A compute admin can change the Slurm "
            "template in the deployment's compute.yaml.",
        )
    return Availability(True, templates=allowed)


def detached(plugin: str) -> str:
    """Why a detached plugin's actions can't run (ADR 0091)."""
    return (
        f"The {plugin} plugin is detached, so its actions can't run. Its data can still be "
        "read. An Iki administrator can reattach it in the deployment's lockfile."
    )


def _list(names: list[str]) -> str:
    quoted = [f"`{n}`" for n in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _hosts(network: tuple[str, ...]) -> str:
    return ", ".join(network) if len(network) <= 3 else f"{', '.join(network[:3])} and others"


def _size(template: Template) -> tuple[float, int, int]:
    c = template.capacity
    return (c.gpu_count, c.memory or 0, int((c.cpu or 0) * 1000))
