"""Check the configured live fixture reserve and retain short WAL samples for diagnosis."""

from collections.abc import Callable
from datetime import timedelta

from iki_server.core.recovery_standby import MIB, WalReserve


def check_wal_reserve(
    record: Callable[..., None],
    *,
    configured_mib: int,
    effective_bytes: int,
    sample_bytes: int,
    sample_seconds: float,
    provider_min_mib: int,
    provider_max_mib: int,
) -> None:
    """Prove the applied setting independently of the short, switch-prone sample."""
    seed_and_retry = timedelta(hours=3)
    inputs = {
        "busiest_72h_bytes": 0,
        "planned_bytes_per_second": int(sample_bytes / sample_seconds),
        "burst_bytes": 16 * MIB,
        "checkpoint_bytes": 16 * MIB,
        "provider_min_mib": provider_min_mib,
        "provider_max_mib": provider_max_mib,
    }
    projection = None
    refusal = None
    try:
        projection = WalReserve.plan(forecast_seed_and_retry=seed_and_retry, **inputs).slot_keep_mib
    except ValueError as error:
        if str(error) != "The publisher's WAL limit cannot cover the required recovery reserve.":
            raise
        refusal = str(error)

    record(
        "WAL reserve inputs and sample",
        "observed",
        configured_mib=configured_mib,
        effective_bytes=effective_bytes,
        sample_bytes=sample_bytes,
        sample_seconds=sample_seconds,
        planner_inputs={
            **inputs,
            "forecast_seed_and_retry_seconds": int(seed_and_retry.total_seconds()),
        },
        sampled_plan_mib=projection,
        sample_plan_refusal=refusal,
        sample_exceeds_configured=projection is None or projection > configured_mib,
    )
    if effective_bytes != configured_mib * MIB:
        raise AssertionError(
            f"The effective WAL reserve is {effective_bytes} bytes; "
            f"the fixture configured {configured_mib * MIB} bytes."
        )
    record("configured WAL reserve effective", "passed", reserve_mib=configured_mib)
