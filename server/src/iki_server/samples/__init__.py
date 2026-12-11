"""Sample data to try Iki with (ADR 0360): public measurements in a project of their own.

``iki-server load_samples`` loads a sample, and the one-machine installer and the dev
cluster both run it, so there is one seed and one copy of its data (``data/``). Each
sample is a project in a registry named for it, which no team is offered for new
projects, so it never appears when someone makes one; the person archives the project
like any other when they're done with it.

A service account, "Sample data", writes every sample record, so none is attributed to
a person. Choosing how a project's notebook entries are reviewed is a person's act (ADR
0370), so a sample's notebook entries wait for its person: the personal installation's
owner, once they've set up their passkey (:func:`add_owner`), or the Org Admin a load is
run for. Until then a load leaves the project with its files and records and says so.
Loading again changes nothing that's there and finishes what isn't.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project
    from iki_server.samples.loading import Loaded

__all__ = ["add_owner", "is_sample", "load"]


def load(key: str = "", *, for_user: User | None = None) -> Loaded:
    """Loads a sample, or finishes loading it (``loading.load``)."""
    from iki_server.samples import loading

    return loading.load(key or loading.DEFAULT, for_user=for_user)


def add_owner(user: User) -> None:
    """Finishes every sample for the personal owner who has just set up their passkey,
    once their setup has committed (``loading.add_owner``)."""
    from iki_server.samples import loading

    loading.add_owner(user)


def is_sample(project: Project) -> bool:
    """Whether ``project`` is a sample's (``loading.is_sample``): samples stay where they were
    loaded, so a sample's project isn't exported whole (ADR 0378)."""
    from iki_server.samples import loading

    return loading.is_sample(project)
