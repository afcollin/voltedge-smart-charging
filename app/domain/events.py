"""Domain events i Load Management. Navngivet i datid og gemt append-only i tabellen domain_events.

Event-flowet følger Event Storming-boardet (detection → evaluation → resolution):

    ChargingSessionStarted → PowerReallocated → ChargingSessionEnded     (effektstyring i drift)
    GridCapacityExceeded, ChargePointFaulted                             (detection: noget er galt)
    LoadForecastCreated → PeakRiskDetected → PeakPlanApplied             (prognose → beslutning → handling)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class EventType(StrEnum):
    SITE_REGISTERED = "SiteRegistered"
    CHARGING_SESSION_STARTED = "ChargingSessionStarted"
    POWER_REALLOCATED = "PowerReallocated"
    CHARGING_SESSION_ENDED = "ChargingSessionEnded"
    GRID_CAPACITY_EXCEEDED = "GridCapacityExceeded"
    CHARGE_POINT_FAULTED = "ChargePointFaulted"
    CHARGE_POINT_RECOVERED = "ChargePointRecovered"
    LOAD_FORECAST_CREATED = "LoadForecastCreated"
    PEAK_RISK_DETECTED = "PeakRiskDetected"
    PEAK_PLAN_APPLIED = "PeakPlanApplied"
    PEAK_PLAN_LIFTED = "PeakPlanLifted"


@dataclass(frozen=True)
class DomainEvent:
    """Noget, der er sket i domænet. Ændres og slettes aldrig."""

    event_type: EventType
    site_id: str
    payload: dict[str, Any]
    charge_point_id: str | None = None
    causation_id: str | None = None  # id på det event, der udløste dette event
    event_id: str = field(default_factory=new_id)
    occurred_at: datetime = field(default_factory=utcnow)
