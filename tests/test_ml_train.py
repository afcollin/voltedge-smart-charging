"""Tests af evalueringen i ml/train.py (issue #2, dag 1).

Målene skal være rigtige, for det er dem, modelvalget og rapporten bygger på. evaluate() bruger kun numpy, så
testene kører også i CI, hvor pandas og matplotlib (requirements-ml.txt) ikke er installeret.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from app.domain.forecasting import PeakRiskPolicy
from ml.train import COST_MISSED_PEAK_DKK, COST_UNNECESSARY_CAP_DKK, PEAK_RATIO, evaluate


def test_mae_og_rmse_i_kw():
    m = evaluate(actual=[10, 20, 30], predicted=[12, 20, 26], grid_capacity_kw=[100, 100, 100])
    assert m.mae_kw == pytest.approx(2.0)  # (2 + 0 + 4) / 3
    assert m.rmse_kw == pytest.approx(math.sqrt((4 + 0 + 16) / 3))


def test_spidslast_recall_precision_og_omkostning():
    # Kapacitet 100 kW, grænse 90 kW. Time 1: fundet. Time 2: unødig alarm. Time 3: overset. Time 4: rolig.
    m = evaluate(actual=[95, 50, 95, 10], predicted=[95, 95, 10, 10], grid_capacity_kw=[100] * 4)
    assert m.peak_hours == 2
    assert m.recall == pytest.approx(0.5)
    assert m.precision == pytest.approx(0.5)
    assert (m.missed_peaks, m.unnecessary_caps) == (1, 1)
    assert m.cost_dkk == COST_MISSED_PEAK_DKK + COST_UNNECESSARY_CAP_DKK


def test_ingen_spidslast_giver_ikke_division_med_nul():
    m = evaluate(actual=[10, 20], predicted=[10, 20], grid_capacity_kw=[100, 100])
    assert m.peak_hours == 0
    assert math.isnan(m.recall) and math.isnan(m.precision)
    assert m.cost_dkk == 0


def test_evalueringen_bruger_samme_graense_som_beslutningsreglen():
    # Ellers ville vi evaluere modellen mod en anden beslutning end den, PeakRiskPolicy træffer i drift
    assert PEAK_RATIO == PeakRiskPolicy().threshold_ratio


def test_tidsbaseret_split_laekker_ikke_fremtiden():
    pd = pytest.importorskip("pandas")  # kun installeret til træning (requirements-ml.txt)
    from ml.train import TEST_END, TEST_START, split_by_time

    hours = pd.date_range("2026-08-31 22:00", "2026-12-01 01:00", freq="h", tz="UTC")
    train, test = split_by_time(pd.DataFrame({"hour_start": hours}))
    assert train["hour_start"].max() < TEST_START <= test["hour_start"].min()
    assert test["hour_start"].max() < TEST_END
    assert test["hour_start"].min() == datetime(2026, 9, 1, tzinfo=UTC)
