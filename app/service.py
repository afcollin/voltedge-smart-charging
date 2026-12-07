"""Application service: orkestrerer use cases i Load Management.

Servicen henter aggregatet, kalder domænet, gemmer resultatet i én transaktion og notificerer driften.
Selve forretningsreglerne ligger i app/domain.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, TypeVar

from app.domain.errors import InvalidValue, SiteAlreadyExists
from app.domain.events import DomainEvent, EventType, utcnow
from app.domain.forecasting import LoadForecast, LoadForecastService, PeakRiskPolicy
from app.domain.model import (
    ChargePoint,
    ChargingSession,
    Energy,
    Location,
    PeakPlan,
    Power,
    Site,
    SiteType,
    floor_hour,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")

# Events, driften (24/7) skal have besked om med det samme
NOTIFY_EVENTS = {EventType.GRID_CAPACITY_EXCEEDED, EventType.CHARGE_POINT_FAULTED, EventType.PEAK_RISK_DETECTED}

# Tidsstempler fra ladestandere må ikke ligge mere end dette ude i fremtiden (forkert ur i standeren)
MAX_CLOCK_SKEW = timedelta(minutes=5)


class ConcurrencyConflict(Exception):
    """En anden instans har ændret samme ladested samtidig (optimistisk låsning)."""


class SiteRepository(Protocol):
    """Port til persistering. Implementeres af SqlSiteRepository."""

    def exists(self, site_id: str) -> bool: ...
    def add(self, site: Site) -> None: ...
    def get(self, site_id: str) -> Site: ...
    def save(self, site: Site, finished: Sequence[ChargingSession] = ()) -> None: ...
    def find_session(self, session_id: str) -> tuple[str, ChargingSession] | None: ...
    def add_events(self, events: Sequence[DomainEvent]) -> None: ...
    def record_load_sample(self, site_id: str, hour_start: datetime, total_kw: float) -> None: ...
    def hourly_load(self, site_id: str, start: datetime, end: datetime) -> dict[datetime, float]: ...
    def save_forecast(self, forecast_id: str, forecast: LoadForecast, plan: PeakPlan | None) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class WeatherProvider(Protocol):
    """Port til vejrdata (temperatur pr. time). Adaptere ligger i app/weather.py."""

    def temperatures(self, location: Location, hours: Sequence[datetime]) -> list[float]: ...


class Notifier(Protocol):
    """Port til notifikation af driften (fx Teams-kanal via webhook)."""

    def notify(self, event: DomainEvent) -> None: ...


@dataclass(frozen=True)
class SessionOutcome:
    session: ChargingSession
    created: bool  # False, hvis samme session allerede var startet (idempotent gentagelse)
    total_allocated_kw: float


@dataclass(frozen=True)
class ForecastOutcome:
    forecast_id: str
    forecast: LoadForecast
    plan: PeakPlan | None


class SmartChargingService:
    def __init__(
        self,
        repository: SiteRepository,
        forecaster: LoadForecastService,
        policy: PeakRiskPolicy,
        weather: WeatherProvider,
        notifier: Notifier,
        clock: Callable[[], datetime] = utcnow,
        on_event: Callable[[DomainEvent], None] | None = None,
    ) -> None:
        self._repo = repository
        self._forecaster = forecaster
        self._policy = policy
        self._weather = weather
        self._notifier = notifier
        self._clock = clock
        self._on_event = on_event  # fx metrics.observe_event

    # -- use cases

    def register_site(
        self,
        site_id: str,
        name: str,
        customer_id: str,
        site_type: SiteType,
        grid_capacity_kw: float,
        location: Location,
        charge_points: list[ChargePoint],
    ) -> Site:
        if self._repo.exists(site_id):
            raise SiteAlreadyExists(f"Ladestedet {site_id} findes allerede")
        site = Site.register(site_id, name, customer_id, site_type, Power(grid_capacity_kw), location, charge_points)
        self._repo.add(site)
        self._finish(site.pull_events())
        return site

    def start_session(
        self, site_id: str, session_id: str, charge_point_id: str, requested_kw: float, at: datetime | None = None
    ) -> SessionOutcome:
        at = self._timestamp(at)

        def attempt() -> SessionOutcome:
            existing = self._repo.find_session(session_id)
            if existing is not None and existing[0] == site_id:
                # Samme besked er modtaget før (ladestanderen sender igen efter et timeout): ingen ny effekt
                site = self._repo.get(site_id)
                return SessionOutcome(existing[1], created=False, total_allocated_kw=site.total_allocated())
            site = self._repo.get(site_id)
            session = site.start_session(session_id, charge_point_id, Power(requested_kw), at)
            self._repo.save(site)
            self._finish(site.pull_events())
            return SessionOutcome(session, created=True, total_allocated_kw=site.total_allocated())

        return self._with_retry(attempt)

    def end_session(
        self, site_id: str, session_id: str, energy_kwh: float, at: datetime | None = None
    ) -> ChargingSession:
        at = self._timestamp(at)

        def attempt() -> ChargingSession:
            site = self._repo.get(site_id)
            session = site.end_session(session_id, Energy(energy_kwh), at)
            self._repo.save(site, finished=[session])
            self._finish(site.pull_events())
            return session

        return self._with_retry(attempt)

    def record_meter_value(
        self, site_id: str, charge_point_id: str, power_kw: float, at: datetime | None = None
    ) -> float:
        at = self._timestamp(at)

        def attempt() -> float:
            site = self._repo.get(site_id)
            total = site.register_meter_value(charge_point_id, Power(power_kw), at)
            self._repo.save(site)
            # Telemetri gemmes som timegennemsnit (til prognose og BI), ikke som domain events
            self._repo.record_load_sample(site_id, floor_hour(at), total)
            self._finish(site.pull_events())
            return total

        return self._with_retry(attempt)

    def report_fault(self, site_id: str, charge_point_id: str, error_code: str, at: datetime | None = None) -> None:
        at = self._timestamp(at)

        def attempt() -> None:
            site = self._repo.get(site_id)
            site.report_fault(charge_point_id, error_code, at)
            interrupted = site.take_interrupted()
            self._repo.save(site, finished=[interrupted] if interrupted else [])
            self._finish(site.pull_events())

        self._with_retry(attempt)

    def report_recovered(self, site_id: str, charge_point_id: str, at: datetime | None = None) -> None:
        at = self._timestamp(at)

        def attempt() -> None:
            site = self._repo.get(site_id)
            site.report_recovered(charge_point_id, at)
            self._repo.save(site)
            self._finish(site.pull_events())

        self._with_retry(attempt)

    def forecast_and_plan(self, site_id: str, hours: int = 24) -> ForecastOutcome:
        """Prognose → beslutning → handling.

        1. LoadForecastService forudsiger belastningen time for time (ML-model eller fallback)
        2. PeakRiskPolicy vurderer, om der er spidslastrisiko (beslutningen)
        3. Ladestedet anvender eller ophæver en spidslastplan (handlingen)
        """
        if not 1 <= hours <= 24:
            raise InvalidValue("Prognosen kan laves for 1-24 timer frem")
        now = self._clock()
        start = floor_hour(now) + timedelta(hours=1)
        hour_list = [start + timedelta(hours=k) for k in range(hours)]

        def attempt() -> ForecastOutcome:
            site = self._repo.get(site_id)
            history = self._repo.hourly_load(site_id, start - timedelta(weeks=5), start)
            temperatures = self._weather.temperatures(site.location, hour_list)
            forecast = self._forecaster.forecast(site, start, temperatures, history, now)
            peak = forecast.peak()
            created = DomainEvent(
                EventType.LOAD_FORECAST_CREATED,
                site_id,
                {
                    "source": forecast.source,
                    "model_version": forecast.model_version,
                    "fallback_reason": forecast.fallback_reason,
                    "hours": hours,
                    "peak_kw": peak.expected.kw,
                    "peak_hour": peak.hour_start.isoformat(),
                },
            )
            events = [created]
            plan = self._policy.assess(site, forecast)
            if plan is not None:
                risk = DomainEvent(
                    EventType.PEAK_RISK_DETECTED,
                    site_id,
                    {
                        "peak_hours": [h.isoformat() for h in plan.peak_hours],
                        "peak_kw": peak.expected.kw,
                        "grid_capacity_kw": site.grid_capacity.kw,
                        "threshold_ratio": self._policy.threshold_ratio,
                    },
                    causation_id=created.event_id,
                )
                events.append(risk)
                site.apply_peak_plan(plan, now, causation_id=risk.event_id)
            else:
                site.lift_peak_plan(now, causation_id=created.event_id)
            events.extend(site.pull_events())
            self._repo.save(site)
            self._repo.save_forecast(created.event_id, forecast, plan)
            self._finish(events)
            if forecast.source == "fallback":
                logger.warning(
                    "Prognose lavet med fallback",
                    extra={"site_id": site_id, "error": forecast.fallback_reason},
                )
            return ForecastOutcome(created.event_id, forecast, plan)

        return self._with_retry(attempt)

    # -- hjælpere

    def _timestamp(self, at: datetime | None) -> datetime:
        now = self._clock()
        if at is None:
            return now
        if at.tzinfo is None:
            raise InvalidValue("Tidsstempler skal have tidszone, fx 2026-12-07T17:00:00Z")
        if at > now + MAX_CLOCK_SKEW:
            raise InvalidValue("Tidsstemplet ligger i fremtiden. Er uret i ladestanderen forkert?")
        return at

    def _finish(self, events: Sequence[DomainEvent]) -> None:
        """Gemmer events og committer. Notifikation sker først efter commit, så der kun varsles om gemte data."""
        self._repo.add_events(events)
        self._repo.commit()
        for event in events:
            logger.info(
                event.event_type.value,
                extra={"event_type": event.event_type.value, "site_id": event.site_id},
            )
            if self._on_event is not None:
                self._on_event(event)
            if event.event_type in NOTIFY_EVENTS:
                self._notifier.notify(event)

    def _with_retry(self, attempt: Callable[[], T]) -> T:
        try:
            return attempt()
        except ConcurrencyConflict:
            # En anden instans nåede at ændre ladestedet. Rul tilbage, hent den nye tilstand, og prøv én gang til.
            self._repo.rollback()
            logger.warning("Samtidig ændring af ladestedet – prøver igen")
            return attempt()
