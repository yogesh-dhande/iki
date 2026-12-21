"""A short WAL sample may include a switch without changing the planned fixture reserve."""

from datetime import timedelta
from unittest.mock import Mock

import pytest
from standby_wal_reserve import check_wal_reserve

from iki_server.core.recovery_standby import MIB, WalReserve

# The exact local replay of the AWS PG18 harness with a WAL switch.
SAMPLE_BYTES = 9_022_184
SAMPLE_SECONDS = 20.0519
REFUSAL = "The publisher's WAL limit cannot cover the required recovery reserve."


def test_the_production_planner_refuses_the_switch_inflated_declared_rate() -> None:
    with pytest.raises(ValueError, match=REFUSAL):
        WalReserve.plan(
            busiest_72h_bytes=0,
            planned_bytes_per_second=round(SAMPLE_BYTES / SAMPLE_SECONDS),
            forecast_seed_and_retry=timedelta(hours=3),
            burst_bytes=16 * MIB,
            checkpoint_bytes=16 * MIB,
            provider_min_mib=1,
            provider_max_mib=100 * 1024,
        )


@pytest.mark.parametrize(
    ("configured", "minimum", "maximum", "expected_refusal"),
    [
        (4096, 1, 100 * 1024, REFUSAL),
        (102_400, 102_400, 10_485_760, None),
    ],
)
def test_switch_sample_does_not_override_the_requested_reserve(
    configured: int, minimum: int, maximum: int, expected_refusal: str | None
) -> None:
    record = Mock()

    check_wal_reserve(
        record,
        configured_mib=configured,
        effective_bytes=configured * MIB,
        sample_bytes=SAMPLE_BYTES,
        sample_seconds=SAMPLE_SECONDS,
        provider_min_mib=minimum,
        provider_max_mib=maximum,
    )

    observed, passed = record.call_args_list
    assert observed.args == ("WAL reserve inputs and sample", "observed")
    assert observed.kwargs["configured_mib"] == configured
    assert observed.kwargs["effective_bytes"] == configured * MIB
    assert observed.kwargs["sample_bytes"] == SAMPLE_BYTES
    assert observed.kwargs["sample_seconds"] == SAMPLE_SECONDS
    assert observed.kwargs["sample_plan_refusal"] == expected_refusal
    assert observed.kwargs["sample_exceeds_configured"] is True
    assert passed.args == ("configured WAL reserve effective", "passed")


def test_the_receipt_records_both_operands_before_refusing_a_setting_mismatch() -> None:
    record = Mock()
    with pytest.raises(AssertionError, match="fixture configured"):
        check_wal_reserve(
            record,
            configured_mib=4096,
            effective_bytes=1024 * MIB,
            sample_bytes=SAMPLE_BYTES,
            sample_seconds=SAMPLE_SECONDS,
            provider_min_mib=1,
            provider_max_mib=100 * 1024,
        )
    record.assert_called_once()
    assert record.call_args.kwargs["configured_mib"] == 4096
    assert record.call_args.kwargs["effective_bytes"] == 1024 * MIB
