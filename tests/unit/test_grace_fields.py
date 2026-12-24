"""Offline grace with clock-rollback guard (AT-8) and field-class redaction (RT-07)."""

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shasmi.core.problems import ShasmiError
from shasmi.platform.authz.fields import redact, redact_rows
from shasmi.platform.offline_grace import GraceState, check_offline, grace_until

T0 = datetime(2026, 12, 20, 9, tzinfo=UTC)


def test_grace_window_and_cap() -> None:
    assert grace_until(T0, 7) == T0 + timedelta(days=7)
    assert grace_until(T0, 60) == T0 + timedelta(days=14)
    st0 = GraceState(grace_until(T0, 7), T0)
    st1 = check_offline(st0, T0 + timedelta(days=3))
    assert st1.last_seen_max == T0 + timedelta(days=3)
    with pytest.raises(ShasmiError):
        check_offline(st1, T0 + timedelta(days=7))  # time is up
    with pytest.raises(ShasmiError):
        check_offline(st1, T0 + timedelta(days=1))  # clock moved back
    check_offline(st1, T0 + timedelta(days=3) - timedelta(minutes=2))  # small correction is fine
    with pytest.raises(ShasmiError):
        check_offline(GraceState(T0 + timedelta(days=1), T0, revoked=True), T0)
    with pytest.raises(ShasmiError):
        check_offline(GraceState(grace_until(T0, 0), T0), T0)  # 0 days: no offline use


@given(st.lists(st.integers(min_value=-3 * 24 * 60, max_value=24 * 60), max_size=20))
def test_no_clock_sequence_extends_the_window(steps: list[int]) -> None:
    state = GraceState(grace_until(T0, 7), T0)
    now = T0
    for minutes in steps:
        now += timedelta(minutes=minutes)
        try:
            state = check_offline(state, now)
        except ShasmiError:
            continue
        assert now < state.grace_until and state.last_seen_max < state.grace_until


def test_redaction_drops_unheld_classes() -> None:
    classes = {"net_unit_rate": "NET_COST", "markup": "MARGIN"}
    row = {"id": 1, "gross_unit_rate": "12", "net_unit_rate": "9", "markup": "3"}
    assert redact(row, classes, frozenset({"NET_COST"})) == {
        "id": 1,
        "gross_unit_rate": "12",
        "net_unit_rate": "9",
    }
    assert redact_rows([row], classes, frozenset()) == [{"id": 1, "gross_unit_rate": "12"}]
