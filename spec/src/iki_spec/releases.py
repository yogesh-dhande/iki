"""Iki releases, plugin requirements (ADR 0095) and deprecation windows (ADR 0411)."""

from __future__ import annotations

import re
from collections.abc import Iterable

_PART = re.compile(r"\s*(==|!=|>=|<=|>|<)\s*([0-9]+(?:\.[0-9]+){0,2})\s*")
_RELEASE = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}")


def release(version: str) -> tuple[int, int, int]:
    """A version's release numbers: ``0.2`` is (0, 2, 0), and so is ``0.2.0.dev3``.

    A build of Iki counts as the release it leads to, so a plugin made against what's
    coming loads on the builds before it.
    """
    match = _RELEASE.match(version.strip())
    if match is None:
        raise ValueError(f"{version!r} isn't a version")
    major, minor, patch = (*(int(n) for n in match.group(0).split(".")), 0, 0)[:3]
    return major, minor, patch


def deprecation_lines(since: str, lts_lines: Iterable[str]) -> list[tuple[int, int]]:
    """The first line keeps the deprecated form. Removal can start at the second."""
    start = release(since)[:2]
    return sorted({line for version in lts_lines if (line := release(version)[:2]) >= start})


def removal_problem(
    deprecated_in: str, removed_in: str, lts_lines: Iterable[str], *, planned: bool = False
) -> str | None:
    """A form stays on the first LTS line shipping its notice and all its fixes.

    For a planned removal, only reject releases the lines so far already rule out.
    """
    since = release(deprecated_in)[:2]
    removed = release(removed_in)[:2]
    if removed <= since:
        return f"it goes in a release after {deprecated_in}, which deprecated it"
    lines = deprecation_lines(deprecated_in, lts_lines)
    if not lines:
        return None if planned else f"no LTS line includes its deprecation in {deprecated_in} yet"
    first = lines[0]
    keeps = ".".join(map(str, first))
    if len(lines) == 1:
        if planned and removed > first:
            return None
        return f"the LTS line {keeps} keeps it, and no later LTS line has started"
    after = lines[1]
    if removed < after:
        upto = ".".join(map(str, after))
        return f"the LTS line {keeps} keeps it: it goes in {upto} at the earliest"
    return None


def iki() -> str:
    """This Iki's release, as plugins compare it: ``0.1.0`` for ``0.1.0.dev0``."""
    from iki_spec import __version__

    return ".".join(map(str, release(__version__)))


def fits(requirement: str, version: str | None = None) -> bool:
    """Whether Iki at ``version`` (this one if None) is a release ``requirement`` allows."""
    have = release(version or iki())
    for part in requirement.split(","):
        match = _PART.fullmatch(part)
        if match is None:
            raise ValueError(f"{requirement!r} isn't a list of comparisons with releases")
        op, want = match.group(1), release(match.group(2))
        ok = {
            "==": have == want,
            "!=": have != want,
            ">=": have >= want,
            "<=": have <= want,
            ">": have > want,
            "<": have < want,
        }[op]
        if not ok:
            return False
    return True


def lowest(requirement: str) -> tuple[int, int, int] | None:
    """The oldest release ``requirement`` allows, or None if it allows none.

    The releases a list of comparisons allows are runs between its bounds, so the oldest
    is the first release, a bound, or the release just after one.
    """
    bounds = []
    for part in requirement.split(","):
        match = _PART.fullmatch(part)
        if match is None:
            raise ValueError(f"{requirement!r} isn't a list of comparisons with releases")
        bounds.append(release(match.group(2)))
    candidates = {(0, 0, 0), *bounds, *((a, b, c + 1) for a, b, c in bounds)}
    allowed = [c for c in candidates if fits(requirement, ".".join(map(str, c)))]
    return min(allowed) if allowed else None


def admits_before(requirement: str, version: str) -> bool:
    """Whether ``requirement`` admits a release earlier than ``version``.

    A plugin whose ``iki:`` does can't use a manifest key ``version`` added (ADR 0293):
    it says it loads on a release that doesn't know the key. Only the lower bounds
    matter: ``>=0.3`` and ``==0.3`` admit nothing before 0.3, ``>0.2`` admits 0.2.1, and
    a range with no lower bound admits 0.0.0.
    """
    want = release(version)
    earliest = (0, 0, 0)
    for part in requirement.split(","):
        match = _PART.fullmatch(part)
        if match is None:
            raise ValueError(f"{requirement!r} isn't a list of comparisons with releases")
        op, bound = match.group(1), release(match.group(2))
        if op in (">=", "=="):
            earliest = max(earliest, bound)
        elif op == ">":
            earliest = max(earliest, (bound[0], bound[1], bound[2] + 1))
    return earliest < want
