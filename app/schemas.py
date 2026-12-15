"""API-kontrakten (API-first). Pydantic validerer input, og FastAPI genererer Swagger ud fra den.

Inputvalidering er første forsvarslinje: id'er skal følge et fast mønster, og effekt og energi skal
ligge i et fysisk muligt interval. Ellers afvises kaldet med 422, før det når domænet.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.model import ChargePointStatus, SessionStatus, SiteType

SITE_ID = r"^[A-Z0-9][A-Z0-9-]{2,39}$"
CHARGE_POINT_ID = r"^[A-Z0-9][A-Z0-9-]{2,39}$"
SESSION_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$"
ERROR_CODE = r"^[A-Za-z0-9_.-]{1,60}$"


class ChargePointIn(BaseModel):
    charge_point_id: str = Field(pattern=CHARGE_POINT_ID, examples=["CP-AAR-01-01"])
    max_power_kw: float = Field(ge=1.4, le=400, examples=[22])
    vendor: str = Field(default="ukendt", max_length=60, pattern=r"^[\w .-]*$", examples=["Zaptec"])


class SiteIn(BaseModel):
    site_id: str = Field(pattern=SITE_ID, examples=["VE-AAR-01"])
    name: str = Field(min_length=2, max_length=120, examples=["Aarhus C offentlig parkering"])
    customer_id: str = Field(pattern=r"^[A-Z0-9-]{2,40}$", examples=["C-101"])
    site_type: SiteType
    grid_capacity_kw: float = Field(gt=0, le=20000, examples=[120])
    latitude: float = Field(ge=-90, le=90, examples=[56.15])
    longitude: float = Field(ge=-180, le=180, examples=[10.2])
    charge_points: list[ChargePointIn] = Field(min_length=1, max_length=200)


class SessionStartIn(BaseModel):
    session_id: str = Field(
        pattern=SESSION_ID, description="Ladestanderens transaktions-id (OCPP)", examples=["TEST-1"]
    )
    charge_point_id: str = Field(pattern=CHARGE_POINT_ID, examples=["CP-AAR-01-01"])
    requested_kw: float = Field(ge=1.4, le=400, description="Den effekt, bilen beder om", examples=[11])
    started_at: datetime | None = Field(default=None, description="Udelades: serverens tid (UTC)")


class SessionStopIn(BaseModel):
    energy_kwh: float = Field(ge=0, le=500, description="Leveret energi i sessionen", examples=[18.4])
    ended_at: datetime | None = None


class MeterValueIn(BaseModel):
    charge_point_id: str = Field(pattern=CHARGE_POINT_ID, examples=["CP-AAR-01-01"])
    power_kw: float = Field(ge=0, le=1000, description="Målt effekt lige nu (OCPP MeterValues)", examples=[11])
    measured_at: datetime | None = None


class ChargePointStatusIn(BaseModel):
    status: Literal["FAULTED", "AVAILABLE"]
    error_code: str | None = Field(default=None, pattern=ERROR_CODE, examples=["GroundFailure"])
    at: datetime | None = None


class ChargePointOut(BaseModel):
    charge_point_id: str
    vendor: str
    max_power_kw: float
    status: ChargePointStatus
    last_error_code: str | None


class SessionOut(BaseModel):
    session_id: str
    charge_point_id: str
    status: SessionStatus
    requested_kw: float
    allocated_kw: float
    measured_kw: float | None
    started_at: datetime
    ended_at: datetime | None
    energy_kwh: float | None


class PeakPlanOut(BaseModel):
    peak_hours: list[datetime]
    session_cap_kw: float
    reason: str


class SiteOut(BaseModel):
    site_id: str
    name: str
    customer_id: str
    site_type: SiteType
    grid_capacity_kw: float
    total_allocated_kw: float
    capacity_exceeded: bool
    charge_points: list[ChargePointOut]
    active_sessions: list[SessionOut]
    peak_plan: PeakPlanOut | None


class SessionResultOut(BaseModel):
    session: SessionOut
    created: bool = Field(description="False, hvis samme session_id allerede var modtaget (idempotent)")
    site_total_allocated_kw: float


class MeterValueResultOut(BaseModel):
    site_measured_total_kw: float


class ForecastPointOut(BaseModel):
    hour_start: datetime
    expected_kw: float


class ForecastOut(BaseModel):
    forecast_id: str
    site_id: str
    created_at: datetime
    source: str = Field(description="model eller fallback")
    model_version: str | None
    fallback_reason: str | None
    points: list[ForecastPointOut]
    peak_plan: PeakPlanOut | None = Field(description="Beslutningen: spidslastplan, hvis der er risiko")


class EventOut(BaseModel):
    event_id: str
    event_type: str
    site_id: str
    charge_point_id: str | None
    occurred_at: datetime
    causation_id: str | None
    payload: dict


class HealthOut(BaseModel):
    status: str
    database: str
    environment: str
    version: str
    model: str
