"""Vejrdata til belastningsprognosen (adaptere til porten WeatherProvider).

Kulde øger ladebehovet (batteriopvarmning, flere korte ture), så temperaturen er en feature i modellen.

* OpenMeteoWeather henter en timeprognose fra Open-Meteo (gratis, ingen nøgle, CC BY 4.0).
* ClimateNormalWeather bruger danske normaltemperaturer og er fallback, hvis API'et ikke svarer.
  En ekstern tjeneste må aldrig vælte prognosen (design for failure).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import datetime

import httpx

from app.domain.model import Location

logger = logging.getLogger(__name__)

# Månedsmiddeltemperatur i Danmark, normalperioden 1991-2020 (DMI), januar først
_MONTHLY_NORMAL_C = (1.5, 1.4, 3.4, 7.4, 11.7, 14.9, 17.4, 17.2, 13.8, 9.6, 5.4, 2.6)


class ClimateNormalWeather:
    """Normaltemperatur for måned og tidspunkt: koldest ved solopgang, varmest om eftermiddagen."""

    def temperatures(self, location: Location, hours: Sequence[datetime]) -> list[float]:
        return [
            round(_MONTHLY_NORMAL_C[h.month - 1] + 3.0 * math.cos((h.hour - 14) / 24 * 2 * math.pi), 1) for h in hours
        ]


class OpenMeteoWeather:
    URL = "https://api.open-meteo.com/v1/forecast"

    def __init__(self, fallback: ClimateNormalWeather | None = None, timeout_seconds: float = 3.0) -> None:
        self._fallback = fallback or ClimateNormalWeather()
        self._timeout = timeout_seconds

    def temperatures(self, location: Location, hours: Sequence[datetime]) -> list[float]:
        try:
            response = httpx.get(
                self.URL,
                params={
                    "latitude": location.latitude,
                    "longitude": location.longitude,
                    "hourly": "temperature_2m",
                    "timezone": "UTC",
                    "forecast_days": 3,
                },
                timeout=self._timeout,
            )
            response.raise_for_status()
            data = response.json()["hourly"]
            by_hour = dict(zip(data["time"], data["temperature_2m"], strict=True))
            return [float(by_hour[h.strftime("%Y-%m-%dT%H:00")]) for h in hours]
        except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
            logger.warning("Vejr-API'et svarede ikke – bruger normaltemperaturer", extra={"error": type(exc).__name__})
            return self._fallback.temperatures(location, hours)
