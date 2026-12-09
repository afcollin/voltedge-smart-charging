"""Tests af evalueringen i ml/train.py (issue #2, dag 1).

Målene skal være rigtige, for det er dem, modelvalget og rapporten bygger på. CI installerer requirements-ml.txt
(via requirements-dev.txt), så pandas er der også, og ingen test springes over i stilhed.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from app.domain.forecasting import PeakRiskPolicy
from ml.train import (
    COST_MISSED_PEAK_DKK,
    COST_UNNECESSARY_CAP_DKK,
    PEAK_RATIO,
    TEST_END,
    TEST_START,
    VALIDATION_START,
    evaluate,
    known_in_advance,
    split_by_time,
)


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
    start = datetime(2026, 8, 31, 22, tzinfo=UTC)
    hours = [start + timedelta(hours=i) for i in range(24 * 91 + 4)]  # 2026-08-31 22:00 → 2026-12-01 01:00
    train, test = split_by_time(pd.DataFrame({"hour_start": hours}))

    assert train["hour_start"].max() < TEST_START <= test["hour_start"].min()  # al træning ligger før al test
    assert test["hour_start"].min() == datetime(2026, 9, 1, tzinfo=UTC)
    assert test["hour_start"].max() == datetime(2026, 11, 30, 23, tzinfo=UTC)  # TEST_END er eksklusiv
    assert len(train) + len(test) == len(hours) - 2  # kun timerne efter TEST_END er udeladt


def test_valideringsperioden_ligger_i_traeningsperioden():
    # Kvantilen vælges på valideringsperioden. Lå den i testperioden, ville testdata påvirke modelvalget.
    assert VALIDATION_START < TEST_START < TEST_END


def test_validering_og_test_bruger_prognosen_fra_dagen_foer():
    # I drift kendes kun vejrprognosen, så den målte temperatur må ikke indgå i prognosen for test-timerne
    data = pd.DataFrame({"temperature_c": [10.0, 12.0], "forecast_temperature_c": [9.0, 13.5]})
    result = known_in_advance(data)
    assert result["temperature_c"].tolist() == [9.0, 13.5]
    assert result["measured_temperature_c"].tolist() == [10.0, 12.0]  # gemt til følsomhedsanalysen


def test_manglende_prognosetemperatur_stopper_evalueringen():
    # Ellers ville modellen få NaN som temperatur, og resultatet ville se fint ud uden at være rigtigt
    data = pd.DataFrame({"temperature_c": [10.0], "forecast_temperature_c": [math.nan]})
    with pytest.raises(ValueError, match="mangler prognosetemperatur"):
        known_in_advance(data)
