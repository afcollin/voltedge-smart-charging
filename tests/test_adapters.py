"""Adaptere: seed af demodata, indlæsning af ML-modellen, vejrdata og notifikation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import joblib

from app.domain.events import DomainEvent, EventType
from app.domain.forecasting import FEATURES
from app.domain.model import Location
from app.ml_adapter import load_model
from app.notifier import WebhookNotifier, format_message
from app.weather import ClimateNormalWeather, OpenMeteoWeather
from tests.conftest import NOW, operator

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo"


class LinearStub:
    """Minimal 'model' med predict(), så testen ikke afhænger af en trænet scikit-learn-model."""

    def predict(self, rows):
        return [row[FEATURES.index("hour")] for row in rows]


def test_seed_loads_demo_sites_and_recent_history(make_client):
    client = make_client(seed_demo_data=True, demo_data_dir=str(DEMO))
    sites = client.get("/api/v1/sites", headers=operator()).json()
    assert len(sites) == 6
    forecast = client.post("/api/v1/sites/VE-CPH-02/forecasts", headers=operator()).json()
    assert forecast["source"] == "fallback"
    assert max(p["expected_kw"] for p in forecast["points"]) > 20  # historikken er flyttet tæt på nu


def test_seed_does_nothing_when_database_has_data(make_client):
    make_client(seed_demo_data=True, demo_data_dir=str(DEMO))
    second = make_client(seed_demo_data=True, demo_data_dir=str(DEMO))
    assert len(second.get("/api/v1/sites", headers=operator()).json()) == 6


def test_model_bundle_is_loaded_and_used(tmp_path):
    path = tmp_path / "model.joblib"
    joblib.dump({"pipeline": LinearStub(), "version": "lf-test", "features": list(FEATURES)}, path)
    model = load_model(path)
    assert model.version == "lf-test"
    assert model.predict([[float(i) for i in range(len(FEATURES))]]) == [0.0]


def test_missing_or_mismatching_model_gives_fallback(tmp_path):
    assert load_model(tmp_path / "findes-ikke.joblib") is None
    path = tmp_path / "model.joblib"
    joblib.dump({"pipeline": LinearStub(), "version": "x", "features": ["hour"]}, path)
    assert load_model(path) is None


def test_climate_normals_are_cold_in_winter_and_warm_in_summer():
    weather = ClimateNormalWeather()
    january = weather.temperatures(Location(55.7, 12.6), [datetime(2026, 1, 15, 14, tzinfo=UTC)])
    july = weather.temperatures(Location(55.7, 12.6), [datetime(2026, 7, 15, 14, tzinfo=UTC)])
    assert january[0] < 6 < july[0]


def test_open_meteo_falls_back_when_the_api_fails(monkeypatch):
    def broken(*args, **kwargs):
        raise httpx.ConnectError("ingen forbindelse")

    monkeypatch.setattr(httpx, "get", broken)
    hours = [NOW + timedelta(hours=k) for k in range(3)]
    assert OpenMeteoWeather().temperatures(Location(55.7, 12.6), hours) == ClimateNormalWeather().temperatures(
        Location(55.7, 12.6), hours
    )


def test_open_meteo_maps_hours(monkeypatch):
    hour = datetime(2026, 12, 7, 16, tzinfo=UTC)

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"hourly": {"time": ["2026-12-07T16:00"], "temperature_2m": [-2.5]}}

    monkeypatch.setattr(httpx, "get", lambda *a, **k: Response())
    assert OpenMeteoWeather().temperatures(Location(55.7, 12.6), [hour]) == [-2.5]


def test_failing_webhook_does_not_raise(monkeypatch):
    def broken(*args, **kwargs):
        raise httpx.ConnectError("nede")

    monkeypatch.setattr(httpx, "post", broken)
    event = DomainEvent(EventType.CHARGE_POINT_FAULTED, "VE-X-01", {"error_code": "GroundFailure"}, "CP-1")
    WebhookNotifier("https://example.invalid/hook").notify(event)
    assert "LADESTANDER I FEJL på VE-X-01/CP-1" in format_message(event)
