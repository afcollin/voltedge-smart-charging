"""Tests af den gemte model i models/load_forecast.joblib (issue #2, dag 2).

test_ml_train.py tester beregningerne i træningen. Her testes selve filen, som API'et indlæser i drift.
"""

from __future__ import annotations

from pathlib import Path

import joblib
import pytest
import sklearn

from app.domain.forecasting import FEATURES, SITE_TYPE_CODES
from app.domain.model import SiteType
from app.ml_adapter import load_model
from tests.conftest import operator

ROOT = Path(__file__).resolve().parent.parent
MODEL_FILE = ROOT / "models" / "load_forecast.joblib"
DEMO = ROOT / "data" / "demo"


@pytest.fixture(scope="module")
def model():
    loaded = load_model(MODEL_FILE)
    # load_model returnerer None ved fejl, og så ville API'et køre videre på fallback, uden at nogen så det
    assert loaded is not None, "Modellen kunne ikke indlæses. Kør python -m ml.train --gem-model"
    return loaded


@pytest.fixture
def demo_client(make_client, model):
    return make_client(model=model, seed_demo_data=True, demo_data_dir=str(DEMO))


def test_modelfilen_overholder_kontrakten():
    bundle = joblib.load(MODEL_FILE)
    assert {"pipeline", "version", "features", "metrics"} <= bundle.keys()
    assert tuple(bundle["features"]) == FEATURES
    assert bundle["metrics"]["scikit_learn"] == sklearn.__version__  # ellers skal modellen trænes igen
    assert MODEL_FILE.stat().st_size < 25 * 1024 * 1024


def test_health_viser_modelversionen(demo_client, model):
    assert model.version.startswith("lf-")
    assert demo_client.get("/health").json()["model"] == f"model:{model.version}"


def test_prognose_for_demo_ladesteder_kommer_fra_modellen(demo_client, model):
    sites = demo_client.get("/api/v1/sites", headers=operator()).json()
    assert len(sites) == 6
    for site in sites:
        site_id = site["site_id"]
        detail = demo_client.get(f"/api/v1/sites/{site_id}", headers=operator()).json()
        physical_max = sum(cp["max_power_kw"] for cp in detail["charge_points"])
        forecast = demo_client.post(f"/api/v1/sites/{site_id}/forecasts", headers=operator()).json()

        assert forecast["source"] == "model", forecast["fallback_reason"]
        assert forecast["model_version"] == model.version
        assert len(forecast["points"]) == 24
        assert all(0 <= p["expected_kw"] <= physical_max for p in forecast["points"])


def _row(**changes: float) -> list[float]:
    """Et boligladested en mandag i december, i FEATURES-rækkefølge."""
    values = {
        "hour": 18.0,
        "weekday": 0.0,
        "is_weekend": 0.0,
        "month": 12.0,
        "temperature_c": 2.0,
        "lag_24h_kw": 60.0,
        "lag_168h_kw": 60.0,
        "grid_capacity_kw": 110.0,
        "charge_points": 10.0,
        "site_type_code": float(SITE_TYPE_CODES[SiteType.RESIDENTIAL]),
    }
    return [{**values, **changes}[name] for name in FEATURES]


def test_modellen_har_laert_doegnmoensteret(model):
    # Grænserne ovenfor holder altid, fordi servicen klipper prognosen. Her tjekkes, at modellen har lært noget:
    # på et boligladested er belastningen højere kl. 18 end kl. 3 om natten.
    evening, night = model.predict([_row(), _row(hour=3.0, lag_24h_kw=5.0, lag_168h_kw=5.0)])
    assert evening > night


def test_modellen_taaler_manglende_historik(model):
    # Et nyt ladested har ingen belastning for 24 og 168 timer siden, så de to features er NaN
    prediction = model.predict([_row(lag_24h_kw=float("nan"), lag_168h_kw=float("nan"))])[0]
    assert prediction == prediction and abs(prediction) < 1_000
