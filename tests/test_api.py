"""Integrationstests af hele flowet: HTTP → application service → domæne → database (SQLite eller PostgreSQL)."""

from __future__ import annotations

from datetime import timedelta

from tests.conftest import NOW, FakeModel, device, operator, site_body


def register(client, **kwargs) -> dict:
    response = client.post("/api/v1/sites", json=site_body(**kwargs), headers=operator())
    assert response.status_code == 201, response.text
    return response.json()


def start(client, session_id: str, cp: str, kw: float = 22, site_id: str = "VE-TEST-01"):
    return client.post(
        f"/api/v1/sites/{site_id}/sessions",
        json={"session_id": session_id, "charge_point_id": cp, "requested_kw": kw},
        headers=device(),
    )


def test_health(client):
    body = client.get("/health").json()
    assert body == {"status": "ok", "database": "ok", "environment": "test", "version": "0.1.0", "model": "fallback"}


def test_register_site_and_read_it_back(client):
    created = register(client)
    assert created["grid_capacity_kw"] == 40 and len(created["charge_points"]) == 5
    assert client.get("/api/v1/sites/VE-TEST-01", headers=operator()).json()["name"] == "Testladested"
    assert client.post("/api/v1/sites", json=site_body(), headers=operator()).status_code == 409


def test_session_flow_allocates_power_and_persists_events(client):
    register(client)
    first = start(client, "TX-1", "CP-T-01")
    assert first.status_code == 201
    assert first.json()["session"]["allocated_kw"] == 22
    second = start(client, "TX-2", "CP-T-02").json()
    assert second["site_total_allocated_kw"] == 40.0

    site = client.get("/api/v1/sites/VE-TEST-01", headers=operator()).json()
    assert {s["allocated_kw"] for s in site["active_sessions"]} == {20.0}

    stopped = client.post(
        "/api/v1/sites/VE-TEST-01/sessions/TX-1/stop", json={"energy_kwh": 14.2}, headers=device()
    ).json()
    assert stopped["status"] == "ENDED" and stopped["energy_kwh"] == 14.2

    events = client.get("/api/v1/events", params={"site_id": "VE-TEST-01", "limit": 20}, headers=operator()).json()
    types = [e["event_type"] for e in reversed(events)]
    assert types == [
        "SiteRegistered",
        "ChargingSessionStarted",
        "ChargingSessionStarted",
        "PowerReallocated",
        "ChargingSessionEnded",
        "PowerReallocated",
    ]
    ended = next(e for e in events if e["event_type"] == "ChargingSessionEnded")
    realloc_after = events[0]
    assert realloc_after["causation_id"] == ended["event_id"]  # kæden kan spores


def test_same_session_sent_twice_is_idempotent(client):
    register(client)
    assert start(client, "TX-1", "CP-T-01").status_code == 201
    again = start(client, "TX-1", "CP-T-01")
    assert again.status_code == 200 and again.json()["created"] is False
    sessions = client.get("/api/v1/sites/VE-TEST-01/sessions", headers=operator()).json()
    assert len(sessions) == 1


def test_site_at_capacity_rejects_new_session(client):
    register(client, capacity=4, charge_points=3)
    start(client, "TX-1", "CP-T-01")
    start(client, "TX-2", "CP-T-02")
    rejected = start(client, "TX-3", "CP-T-03")
    assert rejected.status_code == 409 and rejected.json()["error"] == "SiteAtCapacity"


def test_meter_values_detect_exceeded_grid_capacity_and_notify(client, notifier):
    register(client)
    start(client, "TX-1", "CP-T-01")
    start(client, "TX-2", "CP-T-02")
    client.post(
        "/api/v1/sites/VE-TEST-01/meter-values", json={"charge_point_id": "CP-T-01", "power_kw": 20}, headers=device()
    )
    result = client.post(
        "/api/v1/sites/VE-TEST-01/meter-values", json={"charge_point_id": "CP-T-02", "power_kw": 26}, headers=device()
    ).json()
    assert result["site_measured_total_kw"] == 46
    assert [e.event_type.value for e in notifier.sent] == ["GridCapacityExceeded"]


def test_fault_interrupts_session_and_is_reported(client, notifier):
    register(client)
    start(client, "TX-1", "CP-T-01")
    response = client.post(
        "/api/v1/sites/VE-TEST-01/charge-points/CP-T-01/status",
        json={"status": "FAULTED", "error_code": "GroundFailure"},
        headers=device(),
    )
    assert response.status_code == 204
    sessions = client.get("/api/v1/sites/VE-TEST-01/sessions", headers=operator()).json()
    assert sessions[0]["status"] == "INTERRUPTED"
    assert notifier.sent[-1].payload["error_code"] == "GroundFailure"
    assert start(client, "TX-2", "CP-T-01").status_code == 409


def test_forecast_with_model_creates_peak_plan_that_caps_new_sessions(make_client, clock):
    client = make_client(model=FakeModel(value=95.0))
    register(client, capacity=100, charge_points=5)
    response = client.post("/api/v1/sites/VE-TEST-01/forecasts", params={"hours": 6}, headers=operator())
    assert response.status_code == 201
    forecast = response.json()
    assert forecast["source"] == "model" and forecast["model_version"] == "test-1"
    assert len(forecast["points"]) == 6 and forecast["peak_plan"]["session_cap_kw"] == 11

    events = client.get("/api/v1/events", params={"site_id": "VE-TEST-01"}, headers=operator()).json()
    chain = {e["event_type"]: e for e in events}
    assert chain["PeakRiskDetected"]["causation_id"] == chain["LoadForecastCreated"]["event_id"]
    assert chain["PeakPlanApplied"]["causation_id"] == chain["PeakRiskDetected"]["event_id"]

    clock.now = NOW + timedelta(hours=1)  # nu er vi i en spidslasttime
    assert start(client, "TX-1", "CP-T-01").json()["session"]["allocated_kw"] == 11

    latest = client.get("/api/v1/sites/VE-TEST-01/forecasts/latest", headers=operator()).json()
    assert latest["forecast_id"] == forecast["forecast_id"]


def test_forecast_without_model_uses_fallback(client):
    register(client)
    forecast = client.post("/api/v1/sites/VE-TEST-01/forecasts", headers=operator()).json()
    assert forecast["source"] == "fallback" and forecast["peak_plan"] is None
    assert len(forecast["points"]) == 24


def test_meter_values_build_hourly_history_used_by_the_forecast(client, clock):
    register(client)
    start(client, "TX-1", "CP-T-01")
    for kw in (10, 20):
        client.post(
            "/api/v1/sites/VE-TEST-01/meter-values",
            json={"charge_point_id": "CP-T-01", "power_kw": kw},
            headers=device(),
        )
    clock.now = NOW + timedelta(weeks=1) - timedelta(hours=1)
    forecast = client.post("/api/v1/sites/VE-TEST-01/forecasts", params={"hours": 1}, headers=operator()).json()
    assert forecast["points"][0]["expected_kw"] == 15.0  # samme time for en uge siden: gennemsnit af 10 og 20


def test_input_validation(client):
    register(client)
    bad = [
        {"session_id": "TX-1", "charge_point_id": "CP-T-01", "requested_kw": -5},
        {"session_id": "x' OR '1'='1", "charge_point_id": "CP-T-01", "requested_kw": 11},
        {"session_id": "TX-1", "charge_point_id": "<script>", "requested_kw": 11},
    ]
    for body in bad:
        assert client.post("/api/v1/sites/VE-TEST-01/sessions", json=body, headers=device()).status_code == 422
    future = (NOW + timedelta(hours=2)).isoformat()
    response = client.post(
        "/api/v1/sites/VE-TEST-01/sessions",
        headers=device(),
        json={"session_id": "TX-9", "charge_point_id": "CP-T-01", "requested_kw": 11, "started_at": future},
    )
    assert response.status_code == 422


def test_unknown_site_is_404(client):
    assert client.get("/api/v1/sites/VE-NOPE-01", headers=operator()).status_code == 404
    assert start(client, "TX-1", "CP-T-01", site_id="VE-NOPE-01").status_code == 404
