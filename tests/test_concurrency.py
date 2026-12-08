"""Samtidighed: to instanser, der ændrer samme ladested, må ikke tilsammen bryde kapacitetsinvarianten."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.model import Power
from app.persistence import SqlSiteRepository
from app.service import ConcurrencyConflict
from tests.conftest import operator, site_body

T0 = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)


def test_optimistic_locking_detects_concurrent_change(client):
    client.post("/api/v1/sites", json=site_body(capacity=40), headers=operator())
    factory = client.app.state.session_factory
    with factory() as session_a, factory() as session_b:
        repo_a, repo_b = SqlSiteRepository(session_a), SqlSiteRepository(session_b)
        site_a, site_b = repo_a.get("VE-TEST-01"), repo_b.get("VE-TEST-01")  # begge læser version 1

        site_b.start_session("TX-B", "CP-T-02", Power(22), T0)
        repo_b.save(site_b)
        repo_b.commit()  # instans B når først: version 2

        site_a.start_session("TX-A", "CP-T-01", Power(22), T0)  # A tror stadig, at kapaciteten er ledig
        with pytest.raises(ConcurrencyConflict):
            repo_a.save(site_a)
            repo_a.commit()


def test_service_retries_after_conflict_and_keeps_the_invariant(client):
    """Efter en konflikt læser servicen den nye tilstand og fordeler igen, så summen holder."""
    client.post("/api/v1/sites", json=site_body(capacity=40), headers=operator())
    factory = client.app.state.session_factory
    with factory() as session_b:
        repo_b = SqlSiteRepository(session_b)
        site_b = repo_b.get("VE-TEST-01")
        site_b.start_session("TX-B", "CP-T-02", Power(22), T0)
        repo_b.save(site_b)
        repo_b.commit()

    from tests.conftest import device

    response = client.post(
        "/api/v1/sites/VE-TEST-01/sessions",
        json={"session_id": "TX-A", "charge_point_id": "CP-T-01", "requested_kw": 22},
        headers=device(),
    )
    assert response.json()["site_total_allocated_kw"] == 40.0
