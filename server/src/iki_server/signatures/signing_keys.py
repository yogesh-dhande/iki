"""This deployment's signing keys, and the keys it trusts for signatures (ADR 0126).

The first signature makes the deployment's key. Its private half is kept encrypted with
``IKI_ENCRYPTION_KEYS`` (Fernet), as identity providers' secrets are, so someone who can
write the database but doesn't hold those keys can neither sign with it nor plant a key
of their own: a key is trusted only once its private half decrypts and gives its public
one. Other deployments' keys, which bundles bring with their signatures, are sealed the
same way. ``iki-server signing_key`` shows the public key, and retires it for a new one.

Only this deployment's own keys sign as it. A bundle a trusted deployment signed may bring
keys for itself or for others it trusts (ADR 0148), but never one for this deployment's
name: each new one is in the import's plan, and in the audit log once it's trusted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from iki_server.bundles import keys
from iki_server.core import crypto
from iki_server.signatures.models import ForeignSigningKey, SigningKey

if TYPE_CHECKING:
    from iki_server.bundles.models import BundleImport


def current() -> tuple[SigningKey, Ed25519PrivateKey]:
    """The key that signs now, made the first time it's needed."""
    for _ in range(2):
        found = SigningKey.objects.filter(retired_at__isnull=True).first()
        if found is not None:
            private = _private(found.pk, found.private_encrypted)
            if private is None or keys.public_text(private) != found.public:
                raise crypto.DecryptionError(
                    "This deployment's signing key doesn't decrypt with IKI_ENCRYPTION_KEYS."
                )
            return found, private
        text, public = keys.generate()
        try:
            with transaction.atomic():
                SigningKey.objects.create(public=public, private_encrypted=crypto.encrypt(text))
                from iki_server.audit import log

                log.record("signature.key_made", agent=None, data={"key": public})
        except IntegrityError:
            continue  # another signature made it first
    raise RuntimeError("Couldn't make this deployment's signing key.")  # pragma: no cover


def rotate() -> SigningKey:
    """Retires the current key; the next signature makes a new one."""
    with transaction.atomic():
        SigningKey.objects.filter(retired_at__isnull=True).update(retired_at=timezone.now())
        key, _ = current()
    return key


@cache
def _private(key_id: object, encrypted: str) -> Ed25519PrivateKey | None:
    try:
        return keys.private_key(crypto.decrypt(encrypted))
    except (crypto.DecryptionError, ValueError):
        return None


def seal(public: str, deployment: str) -> str:
    return crypto.encrypt(f"{public}\n{deployment}")


@cache
def _unseal(sealed: str) -> tuple[str, str] | None:
    try:
        public, _, deployment = crypto.decrypt(sealed).partition("\n")
    except crypto.DecryptionError:
        return None
    return public, deployment


def mine() -> set[str]:
    """This deployment's own keys, current and retired, whose private halves decrypt to
    them: what signs what only this deployment does, such as its migrations' changes to
    kept history (ADR 0148)."""
    return {
        key.public
        for key in SigningKey.objects.all()
        if (private := _private(key.pk, key.private_encrypted)) is not None
        and keys.public_text(private) == key.public
    }


def trusted() -> dict[str, str]:
    """Every key this deployment trusts for signatures, with the deployment it signs for:
    its own whose private halves decrypt to them, and others' that unseal."""
    out: dict[str, str] = {}
    for key in SigningKey.objects.all():
        private = _private(key.pk, key.private_encrypted)
        if private is not None and keys.public_text(private) == key.public:
            out[key.public] = settings.IKI_ENVIRONMENT
    for foreign in ForeignSigningKey.objects.all():
        unsealed = _unseal(foreign.sealed)
        if unsealed is not None and unsealed[0] == foreign.public:
            out.setdefault(foreign.public, unsealed[1])
    return out


def trusted_ids() -> dict[str, str]:
    """The deployment ID (ADR 0380) each trusted key signs for, where it's known: this
    deployment's own for its keys, and the one a bundle gave with another's. A key whose
    bundle came before deployments had IDs maps to ""."""
    from iki_server.core.identity import deployment_id

    here = deployment_id()
    out = dict.fromkeys(mine(), here)
    for foreign in ForeignSigningKey.objects.all():
        out.setdefault(foreign.public, foreign.deployment_id)
    return out


def bindings(keys: Iterable[str]) -> list[dict[str, str | None]]:
    """Each of ``keys`` this deployment trusts, with the deployment it trusts it as, and that
    deployment's ID where it's known: what a bundle or a signed report lists for the keys
    that signed what it carries, and vouch for what was done to its records' history since
    (ADR 0148). Each of this deployment's own keys has when it was made and retired (ADR
    0425); another deployment's has no dates here, as that deployment's own bundles give
    them."""
    known = trusted()
    ids = trusted_ids()
    wanted = sorted(set(keys) & known.keys())
    dates = {
        k.public: {
            "made_at": k.created_at.isoformat(),
            "retired_at": k.retired_at.isoformat() if k.retired_at else None,
        }
        for k in SigningKey.objects.filter(public__in=wanted)
    }
    return [
        {
            "key": k,
            "deployment": known[k],
            **({"deployment_id": ids[k]} if ids.get(k) else {}),
            **dates.get(k, {}),
        }
        for k in wanted
    ]


def own() -> list[dict[str, str | None]]:
    """This deployment's keys, as a bundle lists them: each with when it was made and
    retired."""
    return [
        {
            "key": k.public,
            "created_at": k.created_at.isoformat(),
            "retired_at": k.retired_at.isoformat() if k.retired_at else None,
        }
        for k in SigningKey.objects.order_by("created_at")
    ]


def _is_here(deployment: str, deployment_id: str) -> bool:
    """Whether a binding names this deployment: by its ID (ADR 0380), or, without one, by
    its environment's name, which a bundle made before deployments had IDs names it by."""
    from iki_server.core.identity import deployment_id as here

    if deployment_id:
        return deployment_id == here()
    return deployment == settings.IKI_ENVIRONMENT


def trust(
    public: str,
    deployment: str,
    bundle_import: BundleImport | None = None,
    *,
    deployment_id: str = "",
) -> bool:
    """Bind a new key, or check the binding another import already established. A key
    that isn't this deployment's own is never bound to it: to its ID, or, for a binding
    without one, to its name."""
    keys.public_key(public)  # raises ValueError unless it's a key
    if SigningKey.objects.filter(public=public).exists():
        return trusted().get(public) == deployment and (
            not deployment_id or _is_here(deployment, deployment_id)
        )
    if _is_here(deployment, deployment_id):
        return False
    foreign, _ = ForeignSigningKey.objects.get_or_create(
        public=public,
        defaults={
            "deployment": deployment,
            "deployment_id": deployment_id,
            "sealed": seal(public, deployment),
            "bundle_import": bundle_import,
        },
    )
    if deployment_id and foreign.deployment_id and foreign.deployment_id != deployment_id:
        return False
    return _unseal(foreign.sealed) == (public, deployment)


@dataclass
class Listed:
    """The signing keys a trusted bundle lists, against what this deployment trusts."""

    #: Every key to check the bundle's signatures with: the ones trusted here, and the
    #: bundle's new ones.
    trusted: dict[str, str]
    #: The bindings it would add, each with whether it's for the deployment the bundle is
    #: from or one that deployment vouches for.
    new: list[dict[str, Any]] = field(default_factory=list)
    #: The deployment ID (ADR 0380) each key signs for, where it's known.
    ids: dict[str, str] = field(default_factory=dict)
    #: What keeps it from being imported.
    problems: list[str] = field(default_factory=list)


def listed(bindings: Iterable[Mapping[str, str]], *, source: str, source_id: str = "") -> Listed:
    """Checks the keys a bundle from ``source`` (its name, and ``source_id``, its ID where
    it has one) lists, each with the deployment it signs for. One already trusted here must
    sign for the same deployment: the same ID, where both are known, and the same name,
    which its signatures' documents give. A new one can't sign for this deployment: only
    its own keys do."""
    here = trusted()
    out = Listed(trusted=dict(here), ids=trusted_ids())
    for binding in bindings:
        key, deployment = binding["key"], binding["deployment"]
        bound_id = binding.get("deployment_id", "")
        established = out.trusted.get(key)
        if established is not None:
            known = out.ids.get(key, "")
            if established != deployment or (bound_id and known and bound_id != known):
                out.problems.append(
                    f"It names the signing key {key} as {deployment}'s, but this deployment "
                    f"trusts it as {established}'s."
                )
            continue
        if _is_here(deployment, bound_id):
            out.problems.append(
                f"It names the signing key {key} as this deployment's ({deployment}), which "
                "it isn't: only this deployment's own keys sign as it."
                + (
                    ""
                    if bound_id
                    else " It was made before deployments had IDs (ADR 0380): export it "
                    "again with this release."
                )
            )
            continue
        out.trusted[key] = deployment
        out.ids[key] = bound_id
        from_source = bound_id == source_id if bound_id and source_id else deployment == source
        out.new.append(
            {
                "key": key,
                "deployment": deployment,
                **({"deployment_id": bound_id} if bound_id else {}),
                "source": from_source,
            }
        )
    return out
