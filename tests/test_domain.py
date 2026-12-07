"""Unit tests af forretningsreglerne i aggregatet Site (uden database og web-framework)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.errors import ChargePointNotFound, ChargePointUnavailable, InvalidValue, SessionNotFound, SiteAtCapacity
from app.domain.events import EventType
from app.domain.model import (
    MIN_SESSION_POWER,
    ChargePoint,
    ChargePointStatus,
    Energy,
    Location,
    PeakPlan,
    Power,
    SessionStatus,
    Site,
    SiteType,
    fair_share,
)

T0 = datetime(2026, 12, 7, 17, 0, tzinfo=UTC)


def make_site(capacity: float = 40, charge_points: int = 5, max_kw: float = 22) -> Site:
    site = Site.register(
        "VE-TEST-01",
        "Testladested",
        "C-999",
        SiteType.RESIDENTIAL,
        Power(capacity),
        Location(55.67, 12.57),
        [ChargePoint(f"CP-{i}", Power(max_kw)) for i in range(1, charge_points + 1)],
    )
    site.pull_events()
    return site


def types(site: Site) -> list[str]:
    return [e.event_type.value for e in site.pull_events()]


# --- Fordelingsreglen (water-filling) ---------------------------------------------------


def test_fair_share_never_exceeds_capacity_or_demand():
    rng = random.Random(1)
    for _ in range(500):
        demands = {f"S{i}": rng.uniform(1.4, 50) for i in range(rng.randint(1, 20))}
        capacity = rng.uniform(1.4, 400)
        allocation = fair_share(demands, capacity)
        assert sum(allocation.values()) <= capacity + 1e-9
        assert all(allocation[s] <= demands[s] + 1e-9 for s in demands)


def test_fair_share_gives_small_demands_in_full_and_splits_the_rest():
    assert fair_share({"a": 5, "b": 30, "c": 30}, 45) == {"a": 5, "b": 20.0, "c": 20.0}


# --- Invariant 1 og 2: kapacitet og minimumseffekt -----------------------------------------


def test_first_session_gets_what_it_asks_for():
    site = make_site()
    session = site.start_session("S1", "CP-1", Power(11), T0)
    assert session.allocated.kw == 11
    assert types(site) == ["ChargingSessionStarted"]


def test_new_session_shares_capacity_and_reallocates_others():
    site = make_site(capacity=40)
    site.start_session("S1", "CP-1", Power(22), T0)
    site.start_session("S2", "CP-2", Power(22), T0)
    assert {s.allocated.kw for s in site.sessions.values()} == {20.0}
    assert site.total_allocated() <= 40
    assert types(site) == ["ChargingSessionStarted", "ChargingSessionStarted", "PowerReallocated"]


def test_total_allocation_never_exceeds_grid_capacity():
    site = make_site(capacity=40, charge_points=20)
    for i in range(1, 21):
        try:
            site.start_session(f"S{i}", f"CP-{i}", Power(22), T0)
        except SiteAtCapacity:
            break
        assert site.total_allocated() <= site.grid_capacity.kw
        assert all(s.allocated.kw >= MIN_SESSION_POWER.kw for s in site.sessions.values())


def test_session_is_rejected_when_minimum_power_cannot_be_given():
    site = make_site(capacity=4, charge_points=3)
    site.start_session("S1", "CP-1", Power(11), T0)
    site.start_session("S2", "CP-2", Power(11), T0)
    with pytest.raises(SiteAtCapacity):
        site.start_session("S3", "CP-3", Power(11), T0)
    assert "S3" not in site.sessions
    assert site.charge_points["CP-3"].status is ChargePointStatus.AVAILABLE


def test_ending_a_session_frees_power_for_the_others():
    site = make_site(capacity=40)
    for i in (1, 2, 3):
        site.start_session(f"S{i}", f"CP-{i}", Power(22), T0)
    ended = site.end_session("S1", Energy(12.3), T0 + timedelta(hours=2))
    assert ended.status is SessionStatus.ENDED
    assert ended.duration_minutes() == 120
    assert {s.allocated.kw for s in site.sessions.values()} == {20.0}
    assert site.charge_points["CP-1"].status is ChargePointStatus.AVAILABLE


def test_ending_unknown_session_is_an_error():
    with pytest.raises(SessionNotFound):
        make_site().end_session("FINDES-IKKE", Energy(1), T0)


# --- Invariant 3: én session pr. ladestander, ingen session på en stander i fejl ----------------


def test_starting_the_same_session_twice_is_idempotent():
    site = make_site()
    first = site.start_session("S1", "CP-1", Power(11), T0)
    again = site.start_session("S1", "CP-1", Power(11), T0)
    assert again is first
    assert types(site) == ["ChargingSessionStarted"]


def test_busy_charge_point_cannot_start_another_session():
    site = make_site()
    site.start_session("S1", "CP-1", Power(11), T0)
    with pytest.raises(ChargePointUnavailable):
        site.start_session("S2", "CP-1", Power(11), T0)


def test_faulted_charge_point_interrupts_session_and_blocks_new_ones():
    site = make_site(capacity=40)
    site.start_session("S1", "CP-1", Power(22), T0)
    site.start_session("S2", "CP-2", Power(22), T0)
    site.pull_events()
    site.report_fault("CP-1", "GroundFailure", T0 + timedelta(minutes=30))
    interrupted = site.take_interrupted()
    assert interrupted.status is SessionStatus.INTERRUPTED
    assert site.sessions["S2"].allocated.kw == 22  # den frigjorte effekt går til den anden bil
    assert types(site) == ["ChargePointFaulted", "PowerReallocated"]
    with pytest.raises(ChargePointUnavailable):
        site.start_session("S3", "CP-1", Power(11), T0)


def test_recovery_reports_downtime():
    site = make_site()
    site.report_fault("CP-1", "OverCurrent", T0)
    site.pull_events()
    site.report_recovered("CP-1", T0 + timedelta(hours=3))
    events = site.pull_events()
    assert events[0].event_type is EventType.CHARGE_POINT_RECOVERED
    assert events[0].payload["downtime_minutes"] == 180


def test_unknown_charge_point_is_an_error():
    with pytest.raises(ChargePointNotFound):
        make_site().start_session("S1", "CP-99", Power(11), T0)


# --- Målinger og overskridelse af nettilslutningen ---------------------------------------------


def test_grid_capacity_exceeded_is_raised_once_per_exceedance():
    site = make_site(capacity=40)
    site.start_session("S1", "CP-1", Power(22), T0)
    site.start_session("S2", "CP-2", Power(22), T0)
    site.pull_events()
    site.register_meter_value("CP-1", Power(20), T0)
    assert site.register_meter_value("CP-2", Power(25), T0) == 45  # en stander overholder ikke grænsen
    site.register_meter_value("CP-2", Power(24), T0)
    assert types(site) == ["GridCapacityExceeded"]
    site.register_meter_value("CP-2", Power(19), T0)
    assert site.capacity_exceeded is False


# --- Spidslastplan ------------------------------------------------------------------------------


def test_peak_plan_caps_power_per_session_in_peak_hours_only():
    site = make_site(capacity=100)
    plan = PeakPlan(peak_hours=(T0,), session_cap=Power(11), reason="test")
    site.apply_peak_plan(plan, T0 - timedelta(hours=1))
    in_peak = site.start_session("S1", "CP-1", Power(22), T0 + timedelta(minutes=10))
    assert in_peak.allocated.kw == 11
    after_peak = site.start_session("S2", "CP-2", Power(22), T0 + timedelta(hours=1, minutes=5))
    assert after_peak.allocated.kw == 22


def test_lifting_the_plan_restores_full_power():
    site = make_site(capacity=100)
    site.apply_peak_plan(PeakPlan((T0,), Power(11), "test"), T0)
    site.start_session("S1", "CP-1", Power(22), T0)
    site.lift_peak_plan(T0)
    assert site.sessions["S1"].allocated.kw == 22
    assert "PeakPlanLifted" in types(site)


# --- Value objects og registrering ---------------------------------------------------------------


@pytest.mark.parametrize("kw", [-1, float("nan"), float("inf")])
def test_power_must_be_finite_and_non_negative(kw):
    with pytest.raises(InvalidValue):
        Power(kw)


def test_location_must_be_on_earth():
    with pytest.raises(InvalidValue):
        Location(95, 12)


def test_site_needs_unique_charge_points():
    with pytest.raises(InvalidValue):
        Site.register(
            "VE-X-01",
            "x",
            "C-1",
            SiteType.PUBLIC,
            Power(50),
            Location(55, 12),
            [ChargePoint("CP-1", Power(22)), ChargePoint("CP-1", Power(22))],
        )
