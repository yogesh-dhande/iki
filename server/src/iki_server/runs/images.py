"""Where a machine pulls an environment's image from (ADR 0375).

A plugin pins each environment's image by its digest, in the registry the deployment's
build pushed it to. After a deployment is restored somewhere that registry can't be
reached (another project or account, once the source's is lost), its recovery
administrators mirror the images into the restored deployment's own registry, byte for
byte, so each keeps its digest. ``IKI_IMAGE_REGISTRY_ALIASES`` (the chart's
``images.registryAliases``) says where each source repository's images are now.

:func:`pulled` is the reference a machine is given: the pinned one, with its repository
moved to the mirror when an alias covers it. The digest never changes, so the machine runs
the same bytes the plugin pinned and the build approved: its runtime refuses anything else
under that digest, and signatures are checked against the digest, not the repository.
Only a reference pinned by its digest is moved: a tag in a mirror is whatever was last
pushed there, so an unpinned reference stays as it is (and Iki's worker refuses to run
one). Runs, launches and their records keep the plugin's reference; a launch's
``worker.launched`` audit event also names the one pulled, when it differs.
"""

from __future__ import annotations

import re

from django.conf import settings

__all__ = ["DIGEST", "alias_for", "named", "pulled"]

#: A digest a reference may be pinned by.
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def _repository(name: str) -> str:
    """The repository a reference's name (``registry/path[:tag]``) is in, without its tag."""
    head, slash, last = name.rpartition("/")
    if slash and ":" in last:
        return f"{head}/{last.partition(':')[0]}"
    return name


def alias_for(image: str) -> tuple[str, str] | None:
    """The alias (source prefix, mirror prefix) that moves `image`, or None: the longest
    source prefix that is the image's repository or a parent of it, path by path."""
    aliases: dict[str, str] = settings.IKI_IMAGE_REGISTRY_ALIASES
    if not aliases:
        return None
    name, at, digest = image.partition("@")
    if not at or not DIGEST.fullmatch(digest):
        return None
    repository = _repository(name)
    covering = [old for old in aliases if repository == old or repository.startswith(f"{old}/")]
    if not covering:
        return None
    old = max(covering, key=len)
    return old, aliases[old]


def pulled(image: str) -> str:
    """The reference a machine pulls `image` by: in its mirror, by the same digest, when an
    alias covers it; otherwise `image` itself."""
    alias = alias_for(image)
    if alias is None:
        return image
    old, new = alias
    return f"{new}{image[len(old) :]}"


def named(image: str) -> str:
    """`image` as a message to an administrator names it: the reference pulled, in
    backticks, and the plugin's, when they differ."""
    found = pulled(image)
    return f"`{found}`" if found == image else f"`{found}` (the mirror of `{image}`)"
