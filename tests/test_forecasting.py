"""Unit tests af domain services: belastningsprognosen og spidslastbeslutningen."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

from app.domain.forecasting import (
    FEATURES,
    LoadForecastService,
    PeakRiskPolicy,
    SeasonalNaiveForecaster,
    build_features,
)
from app.domain.model import ChargePoint, Location, Power, Site, SiteType
from tests.conftest import FakeModel

START = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)


def make_site(capacity: float = 100) -> Site:
    return Site.register(
        "VE-TEST-01",
        "Test",
        "C-1",
        SiteType.RESIDENTIAL,
        Power(capacity),
        Location(55.67, 12.57),
        [ChargePoint(f"CP-{i}", Power(11)) for i in range(1, 11)],
    )


def test_features_follow_the_contract_and_use_lags():
    history = {START - timedelta(hours=24): 30.0, START - timedelta(hours=168): 25.0}
    row = build_features(SiteType.FLEET, 160, 10, START, 2.5, history)
    assert tuple(row) == FEATURES
    assert row["lag_24h_kw"] == 30.0 and row["lag_168h_kw"] == 25.0
    assert row["weekday"] == 0 and row["is_weekend"] == 0 and row["site_type_code"] == 3


def test_missing_lags_become_nan():
    row = build_features(SiteType.PUBLIC, 90, 6, START, 5.0, {})
    assert math.isnan(row["lag_24h_kw"]) and math.isnan(row["lag_168h_kw"])


def test_model_is_used_when_available():
    model = FakeModel(value=42.0)
    forecast = LoadForecastService(model).forecast(make_site(), START, [3.0] * 6, {}, START)
    assert forecast.source == "model" and forecast.model_version == "test-1"
    assert [p.expected.kw for p in forecast.points] == [42.0] * 6
    assert len(model.rows[0]) == len(FEATURES)


def test_fallback_when_no_model():
    history = {START - timedelta(weeks=w): 10.0 * w for w in (1, 2, 3, 4)}
    forecast = LoadForecastService(None).forecast(make_site(), START, [3.0], history, START)
    assert forecast.source == "fallback" and forecast.fallback_reason == "ingen model indlæst"
    assert forecast.points[0].expected.kw == 25.0  # gennemsnit af 10, 20, 30, 40


def test_fallback_when_model_fails():
    forecast = LoadForecastService(FakeModel(fail=True)).forecast(make_site(), START, [3.0], {}, START)
    assert forecast.source == "fallback" and forecast.fallback_reason == "modelfejl: RuntimeError"


def test_fallback_when_model_returns_nan():
    forecast = LoadForecastService(FakeModel(value=float("nan"))).forecast(make_site(), START, [3.0], {}, START)
    assert forecast.source == "fallback"


def test_forecast_is_clipped_to_what_the_charge_points_can_deliver():
    forecast = LoadForecastService(FakeModel(value=500)).forecast(make_site(), START, [3.0], {}, START)
    assert forecast.points[0].expected.kw == 110  # 10 standere × 11 kW


def test_seasonal_naive_uses_yesterday_when_no_weeks_back():
    assert SeasonalNaiveForecaster().predict(START, {START - timedelta(hours=24): 7.0}) == 7.0


def test_policy_plans_peak_hours_above_threshold():
    site = make_site(capacity=100)
    forecast = LoadForecastService(FakeModel(value=95)).forecast(site, START, [3.0] * 3, {}, START)
    plan = PeakRiskPolicy(threshold_ratio=0.9, session_cap=Power(7)).assess(site, forecast)
    assert plan.peak_hours == (START, START + timedelta(hours=1), START + timedelta(hours=2))
    assert plan.session_cap.kw == 7 and "90 kW" in plan.reason


def test_policy_returns_no_plan_below_threshold():
    site = make_site(capacity=100)
    forecast = LoadForecastService(FakeModel(value=80)).forecast(site, START, [3.0] * 3, {}, START)
    assert PeakRiskPolicy().assess(site, forecast) is None
