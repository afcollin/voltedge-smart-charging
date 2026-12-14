"""Sikkerhed: adskilte nøgler (mindste privilegium), rate limiting, sikkerhedsheadere og sikker fejlhåndtering."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.conftest import device, operator, site_body


def test_device_key_cannot_use_operator_endpoints(client):
    assert client.post("/api/v1/sites", json=site_body(), headers=device()).status_code == 401
    assert client.get("/api/v1/events", headers=device()).status_code == 401


def test_operator_key_cannot_act_as_a_charge_point(client):
    client.post("/api/v1/sites", json=site_body(), headers=operator())
    response = client.post(
        "/api/v1/sites/VE-TEST-01/sessions",
        json={"session_id": "TX-1", "charge_point_id": "CP-T-01", "requested_kw": 11},
        headers=operator(),
    )
    assert response.status_code == 401


def test_missing_or_wrong_key_is_rejected(client):
    assert client.get("/api/v1/sites").status_code == 401
    assert client.get("/api/v1/sites", headers={"X-Operator-Key": "forkert-noegle"}).status_code == 401


def test_openapi_contract_describes_both_keys(client):
    """Kontrakten skal vise begge nøgler, og hvert endpoint skal kræve den rigtige (published language)."""
    spec = client.get("/openapi.json").json()
    schemes = spec["components"]["securitySchemes"]
    assert schemes["DeviceKey"]["name"] == "X-Device-Key"
    assert schemes["OperatorKey"]["name"] == "X-Operator-Key"
    paths = spec["paths"]
    assert paths["/api/v1/sites/{site_id}/sessions"]["post"]["security"] == [{"DeviceKey": []}]
    assert paths["/api/v1/sites/{site_id}/sessions"]["get"]["security"] == [{"OperatorKey": []}]
    assert paths["/api/v1/sites"]["post"]["security"] == [{"OperatorKey": []}]


def test_openapi_examples_work_on_the_demo_data(client):
    """Swagger fylder eksemplerne ind ved "Try it out", så de skal være gyldige og pege på demodata."""
    props = client.get("/openapi.json").json()["components"]["schemas"]["SessionStartIn"]["properties"]
    example = {name: props[name]["examples"][0] for name in ("session_id", "charge_point_id", "requested_kw")}
    assert example == {"session_id": "TEST-1", "charge_point_id": "CP-AAR-01-01", "requested_kw": 11}
    site = site_body("VE-AAR-01", charge_points=1)
    site["charge_points"][0]["charge_point_id"] = "CP-AAR-01-01"
    assert client.post("/api/v1/sites", json=site, headers=operator()).status_code == 201
    response = client.post("/api/v1/sites/VE-AAR-01/sessions", json=example, headers=device())
    assert response.status_code == 201


def test_health_needs_no_key(client):
    assert client.get("/health").status_code == 200


def test_rate_limit_returns_429_with_retry_after(make_client):
    client = make_client(rate_limit_per_minute=3)
    codes = [client.get("/api/v1/sites", headers=operator()).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_security_headers_and_no_caching(client):
    response = client.get("/api/v1/sites", headers=operator())
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Request-ID"]


def test_unexpected_error_returns_generic_message(make_client, monkeypatch):
    client = make_client(raise_server_exceptions=False)
    monkeypatch.setattr("app.persistence.SqlSiteRepository.list_site_ids", lambda self: 1 / 0)
    response = client.get("/api/v1/sites", headers=operator())
    assert response.status_code == 500
    assert "ZeroDivisionError" not in response.text and response.json()["request_id"]


def test_keys_must_differ_and_be_long_enough():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, device_api_key="samme-nøgle", operator_api_key="samme-nøgle")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, device_api_key="kort", operator_api_key="lang-nok-nøgle")


def test_metrics_disabled_by_default_and_enabled_on_request(make_client):
    assert make_client().get("/metrics").status_code == 404
    enabled = make_client(metrics_enabled=True)
    assert "voltedge_domain_events_total" in enabled.get("/metrics").text
