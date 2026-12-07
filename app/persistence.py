"""Persistering (adapter): ladesteder, ladestandere, sessioner, domain events, timebelastning og prognoser.

Databasen er PostgreSQL (Docker og Azure) og SQLite i tests. Kun dette modul kender til tabellerne.

Datamodellen følger domænemodellen:
    sites               aggregate root Site (med versionsnummer til optimistisk låsning)
    charge_points       entiteten ChargePoint (hører til ét ladested)
    charging_sessions   entiteten ChargingSession (aktive og afsluttede)
    domain_events       event log: append-only, ændres og slettes aldrig
    site_hourly_load    telemetri aggregeret pr. time (input til prognosen og BI)
    load_forecasts      prognoser og den spidslastplan, de førte til
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Engine,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    create_engine,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.domain.errors import SiteNotFound
from app.domain.events import DomainEvent, EventType, utcnow
from app.domain.forecasting import LoadForecast
from app.domain.model import (
    ChargePoint,
    ChargePointStatus,
    ChargingSession,
    Energy,
    Location,
    PeakPlan,
    Power,
    SessionStatus,
    Site,
    SiteType,
)
from app.service import ConcurrencyConflict

logger = logging.getLogger(__name__)


def _utc(value: datetime | None) -> datetime | None:
    """SQLite gemmer ikke tidszonen. Alt gemmes i UTC, så naive værdier fra databasen er UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


class SiteRecord(Base):
    __tablename__ = "sites"

    site_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    customer_id: Mapped[str] = mapped_column(String(40), index=True)
    site_type: Mapped[str] = mapped_column(String(20))
    grid_capacity_kw: Mapped[float] = mapped_column(Float)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    capacity_exceeded: Mapped[bool] = mapped_column(Boolean, default=False)
    peak_plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Optimistisk låsning: UPDATE ... WHERE version = <den version, vi læste>. Rammer den 0 rækker, har en
    # anden instans ændret ladestedet imens, og SQLAlchemy rejser StaleDataError.
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    __mapper_args__ = {"version_id_col": version}


class ChargePointRecord(Base):
    __tablename__ = "charge_points"

    charge_point_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    site_id: Mapped[str] = mapped_column(ForeignKey("sites.site_id"), index=True)
    vendor: Mapped[str] = mapped_column(String(60))
    max_power_kw: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(15))
    last_error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    faulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionRecord(Base):
    __tablename__ = "charging_sessions"
    # Databasen håndhæver også invariant 3: højst én aktiv session pr. ladestander (defense in depth)
    __table_args__ = (
        Index(
            "uq_active_session_per_charge_point",
            "charge_point_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
            sqlite_where=text("status = 'ACTIVE'"),
        ),
    )

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    site_id: Mapped[str] = mapped_column(ForeignKey("sites.site_id"), index=True)
    charge_point_id: Mapped[str] = mapped_column(ForeignKey("charge_points.charge_point_id"))
    status: Mapped[str] = mapped_column(String(15), index=True)
    requested_kw: Mapped[float] = mapped_column(Float)
    allocated_kw: Mapped[float] = mapped_column(Float)
    measured_kw: Mapped[float | None] = mapped_column(Float, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    energy_kwh: Mapped[float | None] = mapped_column(Float, nullable=True)


class EventRecord(Base):
    """Event log: hvert domain event er én række, der aldrig opdateres eller slettes.

    `sequence` er et fortløbende nummer, der giver en entydig rækkefølge, også når flere events
    i samme transaktion har samme tidsstempel.
    """

    __tablename__ = "domain_events"

    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True)
    event_type: Mapped[str] = mapped_column(String(40), index=True)
    site_id: Mapped[str] = mapped_column(String(40), index=True)
    charge_point_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    causation_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class HourlyLoadRecord(Base):
    """Telemetri aggregeret pr. time: gennemsnitlig samlet effekt på ladestedet."""

    __tablename__ = "site_hourly_load"

    site_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    avg_kw: Mapped[float] = mapped_column(Float)
    samples: Mapped[int] = mapped_column(Integer)


class ForecastRecord(Base):
    __tablename__ = "load_forecasts"

    forecast_id: Mapped[str] = mapped_column(String(36), primary_key=True)  # = id på LoadForecastCreated
    site_id: Mapped[str] = mapped_column(String(40), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    source: Mapped[str] = mapped_column(String(20))
    model_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    fallback_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    points: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    peak_plan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


# --- Oversættelse mellem domæne og tabeller ----------------------------------------


def _plan_to_json(plan: PeakPlan | None) -> dict[str, Any] | None:
    if plan is None:
        return None
    return {
        "peak_hours": [h.isoformat() for h in plan.peak_hours],
        "session_cap_kw": plan.session_cap.kw,
        "reason": plan.reason,
    }


def _plan_from_json(data: dict[str, Any] | None) -> PeakPlan | None:
    if not data:
        return None
    return PeakPlan(
        peak_hours=tuple(_utc(datetime.fromisoformat(h)) for h in data["peak_hours"]),
        session_cap=Power(data["session_cap_kw"]),
        reason=data["reason"],
    )


def _to_session(record: SessionRecord) -> ChargingSession:
    return ChargingSession(
        session_id=record.session_id,
        charge_point_id=record.charge_point_id,
        requested=Power(record.requested_kw),
        started_at=_utc(record.started_at),
        allocated=Power(record.allocated_kw),
        measured=Power(record.measured_kw) if record.measured_kw is not None else None,
        status=SessionStatus(record.status),
        ended_at=_utc(record.ended_at),
        energy=Energy(record.energy_kwh) if record.energy_kwh is not None else None,
    )


def _to_event(record: EventRecord) -> DomainEvent:
    return DomainEvent(
        event_type=EventType(record.event_type),
        site_id=record.site_id,
        payload=record.payload,
        charge_point_id=record.charge_point_id,
        causation_id=record.causation_id,
        event_id=record.event_id,
        occurred_at=_utc(record.occurred_at),
    )


class SqlSiteRepository:
    def __init__(self, session: Session) -> None:
        self._session = session
        # SQLAlchemy holder kun svage referencer til indlæste rækker. Vi holder fast i dem, så den
        # version, der blev læst, også er den, der tjekkes ved gem (optimistisk låsning).
        self._loaded: dict[str, SiteRecord] = {}

    # -- aggregatet

    def exists(self, site_id: str) -> bool:
        return self._session.get(SiteRecord, site_id) is not None

    def add(self, site: Site) -> None:
        self._session.add(
            SiteRecord(
                site_id=site.site_id,
                name=site.name,
                customer_id=site.customer_id,
                site_type=site.site_type.value,
                grid_capacity_kw=site.grid_capacity.kw,
                latitude=site.location.latitude,
                longitude=site.location.longitude,
                capacity_exceeded=site.capacity_exceeded,
                peak_plan=_plan_to_json(site.peak_plan),
                updated_at=utcnow(),
            )
        )
        self._session.flush()  # ladestedet skal findes, før ladestanderne peger på det (fremmednøgle)
        self._loaded[site.site_id] = self._session.get(SiteRecord, site.site_id)
        site.version = self._loaded[site.site_id].version
        for cp in site.charge_points.values():
            self._session.add(
                ChargePointRecord(
                    charge_point_id=cp.charge_point_id,
                    site_id=site.site_id,
                    vendor=cp.vendor,
                    max_power_kw=cp.max_power.kw,
                    status=cp.status.value,
                    last_error_code=cp.last_error_code,
                    faulted_at=cp.faulted_at,
                )
            )

    def get(self, site_id: str) -> Site:
        record = self._session.get(SiteRecord, site_id)
        if record is None:
            raise SiteNotFound(f"Ladestedet {site_id} findes ikke")
        self._loaded[site_id] = record
        charge_points = self._session.scalars(
            select(ChargePointRecord)
            .where(ChargePointRecord.site_id == site_id)
            .order_by(ChargePointRecord.charge_point_id)
        )
        sessions = self._session.scalars(
            select(SessionRecord).where(
                SessionRecord.site_id == site_id, SessionRecord.status == SessionStatus.ACTIVE.value
            )
        )
        return Site(
            site_id=record.site_id,
            name=record.name,
            customer_id=record.customer_id,
            site_type=SiteType(record.site_type),
            grid_capacity=Power(record.grid_capacity_kw),
            location=Location(record.latitude, record.longitude),
            charge_points={
                cp.charge_point_id: ChargePoint(
                    charge_point_id=cp.charge_point_id,
                    max_power=Power(cp.max_power_kw),
                    vendor=cp.vendor,
                    status=ChargePointStatus(cp.status),
                    last_error_code=cp.last_error_code,
                    faulted_at=_utc(cp.faulted_at),
                )
                for cp in charge_points
            },
            sessions={s.session_id: _to_session(s) for s in sessions},
            peak_plan=_plan_from_json(record.peak_plan),
            capacity_exceeded=record.capacity_exceeded,
            version=record.version,
        )

    def save(self, site: Site, finished: Sequence[ChargingSession] = ()) -> None:
        record = self._loaded.get(site.site_id) or self._session.get(SiteRecord, site.site_id)
        if record is None:
            raise SiteNotFound(f"Ladestedet {site.site_id} findes ikke")
        if record.version != site.version:
            raise ConcurrencyConflict(f"{site.site_id} er ændret siden version {site.version}")
        # Uden autoflush skrives alt samlet i flush() nedenfor, så en konflikt altid fanges dér
        with self._session.no_autoflush:
            record.capacity_exceeded = site.capacity_exceeded
            record.peak_plan = _plan_to_json(site.peak_plan)
            record.updated_at = utcnow()  # rækken opdateres altid, så versionen altid tjekkes og tælles op
            for cp in site.charge_points.values():
                cp_record = self._session.get(ChargePointRecord, cp.charge_point_id)
                cp_record.status = cp.status.value
                cp_record.last_error_code = cp.last_error_code
                cp_record.faulted_at = cp.faulted_at
            for session in [*site.sessions.values(), *finished]:
                self._upsert_session(site.site_id, session)
        try:
            self._session.flush()
        except (StaleDataError, IntegrityError) as exc:
            self._session.rollback()
            self._loaded.clear()
            raise ConcurrencyConflict(f"{site.site_id} blev ændret samtidig") from exc
        site.version = record.version

    def _upsert_session(self, site_id: str, session: ChargingSession) -> None:
        record = self._session.get(SessionRecord, session.session_id)
        if record is None:
            record = SessionRecord(session_id=session.session_id, site_id=site_id)
            self._session.add(record)
        record.charge_point_id = session.charge_point_id
        record.status = session.status.value
        record.requested_kw = session.requested.kw
        record.allocated_kw = session.allocated.kw
        record.measured_kw = session.measured.kw if session.measured else None
        record.started_at = session.started_at
        record.ended_at = session.ended_at
        record.energy_kwh = session.energy.kwh if session.energy else None

    def find_session(self, session_id: str) -> tuple[str, ChargingSession] | None:
        record = self._session.get(SessionRecord, session_id)
        return (record.site_id, _to_session(record)) if record else None

    # -- events, telemetri og prognoser

    def add_events(self, events: Sequence[DomainEvent]) -> None:
        for event in events:
            self._session.add(
                EventRecord(
                    event_id=event.event_id,
                    event_type=event.event_type.value,
                    site_id=event.site_id,
                    charge_point_id=event.charge_point_id,
                    occurred_at=event.occurred_at,
                    causation_id=event.causation_id,
                    payload=event.payload,
                )
            )

    def record_load_sample(self, site_id: str, hour_start: datetime, total_kw: float) -> None:
        record = self._session.get(HourlyLoadRecord, (site_id, hour_start))
        if record is None:
            self._session.add(HourlyLoadRecord(site_id=site_id, hour_start=hour_start, avg_kw=total_kw, samples=1))
        else:
            record.avg_kw = round((record.avg_kw * record.samples + total_kw) / (record.samples + 1), 2)
            record.samples += 1

    def add_hourly_load(self, site_id: str, rows: Sequence[tuple[datetime, float]]) -> None:
        """Bruges ved indlæsning af historik (seed af demodata)."""
        self._session.add_all(
            HourlyLoadRecord(site_id=site_id, hour_start=hour, avg_kw=kw, samples=60) for hour, kw in rows
        )

    def hourly_load(self, site_id: str, start: datetime, end: datetime) -> dict[datetime, float]:
        rows = self._session.execute(
            select(HourlyLoadRecord.hour_start, HourlyLoadRecord.avg_kw).where(
                HourlyLoadRecord.site_id == site_id,
                HourlyLoadRecord.hour_start >= start,
                HourlyLoadRecord.hour_start < end,
            )
        )
        return {_utc(hour): kw for hour, kw in rows}

    def save_forecast(self, forecast_id: str, forecast: LoadForecast, plan: PeakPlan | None) -> None:
        self._session.add(
            ForecastRecord(
                forecast_id=forecast_id,
                site_id=forecast.site_id,
                created_at=forecast.created_at,
                source=forecast.source,
                model_version=forecast.model_version,
                fallback_reason=forecast.fallback_reason,
                points=[
                    {"hour_start": p.hour_start.isoformat(), "expected_kw": p.expected.kw} for p in forecast.points
                ],
                peak_plan=_plan_to_json(plan),
            )
        )

    # -- forespørgsler til API'et (read side)

    def list_site_ids(self) -> list[str]:
        return list(self._session.scalars(select(SiteRecord.site_id).order_by(SiteRecord.site_id)))

    def list_sessions(
        self, site_id: str, status: SessionStatus | None = None, limit: int = 50
    ) -> list[ChargingSession]:
        query = (
            select(SessionRecord)
            .where(SessionRecord.site_id == site_id)
            .order_by(SessionRecord.started_at.desc())
            .limit(limit)
        )
        if status is not None:
            query = query.where(SessionRecord.status == status.value)
        return [_to_session(r) for r in self._session.scalars(query)]

    def list_events(
        self, site_id: str | None = None, event_type: EventType | None = None, limit: int = 50
    ) -> list[DomainEvent]:
        query = select(EventRecord).order_by(EventRecord.sequence.desc()).limit(limit)
        if site_id is not None:
            query = query.where(EventRecord.site_id == site_id)
        if event_type is not None:
            query = query.where(EventRecord.event_type == event_type.value)
        return [_to_event(r) for r in self._session.scalars(query)]

    def latest_forecast(self, site_id: str) -> ForecastRecord | None:
        return self._session.scalars(
            select(ForecastRecord)
            .where(ForecastRecord.site_id == site_id)
            .order_by(ForecastRecord.created_at.desc())
            .limit(1)
        ).first()

    def commit(self) -> None:
        try:
            self._session.commit()
        except (StaleDataError, IntegrityError) as exc:
            self._session.rollback()
            self._loaded.clear()
            raise ConcurrencyConflict("Ændringen strider mod en anden samtidig ændring") from exc

    def rollback(self) -> None:
        self._session.rollback()
        self._loaded.clear()


def create_db_engine(database_url: str) -> Engine:
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(
        database_url,
        pool_pre_ping=True,
        connect_args=connect_args,
        json_serializer=lambda obj: json.dumps(obj, ensure_ascii=False),  # gem fx "afbrudt" og "°C" læsbart
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def init_db(engine: Engine, attempts: int = 10, delay_seconds: float = 2.0) -> None:
    """Opretter tabellerne. Prøver igen, hvis databasen endnu ikke er klar (fx ved opstart i Docker)."""
    for attempt in range(1, attempts + 1):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            if attempt == attempts:
                raise
            logger.warning(f"Database ikke klar (forsøg {attempt}/{attempts}), prøver igen om {delay_seconds}s")
            time.sleep(delay_seconds)


def database_is_healthy(session_factory: sessionmaker[Session]) -> bool:
    try:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
        return True
    except OperationalError:
        logger.exception("Health check: databasen svarer ikke")
        return False
