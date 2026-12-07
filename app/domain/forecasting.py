"""Belastningsprognose (load forecasting) og spidslastbeslutning: domain services i Load Management.

Logikken hører ikke naturligt til ét objekt. Den kombinerer ladestedet, historikken, vejret og en
ML-model, og derfor er den en domain service og ikke en metode på Site (Khononov 2021, kap. 6).

Den beslutning, prognosen understøtter:
    "Skal effekten pr. bil begrænses i de kommende timer, så ladestedet ikke overskrider sin
    nettilslutning?" (operationel beslutning). Samme prognose bruges i BI til den taktiske beslutning
    "Har ladestedet brug for en større nettilslutning?".

ML-modellen er en port (LoadForecastModel). Adapteren, der indlæser den trænede model, ligger uden for
domænet (app/ml_adapter.py). Fejler modellen eller mangler den, bruges en sæsonbaseret fallback, så
prognosen aldrig udebliver (design for failure, Goniwada 2022, kap. 9).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from app.domain.model import PeakPlan, Power, Site, SiteType

# Featurerækkefølgen er kontrakten mellem træning (ml/) og drift. Ændres den, skal modellen trænes igen.
FEATURES: tuple[str, ...] = (
    "hour",
    "weekday",
    "is_weekend",
    "month",
    "temperature_c",
    "lag_24h_kw",
    "lag_168h_kw",
    "grid_capacity_kw",
    "charge_points",
    "site_type_code",
)

SITE_TYPE_CODES: dict[SiteType, int] = {
    SiteType.PUBLIC: 0,
    SiteType.RESIDENTIAL: 1,
    SiteType.PARKING: 2,
    SiteType.FLEET: 3,
}


def build_features(
    site_type: SiteType,
    grid_capacity_kw: float,
    charge_points: int,
    hour_start: datetime,
    temperature_c: float,
    history: Mapping[datetime, float],
) -> dict[str, float]:
    """Én række features for én time. Bruges både ved træning og i drift.

    Lag-features er belastningen samme time i går og samme time for en uge siden. Mangler de,
    bliver de NaN, som modellen skal kunne håndtere.
    """
    return {
        "hour": float(hour_start.hour),
        "weekday": float(hour_start.weekday()),
        "is_weekend": float(hour_start.weekday() >= 5),
        "month": float(hour_start.month),
        "temperature_c": float(temperature_c),
        "lag_24h_kw": history.get(hour_start - timedelta(hours=24), math.nan),
        "lag_168h_kw": history.get(hour_start - timedelta(hours=168), math.nan),
        "grid_capacity_kw": float(grid_capacity_kw),
        "charge_points": float(charge_points),
        "site_type_code": float(SITE_TYPE_CODES[site_type]),
    }


class LoadForecastModel(Protocol):
    """Port til en trænet ML-model. Modtager rækker i FEATURES-rækkefølge og returnerer kW pr. række."""

    version: str

    def predict(self, rows: Sequence[Sequence[float]]) -> Sequence[float]: ...


# --- Value objects --------------------------------------------------------------


@dataclass(frozen=True)
class ForecastPoint:
    hour_start: datetime
    expected: Power


@dataclass(frozen=True)
class LoadForecast:
    """Belastningsprognose for et ladested, time for time. `source` viser, om den kom fra modellen."""

    site_id: str
    points: tuple[ForecastPoint, ...]
    source: str  # "model" eller "fallback"
    model_version: str | None
    fallback_reason: str | None
    created_at: datetime

    def peak(self) -> ForecastPoint:
        return max(self.points, key=lambda p: p.expected.kw)


# --- Domain services --------------------------------------------------------------


@dataclass(frozen=True)
class SeasonalNaiveForecaster:
    """Fallback og baseline: gennemsnittet af samme ugedag og time de seneste uger.

    Kræver ingen model og er den baseline, ML-modellen skal slå (forløb 5, dag 3).
    """

    weeks: int = 4

    def predict(self, hour_start: datetime, history: Mapping[datetime, float]) -> float:
        same_hour = [history.get(hour_start - timedelta(weeks=w)) for w in range(1, self.weeks + 1)]
        values = [v for v in same_hour if v is not None]
        if values:
            return sum(values) / len(values)
        return history.get(hour_start - timedelta(hours=24), 0.0)


class LoadForecastService:
    def __init__(self, model: LoadForecastModel | None = None, fallback: SeasonalNaiveForecaster | None = None):
        self._model = model
        self._fallback = fallback or SeasonalNaiveForecaster()

    @property
    def model_version(self) -> str | None:
        return self._model.version if self._model else None

    def forecast(
        self,
        site: Site,
        start: datetime,
        temperatures: Sequence[float],
        history: Mapping[datetime, float],
        now: datetime,
    ) -> LoadForecast:
        """Prognose for len(temperatures) timer fra `start`. Bruger modellen, ellers fallback."""
        hours = [start + timedelta(hours=k) for k in range(len(temperatures))]
        rows = [
            build_features(
                site.site_type,
                site.grid_capacity.kw,
                len(site.charge_points),
                hour,
                temperature,
                history,
            )
            for hour, temperature in zip(hours, temperatures, strict=True)
        ]

        predictions: list[float] | None = None
        fallback_reason: str | None = "ingen model indlæst"
        if self._model is not None:
            try:
                predictions = [float(p) for p in self._model.predict([[r[f] for f in FEATURES] for r in rows])]
                if len(predictions) != len(rows) or not all(math.isfinite(p) for p in predictions):
                    raise ValueError("modellen returnerede et ugyldigt svar")
                fallback_reason = None
            except Exception as exc:  # modellen må aldrig vælte prognosen: fallback overtager
                predictions = None
                fallback_reason = f"modelfejl: {type(exc).__name__}"
        if predictions is None:
            predictions = [self._fallback.predict(hour, history) for hour in hours]

        # Prognosen kan ikke overstige, hvad alle ladestanderne tilsammen kan levere, og ikke være negativ
        physical_max = sum(cp.max_power.kw for cp in site.charge_points.values())
        points = tuple(
            ForecastPoint(hour, Power(round(min(max(p, 0.0), physical_max), 1)))
            for hour, p in zip(hours, predictions, strict=True)
        )
        return LoadForecast(
            site_id=site.site_id,
            points=points,
            source="model" if fallback_reason is None else "fallback",
            model_version=self.model_version if fallback_reason is None else None,
            fallback_reason=fallback_reason,
            created_at=now,
        )


@dataclass(frozen=True)
class PeakRiskPolicy:
    """Beslutningsreglen: en time er spidslast, når prognosen overstiger `threshold_ratio` af kapaciteten.

    I spidslasttimerne må hver bil højst få `session_cap`, så flere kan lade samtidig.
    """

    threshold_ratio: float = 0.9
    session_cap: Power = Power(11.0)

    def assess(self, site: Site, forecast: LoadForecast) -> PeakPlan | None:
        limit = site.grid_capacity.kw * self.threshold_ratio
        peak_hours = tuple(p.hour_start for p in forecast.points if p.expected.kw > limit)
        if not peak_hours:
            return None
        peak = forecast.peak()
        return PeakPlan(
            peak_hours=peak_hours,
            session_cap=self.session_cap,
            reason=(
                f"Prognosen når {peak.expected.kw:.0f} kW kl. {peak.hour_start:%H:%M} UTC. "
                f"Grænsen er {limit:.0f} kW ({self.threshold_ratio:.0%} af {site.grid_capacity.kw:.0f} kW)"
            ),
        )
