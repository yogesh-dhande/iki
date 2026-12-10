"""Recovery standby WAL sizing and evidence for a quiet-window seed (ADR 0377)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
from struct import Struct

MIB = 1024**2
MINIMUM_OUTAGE = timedelta(hours=72)
COMMIT_MESSAGE = Struct("!cBQQq")
PG_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class WalReserve:
    """Source storage needed for its logical slot and checkpoint overshoot."""

    slot_keep_mib: int
    source_headroom_bytes: int
    horizon: timedelta

    @classmethod
    def plan(
        cls,
        *,
        busiest_72h_bytes: int,
        planned_bytes_per_second: int,
        forecast_seed_and_retry: timedelta,
        burst_bytes: int,
        checkpoint_bytes: int,
        provider_min_mib: int,
        provider_max_mib: int,
    ) -> "WalReserve":
        """Keep enough WAL for the outage horizon at the greater planned or measured rate."""
        if (
            min(busiest_72h_bytes, planned_bytes_per_second, burst_bytes, checkpoint_bytes) < 0
            or not 0 < provider_min_mib <= provider_max_mib
        ):
            raise ValueError(
                "The WAL reserve needs nonnegative measurements and valid flag limits."
            )
        horizon = max(MINIMUM_OUTAGE, forecast_seed_and_retry)
        rate = max(
            planned_bytes_per_second,
            ceil(busiest_72h_bytes / MINIMUM_OUTAGE.total_seconds()),
        )
        projected = ceil(rate * horizon.total_seconds()) + burst_bytes + checkpoint_bytes
        keep_mib = max(provider_min_mib, (projected + MIB - 1) // MIB)
        if keep_mib > provider_max_mib:
            raise ValueError(
                "The publisher's WAL limit cannot cover the required recovery reserve."
            )
        return cls(keep_mib, keep_mib * MIB + checkpoint_bytes, horizon)

    def alert(self, retained_bytes: int) -> str | None:
        """Report the action needed at 50% and 75% of the configured reserve."""
        keep_bytes = self.slot_keep_mib * MIB
        if retained_bytes * 4 >= keep_bytes * 3:
            return "critical"
        if retained_bytes * 2 >= keep_bytes:
            return "warning"
        return None


@dataclass(frozen=True)
class SeedCommit:
    """An authoritative published commit, with its source-clock and pgoutput positions."""

    marker: str
    committed_at: datetime
    commit_lsn: int
    end_lsn: int

    def __post_init__(self) -> None:
        if self.committed_at.utcoffset() is None or not 0 <= self.commit_lsn < self.end_lsn:
            raise ValueError(
                "A recovery marker needs a source timestamp and ordered WAL positions."
            )


@dataclass(frozen=True)
class SeedBoundary:
    """Two adjacent published commits around a point-in-time restore target."""

    before: SeedCommit
    after: SeedCommit
    restore_at: datetime
    slot_consistent_lsn: int

    @classmethod
    def choose(
        cls,
        before: SeedCommit,
        after: SeedCommit,
        *,
        slot_consistent_lsn: int,
        max_clock_error: timedelta,
    ) -> "SeedBoundary":
        """Find a whole UTC second sandwiched safely between the two published commits."""
        if before.end_lsn > after.commit_lsn or slot_consistent_lsn > before.commit_lsn:
            raise ValueError("The seed's logical slot and markers do not form an ordered boundary.")
        if max_clock_error < timedelta():
            raise ValueError("The seed's clock error bound cannot be negative.")
        precision = timedelta(seconds=1)
        safe_start = before.committed_at.astimezone(UTC) + max_clock_error + precision
        safe_end = after.committed_at - max_clock_error - precision
        restore_at = safe_start.replace(microsecond=0)
        if restore_at < safe_start:
            restore_at += precision
        if restore_at >= safe_end:
            raise ValueError("The quiet window is too short for a safe point-in-time restore.")
        return cls(before, after, restore_at, slot_consistent_lsn)

    @property
    def origin_lsn(self) -> int:
        """Start logical apply after the included marker transaction."""
        return self.before.end_lsn

    def verify(self, *, restored_markers: set[str], first_applied: SeedCommit) -> None:
        """Refuse the wrong restore point, or a stream that skipped or replayed a commit."""
        if self.before.marker not in restored_markers or self.after.marker in restored_markers:
            raise ValueError("The restored database does not contain the quiet-window boundary.")
        if first_applied != self.after:
            raise ValueError("The first applied transaction does not match the post-seed marker.")


def pg_lsn(value: str) -> int:
    """Turn PostgreSQL's two hexadecimal WAL-location halves into an integer."""
    high, low = value.split("/")
    return (int(high, 16) << 32) | int(low, 16)


def format_lsn(value: int) -> str:
    return f"{value >> 32:X}/{value & 0xFFFFFFFF:X}"


def decode_commit(marker: str, message: bytes) -> SeedCommit:
    """Read the pgoutput commit and end positions and the publisher's clock."""
    tag, _, commit_lsn, end_lsn, micros = COMMIT_MESSAGE.unpack(message)
    if tag != b"C":
        raise ValueError("The seed record is not a logical replication Commit message.")
    committed_at = PG_EPOCH + timedelta(microseconds=micros)
    return SeedCommit(marker, committed_at, commit_lsn, end_lsn)
