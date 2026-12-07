"""REST-endpoints (adapter). Oversætter HTTP til use cases i SmartChargingService.

Ladestandere bruger X-Device-Key, driften bruger X-Operator-Key (se app/security.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from app import metrics
from app.domain.errors import SiteNotFound
from app.domain.events import EventType
from app.domain.model import ChargePoint, ChargingSession, Location, PeakPlan, Power, SessionStatus, Site
from app.persistence import SqlSiteRepository
from app.schemas import (
    ChargePointOut,
    ChargePointStatusIn,
    EventOut,
    ForecastOut,
    ForecastPointOut,
    MeterValueIn,
    MeterValueResultOut,
    PeakPlanOut,
    SessionOut,
    SessionResultOut,
    SessionStartIn,
    SessionStopIn,
    SiteIn,
    SiteOut,
)
from app.security import enforce_rate_limit, require_device_key, require_operator_key
from app.service import SmartChargingService


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def get_repository(session: Annotated[Session, Depends(get_session)]) -> SqlSiteRepository:
    return SqlSiteRepository(session)


def get_service(
    request: Request, repository: Annotated[SqlSiteRepository, Depends(get_repository)]
) -> SmartChargingService:
    state = request.app.state
    return SmartChargingService(
        repository,
        state.forecaster,
        state.policy,
        state.weather,
        state.notifier,
        clock=state.clock,
        on_event=metrics.observe_event,
    )


Service = Annotated[SmartChargingService, Depends(get_service)]
Repository = Annotated[SqlSiteRepository, Depends(get_repository)]
Device = [Depends(require_device_key)]
Operator = [Depends(require_operator_key)]

router = APIRouter(prefix="/api/v1", dependencies=[Depends(enforce_rate_limit)])


# --- Oversættelse til API-kontrakten -------------------------------------------------


def _session_out(s: ChargingSession) -> SessionOut:
    return SessionOut(
        session_id=s.session_id,
        charge_point_id=s.charge_point_id,
        status=s.status,
        requested_kw=s.requested.kw,
        allocated_kw=s.allocated.kw,
        measured_kw=s.measured.kw if s.measured else None,
        started_at=s.started_at,
        ended_at=s.ended_at,
        energy_kwh=s.energy.kwh if s.energy else None,
    )


def _plan_out(plan: PeakPlan | None) -> PeakPlanOut | None:
    if plan is None:
        return None
    return PeakPlanOut(peak_hours=list(plan.peak_hours), session_cap_kw=plan.session_cap.kw, reason=plan.reason)


def _site_out(site: Site) -> SiteOut:
    return SiteOut(
        site_id=site.site_id,
        name=site.name,
        customer_id=site.customer_id,
        site_type=site.site_type,
        grid_capacity_kw=site.grid_capacity.kw,
        total_allocated_kw=site.total_allocated(),
        capacity_exceeded=site.capacity_exceeded,
        charge_points=[
            ChargePointOut(
                charge_point_id=cp.charge_point_id,
                vendor=cp.vendor,
                max_power_kw=cp.max_power.kw,
                status=cp.status,
                last_error_code=cp.last_error_code,
            )
            for cp in site.charge_points.values()
        ],
        active_sessions=[_session_out(s) for s in site.sessions.values()],
        peak_plan=_plan_out(site.peak_plan),
    )


# --- Ladesteder (driften) -----------------------------------------------------------


@router.post(
    "/sites",
    response_model=SiteOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=Operator,
    tags=["Ladesteder"],
    summary="Registrér et ladested med ladestandere",
)
def register_site(body: SiteIn, service: Service) -> SiteOut:
    site = service.register_site(
        body.site_id,
        body.name,
        body.customer_id,
        body.site_type,
        body.grid_capacity_kw,
        Location(body.latitude, body.longitude),
        [ChargePoint(cp.charge_point_id, Power(cp.max_power_kw), cp.vendor) for cp in body.charge_points],
    )
    return _site_out(site)


@router.get(
    "/sites", response_model=list[SiteOut], dependencies=Operator, tags=["Ladesteder"], summary="List ladesteder"
)
def list_sites(repository: Repository) -> list[SiteOut]:
    return [_site_out(repository.get(site_id)) for site_id in repository.list_site_ids()]


@router.get(
    "/sites/{site_id}",
    response_model=SiteOut,
    dependencies=Operator,
    tags=["Ladesteder"],
    summary="Ladestedets tilstand: kapacitet, tildelt effekt, sessioner og spidslastplan",
)
def get_site(site_id: str, repository: Repository) -> SiteOut:
    return _site_out(repository.get(site_id))


@router.get(
    "/sites/{site_id}/sessions",
    response_model=list[SessionOut],
    dependencies=Operator,
    tags=["Ladesteder"],
    summary="List ladesessioner",
)
def list_sessions(
    site_id: str,
    repository: Repository,
    session_status: Annotated[SessionStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[SessionOut]:
    if not repository.exists(site_id):
        raise SiteNotFound(f"Ladestedet {site_id} findes ikke")
    return [_session_out(s) for s in repository.list_sessions(site_id, session_status, limit)]


# --- Ladestandere (via OCPP-gatewayen) ------------------------------------------------


@router.post(
    "/sites/{site_id}/sessions",
    response_model=SessionResultOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=Device,
    tags=["Ladestandere"],
    summary="Start en ladesession og få tildelt effekt",
    responses={200: {"description": "Sessionen var allerede startet (samme session_id): ingen ændring"}},
)
def start_session(site_id: str, body: SessionStartIn, service: Service, response: Response) -> SessionResultOut:
    outcome = service.start_session(site_id, body.session_id, body.charge_point_id, body.requested_kw, body.started_at)
    if not outcome.created:
        response.status_code = status.HTTP_200_OK
    metrics.set_allocated(site_id, outcome.total_allocated_kw)
    return SessionResultOut(
        session=_session_out(outcome.session),
        created=outcome.created,
        site_total_allocated_kw=outcome.total_allocated_kw,
    )


@router.post(
    "/sites/{site_id}/sessions/{session_id}/stop",
    response_model=SessionOut,
    dependencies=Device,
    tags=["Ladestandere"],
    summary="Afslut en ladesession og frigiv effekten til de øvrige",
)
def stop_session(site_id: str, session_id: str, body: SessionStopIn, service: Service) -> SessionOut:
    return _session_out(service.end_session(site_id, session_id, body.energy_kwh, body.ended_at))


@router.post(
    "/sites/{site_id}/meter-values",
    response_model=MeterValueResultOut,
    dependencies=Device,
    tags=["Ladestandere"],
    summary="Målt effekt fra en ladestander (OCPP MeterValues)",
)
def meter_value(site_id: str, body: MeterValueIn, service: Service) -> MeterValueResultOut:
    total = service.record_meter_value(site_id, body.charge_point_id, body.power_kw, body.measured_at)
    return MeterValueResultOut(site_measured_total_kw=total)


@router.post(
    "/sites/{site_id}/charge-points/{charge_point_id}/status",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=Device,
    tags=["Ladestandere"],
    summary="Ladestanderen melder fejl eller er klar igen (OCPP StatusNotification)",
)
def charge_point_status(site_id: str, charge_point_id: str, body: ChargePointStatusIn, service: Service) -> None:
    if body.status == "FAULTED":
        service.report_fault(site_id, charge_point_id, body.error_code or "Unknown", body.at)
    else:
        service.report_recovered(site_id, charge_point_id, body.at)


# --- Belastningsprognose og spidslast (driften) -----------------------------------------


@router.post(
    "/sites/{site_id}/forecasts",
    response_model=ForecastOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=Operator,
    tags=["Prognose"],
    summary="Lav en belastningsprognose og beslut, om der skal en spidslastplan til",
)
def create_forecast(site_id: str, service: Service, hours: Annotated[int, Query(ge=1, le=24)] = 24) -> ForecastOut:
    outcome = service.forecast_and_plan(site_id, hours)
    forecast = outcome.forecast
    return ForecastOut(
        forecast_id=outcome.forecast_id,
        site_id=forecast.site_id,
        created_at=forecast.created_at,
        source=forecast.source,
        model_version=forecast.model_version,
        fallback_reason=forecast.fallback_reason,
        points=[ForecastPointOut(hour_start=p.hour_start, expected_kw=p.expected.kw) for p in forecast.points],
        peak_plan=_plan_out(outcome.plan),
    )


@router.get(
    "/sites/{site_id}/forecasts/latest",
    response_model=ForecastOut,
    dependencies=Operator,
    tags=["Prognose"],
    summary="Seneste prognose for ladestedet",
)
def latest_forecast(site_id: str, repository: Repository) -> ForecastOut:
    record = repository.latest_forecast(site_id)
    if record is None:
        raise SiteNotFound(f"Ingen prognose for {site_id} endnu")
    return ForecastOut(
        forecast_id=record.forecast_id,
        site_id=record.site_id,
        created_at=record.created_at,
        source=record.source,
        model_version=record.model_version,
        fallback_reason=record.fallback_reason,
        points=[ForecastPointOut(**p) for p in record.points],
        peak_plan=PeakPlanOut(**record.peak_plan) if record.peak_plan else None,
    )


# --- Domain events (driften) -------------------------------------------------------------


@router.get(
    "/events",
    response_model=list[EventOut],
    dependencies=Operator,
    tags=["Domain events"],
    summary="List domain events",
)
def list_events(
    repository: Repository,
    site_id: str | None = None,
    event_type: EventType | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[EventOut]:
    return [
        EventOut(
            event_id=e.event_id,
            event_type=e.event_type.value,
            site_id=e.site_id,
            charge_point_id=e.charge_point_id,
            occurred_at=e.occurred_at,
            causation_id=e.causation_id,
            payload=e.payload,
        )
        for e in repository.list_events(site_id, event_type, limit)
    ]
