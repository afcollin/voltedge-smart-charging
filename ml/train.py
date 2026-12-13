"""Træning og evaluering af belastningsmodellen (issue #2).

Den beslutning, modellen understøtter (PeakRiskPolicy i app/domain/forecasting.py):
    "Skal effekten pr. bil begrænses i de kommende timer, så ladestedet ikke overskrider sin nettilslutning?"

Scriptet
  1. bygger features med build_features() fra domænet, så træning og drift beregner dem ens (FEATURES-kontrakten),
  2. deler data efter tid: træning 2025-01-01 → 2026-08-31, test 2026-09-01 → 2026-11-30 (ingen tilfældig split,
     for så ville fremtiden lække ind i træningen),
  3. sammenligner fire modeller på testdata: baseline (SeasonalNaiveForecaster fra domænet), lineær regression,
     gradient boosting (HistGradientBoostingRegressor, der selv håndterer NaN i lag-features) og gradient
     boosting, der forudsiger en høj kvantil i stedet for gennemsnittet (se nedenfor),
  4. måler MAE og RMSE i kW, recall og precision for spidslasttimer og omkostningen i kroner,
  5. skriver resultattabeller (markdown) til skærmen og gemmer figurerne i ml/figurer/,
  6. gemmer kvantilmodellen i models/load_forecast.joblib, hvis man beder om det med --gem-model.

Temperaturen: træningen bruger den målte temperatur, men validering og test bruger den temperatur, man kendte
dagen før (Open-Meteos arkiv af gamle prognoser i data/external/weather_forecast_hourly.csv). I drift får
PeakRiskPolicy jo kun en vejrprognose, så den målte temperatur i prognosetimen ville gøre resultatet for godt.
temperature_sensitivity viser forskellen.

Hvorfor en kvantilmodel? En model, der minimerer den gennemsnitlige fejl, forudsiger det forventede niveau og
rammer næsten aldrig de sjældne spidser over 90 % af nettilslutningen. Beslutningen handler netop om spidserne,
så vi lader også en model forudsige fx 95 %-kvantilen ("et dårligt, men realistisk scenarie"). Kvantilen vælges
på en valideringsperiode inde i træningsdata (2026-07-01 → 2026-08-31), aldrig på testdata.

Kør fra repo-roden:
    pip install -r requirements-ml.txt
    python data/generate.py          # hvis data/synthetic/ mangler
    python -m ml.train
    python -m ml.train --gem-model            # gemmer også modellen, som API'et indlæser (se docs/modelkort.md)
    python -m ml.train --hent-vejrprognoser   # henter de gamle prognoser fra Open-Meteo igen (kræver internet)
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import urllib.request
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import make_pipeline

from app.domain.forecasting import FEATURES, PeakRiskPolicy, SeasonalNaiveForecaster, build_features
from app.domain.model import Location, SiteType
from app.weather import ClimateNormalWeather

if TYPE_CHECKING:
    import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "synthetic"
FORECAST_WEATHER_FILE = ROOT / "data" / "external" / "weather_forecast_hourly.csv"
FIGURE_DIR = ROOT / "ml" / "figurer"
MODEL_FILE = ROOT / "models" / "load_forecast.joblib"  # her leder API'et (model_path i app/config.py)

TARGET = "delivered_kw"
VALIDATION_START = datetime(2026, 7, 1, tzinfo=UTC)  # kun til at vælge kvantil; ligger inde i træningsperioden
TEST_START = datetime(2026, 9, 1, tzinfo=UTC)  # første testtime; alt før er træning
TEST_END = datetime(2026, 12, 1, tzinfo=UTC)  # eksklusiv: sidste testtime er 2026-11-30 23:00 UTC

# Spidslast: samme grænse som beslutningsreglen i domænet (90 % af nettilslutningen)
PEAK_RATIO = PeakRiskPolicy().threshold_ratio

# Tænkte omkostninger (ikke VoltEdges rigtige tal) til evaluering i kroner, som på forløb 5 dag 3:
COST_MISSED_PEAK_DKK = 5_000  # overset spidslast: sikringen kan springe, eller nettet tager en dyr effekttarif
COST_UNNECESSARY_CAP_DKK = 300  # unødig begrænsning: bilerne lader langsommere uden grund (utilfredse kunder)

BASELINE = "Baseline (sæson-naiv)"
LINEAR = "Lineær regression"
BOOSTING = "Gradient boosting"
QUANTILE = "Gradient boosting (kvantil)"
MODEL_ORDER = (BASELINE, LINEAR, BOOSTING, QUANTILE)
QUANTILES = (0.8, 0.9, 0.95, 0.975)  # kandidater, der afprøves på valideringsperioden

# Figurer i trykstørrelse: 16 cm bred (tekstbredden i rapporten) og 300 dpi
FIGURE_WIDTH_INCH = 6.3
FIGURE_DPI = 300


# --- Evaluering (kun numpy) ---------------------------------------------------------


@dataclass(frozen=True)
class Metrics:
    """Evalueringsmål for én model på ét datasæt."""

    mae_kw: float
    rmse_kw: float
    peak_hours: int  # faktiske spidslasttimer
    recall: float  # andel af de faktiske spidslasttimer, modellen fandt (NaN, hvis der ingen er)
    precision: float  # andel af modellens spidslastalarmer, der var rigtige (NaN, hvis den ingen gav)
    missed_peaks: int  # falsk negative: spidslast, modellen ikke så
    unnecessary_caps: int  # falsk positive: begrænsning uden grund
    cost_dkk: int


def evaluate(
    actual: Sequence[float],
    predicted: Sequence[float],
    grid_capacity_kw: Sequence[float],
    peak_ratio: float = PEAK_RATIO,
) -> Metrics:
    """Sammenligner prognose og faktisk belastning time for time.

    En time er spidslast, når belastningen er over `peak_ratio` af nettilslutningen. Modellen "slår alarm", når
    prognosen er over samme grænse, præcis som PeakRiskPolicy gør i drift.
    """
    y = np.asarray(actual, dtype=float)
    y_hat = np.asarray(predicted, dtype=float)
    limit = np.asarray(grid_capacity_kw, dtype=float) * peak_ratio

    errors = y_hat - y
    is_peak = y > limit
    flagged = y_hat > limit
    true_pos = int(np.sum(is_peak & flagged))
    false_neg = int(np.sum(is_peak & ~flagged))
    false_pos = int(np.sum(~is_peak & flagged))

    return Metrics(
        mae_kw=float(np.mean(np.abs(errors))),
        rmse_kw=float(np.sqrt(np.mean(errors**2))),
        peak_hours=true_pos + false_neg,
        recall=true_pos / (true_pos + false_neg) if true_pos + false_neg else math.nan,
        precision=true_pos / (true_pos + false_pos) if true_pos + false_pos else math.nan,
        missed_peaks=false_neg,
        unnecessary_caps=false_pos,
        cost_dkk=false_neg * COST_MISSED_PEAK_DKK + false_pos * COST_UNNECESSARY_CAP_DKK,
    )


# --- Data og features -----------------------------------------------------------------


def fetch_forecast_weather(data_dir: Path = DATA_DIR, path: Path = FORECAST_WEATHER_FILE) -> None:
    """Henter de prognoser, Open-Meteo lavede dagen før, for hver by og time i validerings- og testperioden.

    Kilden er Open-Meteos Previous Runs API (variablen temperature_2m_previous_day1, CC BY 4.0). Filen gemmes med
    samme kolonner som weather_hourly.csv, så evalueringen kan køre uden internet.
    """
    cities: dict[str, tuple[float, float]] = {}
    with (data_dir / "sites.csv").open(encoding="utf-8") as f:
        for site in csv.DictReader(f):
            cities[site["city"]] = (float(site["latitude"]), float(site["longitude"]))
    rows = []
    for city, (lat, lon) in cities.items():
        url = (
            "https://previous-runs-api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}&start_date={VALIDATION_START:%Y-%m-%d}"
            f"&end_date={TEST_END - timedelta(days=1):%Y-%m-%d}&hourly=temperature_2m_previous_day1&timezone=UTC"
        )
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fast https-adresse)
            hourly = json.load(response)["hourly"]
        rows += [
            (city, f"{t}:00+00:00", temp)
            for t, temp in zip(hourly["time"], hourly["temperature_2m_previous_day1"], strict=True)
            if temp is not None
        ]
        print(f"  vejrprognoser hentet: {city} ({len(hourly['time'])} timer)")
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["city", "hour_start", "temperature_c"])
        writer.writerows(rows)


def load_dataset(data_dir: Path = DATA_DIR, forecast_file: Path = FORECAST_WEATHER_FILE) -> pd.DataFrame:
    """Én række pr. ladested og time med FEATURES, target, baseline-prognose og ladestedets data.

    temperature_c er den målte temperatur. forecast_temperature_c er prognosen fra dagen før (kun i validerings- og
    testperioden, ellers NaN).
    """
    import pandas as pd

    forecasts = pd.read_csv(forecast_file)
    forecasts["hour_start"] = pd.to_datetime(forecasts["hour_start"], utc=True)
    forecast_by_city_hour = {
        (city, ts.to_pydatetime()): temp
        for city, ts, temp in zip(forecasts["city"], forecasts["hour_start"], forecasts["temperature_c"], strict=True)
    }

    load = pd.read_csv(data_dir / "site_hourly_load.csv")
    load["hour_start"] = pd.to_datetime(load["hour_start"], utc=True)
    sites = pd.read_csv(data_dir / "sites.csv").set_index("site_id")
    charge_points = pd.read_csv(data_dir / "charge_points.csv")
    n_charge_points = charge_points.groupby("site_id").size()
    physical_max = charge_points.groupby("site_id")["max_power_kw"].sum()

    baseline = SeasonalNaiveForecaster()
    rows: list[dict[str, Any]] = []
    for site_id, group in load.groupby("site_id", sort=True):
        site = sites.loc[site_id]
        site_type = SiteType(site["site_type"])
        hours = [ts.to_pydatetime() for ts in group["hour_start"]]
        # Historikken er den faktiske belastning; lag-features slår 24 og 168 timer tilbage i den
        history = dict(zip(hours, group[TARGET].astype(float), strict=True))
        for hour, temperature, actual in zip(hours, group["temperature_c"], group[TARGET], strict=True):
            features = build_features(
                site_type,
                float(site["grid_capacity_kw"]),
                int(n_charge_points[site_id]),
                hour,
                float(temperature),
                history,
            )
            rows.append(
                {
                    "site_id": site_id,
                    "site_type": site_type.value,
                    "hour_start": hour,
                    **features,
                    "forecast_temperature_c": forecast_by_city_hour.get((site["city"], hour), math.nan),
                    "physical_max_kw": float(physical_max[site_id]),
                    "latitude": float(site["latitude"]),
                    "longitude": float(site["longitude"]),
                    "baseline_kw": baseline.predict(hour, history),
                    TARGET: float(actual),
                }
            )
    return pd.DataFrame(rows)


def time_split_masks(hours: Sequence[datetime]) -> tuple[np.ndarray, np.ndarray]:
    """Tidsbaseret split som to sand/falsk-masker (træning, test). Alt før TEST_START er træning, TEST_START til
    TEST_END er test, og timer efter TEST_END bruges ikke.

    Reglen ligger her og kun bruger numpy, så den kan testes i CI uden pandas (split_by_time bruger den).
    """
    train = np.array([hour < TEST_START for hour in hours], dtype=bool)
    test = np.array([TEST_START <= hour < TEST_END for hour in hours], dtype=bool)
    return train, test


def split_by_time(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Deler datasættet efter tid med time_split_masks (ingen tilfældig split, så fremtiden ikke lækker)."""
    train, test = time_split_masks(df["hour_start"])
    return df[train], df[test]


def known_in_advance(data: pd.DataFrame) -> pd.DataFrame:
    """Validering og test: temperaturen erstattes med prognosen fra dagen før, altså det, man vidste, da
    beslutningen skulle træffes. Den målte temperatur gemmes i measured_temperature_c (til følsomhedsanalysen).

    Træningen beholder den målte temperatur. FEATURES ændres ikke, kun kilden til temperature_c.
    """
    missing = int(data["forecast_temperature_c"].isna().sum())
    if missing:
        raise ValueError(f"{missing} timer mangler prognosetemperatur. Kør python -m ml.train --hent-vejrprognoser")
    return data.assign(measured_temperature_c=data["temperature_c"], temperature_c=data["forecast_temperature_c"])


def quantile_model(quantile: float) -> HistGradientBoostingRegressor:
    """Gradient boosting, der forudsiger `quantile` af belastningen (fx 95 %) i stedet for gennemsnittet."""
    return HistGradientBoostingRegressor(loss="quantile", quantile=quantile, random_state=42)


def candidate_models(quantile: float) -> dict[str, Any]:
    """ML-modellerne, der sammenlignes med baseline. Faste seeds, så resultatet kan genskabes."""
    return {
        # Lineær regression kan ikke håndtere NaN, så manglende lag-værdier erstattes med medianen
        LINEAR: make_pipeline(SimpleImputer(strategy="median"), LinearRegression()),
        BOOSTING: HistGradientBoostingRegressor(random_state=42),
        QUANTILE: quantile_model(quantile),
    }


def _fit(model: Any, train: pd.DataFrame) -> Any:
    model.fit(train[list(FEATURES)].to_numpy(), train[TARGET].to_numpy())
    return model


def _predict(model: Any, data: pd.DataFrame) -> np.ndarray:
    """Prognosen klippes til [0, fysisk maks.] ligesom i LoadForecastService."""
    return np.clip(model.predict(data[list(FEATURES)].to_numpy()), 0.0, data["physical_max_kw"].to_numpy())


def _fit_predict(model: Any, train: pd.DataFrame, data: pd.DataFrame) -> np.ndarray:
    return _predict(_fit(model, train), data)


def choose_quantile(train: pd.DataFrame) -> tuple[float, str]:
    """Vælger den kvantil, der giver den laveste omkostning i kroner på valideringsperioden.

    Modellen trænes på træningsdata før VALIDATION_START og evalueres på resten af træningsperioden med
    prognosetemperaturen, så testdata ikke bruges til at vælge modellen. Returnerer kvantilen og en markdowntabel.
    """
    fit = train[train["hour_start"] < VALIDATION_START]
    validation = known_in_advance(train[train["hour_start"] >= VALIDATION_START])
    lines = [
        "| Kvantil | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |",
        "|---:|---:|---:|---:|---:|---:|---:|",
    ]
    costs: dict[float, int] = {}
    for quantile in QUANTILES:
        predicted = _fit_predict(quantile_model(quantile), fit, validation)
        m = evaluate(validation[TARGET].to_numpy(), predicted, validation["grid_capacity_kw"].to_numpy())
        costs[quantile] = m.cost_dkk
        lines.append(
            f"| {quantile:.1%} | {m.mae_kw:.2f} | {_pct(m.recall)} | {_pct(m.precision)} "
            f"| {m.missed_peaks} | {m.unnecessary_caps} | {_kr(m.cost_dkk)} |"
        )
    best = min(costs, key=costs.__getitem__)
    return best, "\n".join(lines)


def predict_all(train: pd.DataFrame, test: pd.DataFrame, quantile: float) -> dict[str, np.ndarray]:
    """Prognoser på testdata for alle fire modeller (ML-modellerne trænes på hele træningsperioden).

    `test` skal komme fra known_in_advance, så prognoserne bygger på den temperatur, man kendte dagen før.
    """
    predictions = {BASELINE: np.clip(test["baseline_kw"].to_numpy(), 0.0, test["physical_max_kw"].to_numpy())}
    for name, model in candidate_models(quantile).items():
        predictions[name] = _fit_predict(model, train, test)
    return predictions


def temperature_sensitivity(train: pd.DataFrame, test: pd.DataFrame, quantile: float) -> str:
    """Hvor meget betyder det, hvilken temperatur testen kender? (Simons review af PR #11)

    Kvantilmodellen trænes én gang og evalueres på testperioden med tre temperaturer:
      1. prognosen fra dagen før (det, man ved i drift, og det, hovedtabellen bygger på),
      2. den målte temperatur (kendt fremtid, derfor en øvre grænse for, hvor god modellen kan være),
      3. normaltemperaturen for måned og tidspunkt, som ClimateNormalWeather giver, hvis vejr-API'et er nede.
    `test` skal komme fra known_in_advance, så den målte temperatur ligger i measured_temperature_c.
    """
    model = _fit(quantile_model(quantile), train)
    normal = ClimateNormalWeather()
    scenarios = {
        "Prognose fra dagen før (som i drift)": test["temperature_c"].to_numpy(),
        "Målt temperatur (kendt fremtid, øvre grænse)": test["measured_temperature_c"].to_numpy(),
        "Normaltemperatur (fallback, hvis vejr-API'et er nede)": np.array(
            [
                normal.temperatures(Location(lat, lon), [hour])[0]
                for lat, lon, hour in zip(test["latitude"], test["longitude"], test["hour_start"], strict=True)
            ]
        ),
    }
    actual = test[TARGET].to_numpy()
    capacity = test["grid_capacity_kw"].to_numpy()
    lines = [
        "| Temperatur i test | MAE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for label, temperatures in scenarios.items():
        predicted = _predict(model, test.assign(temperature_c=temperatures))
        m = evaluate(actual, predicted, capacity)
        lines.append(
            f"| {label} | {m.mae_kw:.2f} | {_pct(m.recall)} | {_pct(m.precision)} "
            f"| {m.missed_peaks} | {m.unnecessary_caps} | {_kr(m.cost_dkk)} |"
        )
    return "\n".join(lines)


def save_model(model: Any, metrics: Metrics, quantile: float, version: str, path: Path = MODEL_FILE) -> None:
    """Gemmer modellen i det format, app/ml_adapter.py indlæser (pipeline, version, features, metrics).

    Det er præcis den model, der er evalueret på testdata. Den er altså ikke trænet videre på testperioden, så
    tallene i `metrics` og modelkortet gælder for den fil, API'et bruger.
    """
    bundle = {
        "pipeline": model,
        "version": version,
        "features": list(FEATURES),
        "metrics": {
            **asdict(metrics),
            "quantile": quantile,
            "trained_before": TEST_START.isoformat(),
            "test_end": TEST_END.isoformat(),
            "scikit_learn": sklearn.__version__,
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, path, compress=3)


# --- Rapportering ---------------------------------------------------------------------


def _pct(value: float) -> str:
    return "–" if math.isnan(value) else f"{value:.0%}"


def _kr(value: int) -> str:
    return f"{value:,}".replace(",", ".") + " kr"


def results_tables(test: pd.DataFrame, predictions: dict[str, np.ndarray]) -> str:
    """Resultattabeller i markdown: samlet og pr. ladested."""
    actual = test[TARGET].to_numpy()
    capacity = test["grid_capacity_kw"].to_numpy()

    lines = [
        "| Model | MAE (kW) | RMSE (kW) | Recall spidslast | Precision spidslast | Oversete | Unødige | Omkostning |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in MODEL_ORDER:
        m = evaluate(actual, predictions[name], capacity)
        lines.append(
            f"| {name} | {m.mae_kw:.2f} | {m.rmse_kw:.2f} | {_pct(m.recall)} | {_pct(m.precision)} "
            f"| {m.missed_peaks} | {m.unnecessary_caps} | {_kr(m.cost_dkk)} |"
        )
    total_peaks = evaluate(actual, predictions[BASELINE], capacity).peak_hours
    lines += ["", f"Faktiske spidslasttimer i testperioden: {total_peaks} af {len(test)} timer.", ""]

    lines += [
        "| Ladested | Type | Spidslasttimer | Model | MAE (kW) | RMSE (kW) | Recall | Precision | Omkostning |",
        "|---|---|---:|---|---:|---:|---:|---:|---:|",
    ]
    for site_id in sorted(test["site_id"].unique()):
        mask = (test["site_id"] == site_id).to_numpy()
        site_type = test.loc[mask, "site_type"].iloc[0]
        for name in MODEL_ORDER:
            m = evaluate(actual[mask], predictions[name][mask], capacity[mask])
            lines.append(
                f"| {site_id} | {site_type} | {m.peak_hours} | {name} | {m.mae_kw:.2f} | {m.rmse_kw:.2f} "
                f"| {_pct(m.recall)} | {_pct(m.precision)} | {_kr(m.cost_dkk)} |"
            )
    return "\n".join(lines)


def save_figures(test: pd.DataFrame, predictions: dict[str, np.ndarray], figure_dir: Path = FIGURE_DIR) -> None:
    """To figurer til rapporten: MAE pr. ladested og model, og en uge med prognoser mod faktisk belastning.

    Trykstørrelse til Word: 16 cm (6,3 tommer) bred, skrift mindst 8 pt og 300 dpi. Der er ingen titel i billedet,
    for billedteksten i rapporten bærer titlen.
    """
    import matplotlib

    matplotlib.use("Agg")  # ingen skærm nødvendig
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 9, "axes.labelsize": 9, "xtick.labelsize": 8, "ytick.labelsize": 8,
                         "legend.fontsize": 8})
    figure_dir.mkdir(parents=True, exist_ok=True)
    actual = test[TARGET].to_numpy()
    capacity = test["grid_capacity_kw"].to_numpy()
    site_ids = sorted(test["site_id"].unique())

    # Figur 1: MAE pr. ladested og model
    fig, ax = plt.subplots(figsize=(FIGURE_WIDTH_INCH, 3.2))
    width = 0.8 / len(MODEL_ORDER)
    for i, name in enumerate(MODEL_ORDER):
        maes = []
        for site_id in site_ids:
            mask = (test["site_id"] == site_id).to_numpy()
            maes.append(evaluate(actual[mask], predictions[name][mask], capacity[mask]).mae_kw)
        offset = (i - (len(MODEL_ORDER) - 1) / 2) * width
        ax.bar(np.arange(len(site_ids)) + offset, maes, width, label=name)
    ax.set_xticks(np.arange(len(site_ids)), site_ids)
    ax.set_xlabel("Ladested")
    ax.set_ylabel("Gennemsnitlig fejl, MAE (kW)")
    ax.legend(ncols=2, loc="lower center", bbox_to_anchor=(0.5, 1.0), frameon=False)
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(figure_dir / "mae_pr_ladested.png", dpi=FIGURE_DPI)
    plt.close(fig)

    # Figur 2: den uge i testperioden med flest spidslasttimer på det ladested, der har flest
    peaks = test[test[TARGET] > test["grid_capacity_kw"] * PEAK_RATIO]
    site_id = peaks["site_id"].value_counts().idxmax()
    site_peaks = peaks[peaks["site_id"] == site_id]
    week_start = site_peaks["hour_start"].dt.floor("D").value_counts().idxmax() - np.timedelta64(3, "D")
    week_end = week_start + np.timedelta64(7, "D")
    mask = ((test["site_id"] == site_id) & (test["hour_start"] >= week_start) & (test["hour_start"] < week_end))
    mask = mask.to_numpy()
    hours = test.loc[mask, "hour_start"]

    fig, ax = plt.subplots(figsize=(FIGURE_WIDTH_INCH, 3.6))
    ax.plot(hours, actual[mask], color="black", linewidth=1.6, label="Faktisk belastning")
    for name in MODEL_ORDER:
        ax.plot(hours, predictions[name][mask], linewidth=1.0, alpha=0.85, label=name)
    limit = capacity[mask][0] * PEAK_RATIO
    ax.axhline(limit, color="dimgray", linestyle="--", linewidth=1, label=f"Spidslastgrænse ({limit:.0f} kW)")
    ax.set_xlabel("Dato, 2026 (UTC)")
    ax.set_ylabel("Leveret effekt (kW)")
    ax.xaxis.set_major_locator(mdates.DayLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m."))
    ax.legend(ncols=3, loc="lower center", bbox_to_anchor=(0.5, 1.0), frameon=False)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(figure_dir / "uge_med_spidslast.png", dpi=FIGURE_DPI)
    plt.close(fig)


def main() -> None:
    """Hele forløbet: data → tidsbaseret split → valg af kvantil → træning → evaluering → figurer."""
    parser = argparse.ArgumentParser(description="Træning og evaluering af belastningsmodellen")
    parser.add_argument(
        "--hent-vejrprognoser", action="store_true", help="hent gamle vejrprognoser fra Open-Meteo igen"
    )
    parser.add_argument("--gem-model", action="store_true", help="gem kvantilmodellen i models/load_forecast.joblib")
    args = parser.parse_args()
    if args.hent_vejrprognoser:
        print("Henter gamle vejrprognoser fra Open-Meteo …")
        fetch_forecast_weather()

    df = load_dataset()
    train, test = split_by_time(df)
    test = known_in_advance(test)  # testen kender kun prognosen fra dagen før, ligesom i drift
    for label, part in (("Træning", train), ("Test", test)):
        first, last = part["hour_start"].min(), part["hour_start"].max()
        print(f"{label}: {len(part)} timer ({first:%Y-%m-%d} til {last:%Y-%m-%d})")
    quantile, validation_table = choose_quantile(train)
    print("\nValg af kvantil på valideringsperioden (2026-07-01 til 2026-08-31, prognosetemperatur):\n")
    print(validation_table)
    print(f"\nValgt kvantil: {quantile:.1%} (laveste omkostning)\n")
    predictions = predict_all(train, test, quantile)
    print(results_tables(test, predictions))
    print(f"\nFølsomhed for temperaturen, kvantilmodel {quantile:.1%}:\n")
    print(temperature_sensitivity(train, test, quantile))
    save_figures(test, predictions)
    print(f"\nFigurer gemt i {FIGURE_DIR.relative_to(ROOT)}")

    if args.gem_model:
        version = f"lf-{datetime.now(UTC):%Y-%m-%d}"
        metrics = evaluate(test[TARGET].to_numpy(), predictions[QUANTILE], test["grid_capacity_kw"].to_numpy())
        # Fast seed og samme træningsdata: modellen bliver identisk med den, der lige er evalueret
        save_model(_fit(quantile_model(quantile), train), metrics, quantile, version)
        print(f"Model {version} gemt i {MODEL_FILE.relative_to(ROOT)} ({MODEL_FILE.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
