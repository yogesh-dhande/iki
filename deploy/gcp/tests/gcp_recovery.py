"""The live recovery test's settings and its second identity (test_gcp_recovery_live.py).

The recovery run (roadmap row 62ah, ADR 0375) works in two projects as two identities: the
source deployment in IKI_GCP_PROJECT as IKI_GCP_TOKEN_COMMAND's identity, as the standard
suite does; and the recovery copies, then the deployment restored from them, in
IKI_GCP_RECOVERY_PROJECT as IKI_GCP_RECOVERY_TOKEN_COMMAND's, the recovery
administrators'. Each identity's tools have a work directory, gcloud configuration and
token of their own: nothing one does runs with the other's credentials. Names and IDs come
from the environment only, never the repository.
"""

import datetime
import os
from dataclasses import dataclass, replace

import iki_live
from test_gcp_live import Gcp, Settings

#: The recovery window, in days, the copies are kept for: the shortest the root takes,
#: since everything locked for it is left behind until it passes.
WINDOW_DAYS = 7
#: A recovery run's names start with this: the shared project's other teams see them as
#: Iki's, and the attach role is named for the run (ikic_..._recovery_attach).
PREFIX = "ikic-"


def run_name(given: str, *, new: bool) -> str:
    """The run's name: given (IKI_GCP_NAME), or ikic-<month><day><hour><minute> in UTC for a
    new run, remembered as the last recovery run for a later look (the cost report)."""
    last = iki_live.REPO / "build" / "gcp-live" / "last-recovery-run"
    if given:
        assert given.startswith(PREFIX), f"a recovery run's name starts with {PREFIX}: {given}"
        return given
    if new:
        name = PREFIX + datetime.datetime.now(datetime.UTC).strftime("%m%d%H%M")
        last.parent.mkdir(parents=True, exist_ok=True)
        last.write_text(name)
        return name
    return last.read_text().strip()


@dataclass(frozen=True)
class RecoverySettings:
    """The source's settings, and the recovery side's: its project, identity, and the name
    of the deployment restored there."""

    source: Settings
    project: str
    token_command: str
    window_days: int = WINDOW_DAYS
    #: The most the recovery side may take, from the declared incident to the plugin job
    #: passing: the recovery time objective it's measured against (A13).
    rto_hours: float = 4.0
    #: The most data a recovery may lose: the vault's PITR target (ADR 0366).
    rpo_minutes: float = 5.0

    @classmethod
    def from_env(cls, *, new: bool = False) -> "RecoverySettings":
        env = os.environ
        name = run_name(env.get("IKI_GCP_NAME", ""), new=new)
        source = replace(_source(name), cap_hours=float(env.get("IKI_GCP_CAP_HOURS", "6.5")))
        recovery = env["IKI_GCP_RECOVERY_PROJECT"]
        assert recovery != source.project, "the recovery project must be another project"
        return cls(
            source=source,
            project=recovery,
            token_command=env["IKI_GCP_RECOVERY_TOKEN_COMMAND"],
        )

    @property
    def restored(self) -> Settings:
        """The deployment restored in the recovery project: the same region (Backup and DR
        restores only to the source's), a name of its own, a work directory of its own."""
        return replace(
            self.source,
            project=self.project,
            name=f"{self.source.name}-r",
            token_command=self.token_command,
            workdir=self.source.workdir / "recovery",
        )

    @property
    def copies(self) -> Settings:
        """The recovery-copies root's: the recovery project, as the recovery identity, in
        its own work directory (its own OpenTofu state)."""
        return replace(self.restored, name=self.source.name, workdir=self.source.workdir / "copies")


def _source(name: str) -> Settings:
    """The source's settings for a new run named `name`: the standard suite's, from the
    environment, without making a name of its own."""
    previous = os.environ.get("IKI_GCP_NAME")
    os.environ["IKI_GCP_NAME"] = name
    try:
        return Settings.from_env(new=False)
    finally:
        if previous is None:
            del os.environ["IKI_GCP_NAME"]
        else:
            os.environ["IKI_GCP_NAME"] = previous


def recovery_tools(settings: Settings) -> Gcp:
    """Tools for one side: its project, its identity's token, its work directory."""
    return Gcp(settings)
