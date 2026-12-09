"""Tests af datageneratoren (data/generate.py): fejl på en ladestander og afbrudte sessioner (issue #15)."""

import random
from datetime import UTC, datetime, timedelta

from data import generate
from data.generate import Car, ChargerState, interrupted_by_fault

HOUR = datetime(2025, 3, 29, 12, 0, tzinfo=UTC)


def _car(plug_in: datetime, fault_until: datetime) -> Car:
    charger = ChargerState("CP-TEST-01", "Alfa", 22.0, fault_until=fault_until)
    return Car("S-TEST-000001", charger, plug_in, plug_in + timedelta(hours=2), 11.0, 20.0, "app")


def test_bil_der_ankommer_efter_rettet_fejl_afbrydes_ikke():
    # Fejlen sluttede 12.20, bilen satte i 12.30: før rettelsen fik den sluttid 12.00
    car = _car(plug_in=HOUR + timedelta(minutes=30), fault_until=HOUR + timedelta(minutes=20))
    assert not interrupted_by_fault(car, HOUR)


def test_fejl_efter_at_bilen_er_sat_i_afbryder_sessionen():
    car = _car(plug_in=HOUR - timedelta(minutes=20), fault_until=HOUR + timedelta(hours=6))
    assert interrupted_by_fault(car, HOUR)


def test_gammel_fejl_afbryder_ikke():
    car = _car(plug_in=HOUR - timedelta(minutes=20), fault_until=HOUR - timedelta(hours=1))
    assert not interrupted_by_fault(car, HOUR)


def test_ingen_session_slutter_foer_den_starter():
    """Simulerer et helt ladested (ca. 1 sekund) og tjekker invarianten i sessions.csv."""
    sessions, hourly, faults, charge_points = [], [], [], []
    site = generate.SITES[0]
    generate.simulate_site(random.Random(42), site, {}, sessions, hourly, faults, charge_points, 3.95)
    assert sessions and faults
    wrong = [s[0] for s in sessions if datetime.fromisoformat(s[4]) < datetime.fromisoformat(s[3])]
    assert wrong == []
