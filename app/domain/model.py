"""Domænemodel for bounded context'en Load Management (smart charging), VoltEdges core subdomain.

Modulet er ren Python uden afhængighed af web-framework eller database (ports & adapters,
Khononov 2021, kap. 8), så forretningsreglerne kan testes isoleret.

Ubiquitous language (dansk → kode):
    Ladested          Site              sted med én nettilslutning og flere ladestandere (aggregate root)
    Nettilslutning    grid_capacity     den effekt, ladestedet højst må trække fra elnettet (aftalt med netselskabet)
    Ladestander       ChargePoint       fysisk lader med eget id (entitet)
    Ladesession       ChargingSession   her: fra en bil er tilsluttet og godkendt, til den kobles fra (entitet)
    Effekttildeling   allocated         de kW, en session må trække lige nu
    Spidslastplan     PeakPlan          timer, hvor effekten pr. bil begrænses, fordi prognosen viser spidsbelastning

"Ladesession" betyder noget andet i Billing & Settlement, hvor sessionen er afregningsgrundlaget
(kWh × tarif). Derfor er de to bounded contexts adskilt (casen, afsnit A4.2).

Aggregatets invarianter (håndhæves kun her, i Site):
    1. Summen af tildelt effekt overstiger aldrig nettilslutningens kapacitet.
    2. Hver aktiv session får mindst minimumseffekten (1,4 kW) og aldrig mere, end den beder om.
    3. En ladestander har højst én aktiv session, og en ladestander i fejl kan ikke starte en session.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.errors import (
    ChargePointNotFound,
    ChargePointUnavailable,
    InvalidValue,
    SessionNotFound,
    SiteAtCapacity,
)
from app.domain.events import DomainEvent, EventType, utcnow


def floor_hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


# --- Value objects ------------------------------------------------------------


@dataclass(frozen=True)
class Power:
    """Effekt i kilowatt. Kan ikke være negativ."""

    kw: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.kw) or self.kw < 0:
            raise InvalidValue(f"Effekt skal være et endeligt tal ≥ 0 kW, fik {self.kw}")


@dataclass(frozen=True)
class Energy:
    """Energi i kilowatt-timer. Kan ikke være negativ."""

    kwh: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.kwh) or self.kwh < 0:
            raise InvalidValue(f"Energi skal være et endeligt tal ≥ 0 kWh, fik {self.kwh}")


@dataclass(frozen=True)
class Location:
    """Ladestedets placering. Bruges til vejrdata i belastningsprognosen."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
            raise InvalidValue(f"Ugyldig placering ({self.latitude}, {self.longitude})")


# Under ca. 6 A pr. fase stopper mange biler med at lade (IEC 61851). 6 A enfaset ≈ 1,4 kW.
MIN_SESSION_POWER = Power(1.4)


class SiteType(StrEnum):
    """Kundetyperne fra casen (A1). Typen præger, hvornår der lades, og bruges i prognosen."""

    PUBLIC = "PUBLIC"  # kommuner: offentlige ladepladser
    RESIDENTIAL = "RESIDENTIAL"  # boligforeninger og ejendomme
    PARKING = "PARKING"  # parkeringsoperatører
    FLEET = "FLEET"  # erhverv og bilflåder


class ChargePointStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    CHARGING = "CHARGING"
    FAULTED = "FAULTED"


class SessionStatus(StrEnum):
    ACTIVE = "ACTIVE"
    ENDED = "ENDED"
    INTERRUPTED = "INTERRUPTED"  # ladestanderen gik i fejl under sessionen


@dataclass(frozen=True)
class PeakPlan:
    """Spidslastplan: i de angivne timer må hver session højst få `session_cap`.

    Så kan flere biler lade samtidig uden at overskride nettilslutningen, i stedet for at de
    første biler tager hele kapaciteten.
    """

    peak_hours: tuple[datetime, ...]
    session_cap: Power
    reason: str

    def applies_at(self, at: datetime) -> bool:
        return floor_hour(at) in self.peak_hours


# --- Entiteter ------------------------------------------------------------------


@dataclass
class ChargePoint:
    """Ladestander. Har identitet og livscyklus, derfor en entitet."""

    charge_point_id: str
    max_power: Power
    vendor: str = "ukendt"
    status: ChargePointStatus = ChargePointStatus.AVAILABLE
    last_error_code: str | None = None
    faulted_at: datetime | None = None


@dataclass
class ChargingSession:
    """Ladesession, mens bilen er tilsluttet. Får sin effekt tildelt af ladestedet."""

    session_id: str
    charge_point_id: str
    requested: Power
    started_at: datetime
    allocated: Power = field(default_factory=lambda: Power(0.0))
    measured: Power | None = None
    status: SessionStatus = SessionStatus.ACTIVE
    ended_at: datetime | None = None
    energy: Energy | None = None

    def duration_minutes(self) -> float | None:
        if self.ended_at is None:
            return None
        return round((self.ended_at - self.started_at) / timedelta(minutes=1), 1)


# --- Fordelingsreglen -------------------------------------------------------------


def fair_share(demands: Mapping[str, float], capacity_kw: float) -> dict[str, float]:
    """Fordeler kapaciteten retfærdigt (water-filling).

    Ingen session får mere, end den beder om. Det, der er tilbage, deles ligeligt mellem resten.
    Summen af tildelingerne overstiger aldrig kapaciteten.
    """
    allocation: dict[str, float] = {}
    remaining = capacity_kw
    pending = sorted(demands.items(), key=lambda item: (item[1], item[0]))
    while pending:
        share = remaining / len(pending)
        session_id, demand = pending[0]
        if demand <= share:
            allocation[session_id] = demand
            remaining -= demand
            pending.pop(0)
        else:
            for session_id, _ in pending:
                allocation[session_id] = math.floor(share * 10) / 10  # rundes ned, så summen holder
            break
    return allocation


# --- Aggregate: Site ----------------------------------------------------------------


@dataclass
class Site:
    """Ladested og aggregate root. Al effektstyring på stedet går gennem dette objekt.

    Aggregatet omfatter de aktive sessioner, fordi invariant 1 (summen af tildelt effekt) kun
    kan håndhæves, hvis alle tildelinger på stedet ændres i samme transaktion.
    `version` bruges til optimistisk samtidighedskontrol i repository'et.
    """

    site_id: str
    name: str
    customer_id: str  # reference til kunden i CRM (Customer & Contract, en anden bounded context)
    site_type: SiteType
    grid_capacity: Power
    location: Location
    charge_points: dict[str, ChargePoint] = field(default_factory=dict)
    sessions: dict[str, ChargingSession] = field(default_factory=dict)  # kun aktive sessioner
    peak_plan: PeakPlan | None = None
    capacity_exceeded: bool = False
    version: int = 0
    _events: list[DomainEvent] = field(default_factory=list, repr=False, compare=False)
    _interrupted: ChargingSession | None = field(default=None, repr=False, compare=False)

    # -- oprettelse

    @classmethod
    def register(
        cls,
        site_id: str,
        name: str,
        customer_id: str,
        site_type: SiteType,
        grid_capacity: Power,
        location: Location,
        charge_points: list[ChargePoint],
    ) -> Site:
        if grid_capacity.kw < MIN_SESSION_POWER.kw:
            raise InvalidValue(f"Nettilslutningen skal være mindst {MIN_SESSION_POWER.kw} kW")
        if not charge_points:
            raise InvalidValue("Et ladested skal have mindst én ladestander")
        ids = [cp.charge_point_id for cp in charge_points]
        if len(set(ids)) != len(ids):
            raise InvalidValue("Ladestandernes id'er skal være unikke")
        for cp in charge_points:
            if cp.max_power.kw < MIN_SESSION_POWER.kw:
                raise InvalidValue(f"{cp.charge_point_id} kan ikke levere minimumseffekten {MIN_SESSION_POWER.kw} kW")
        site = cls(
            site_id=site_id,
            name=name,
            customer_id=customer_id,
            site_type=site_type,
            grid_capacity=grid_capacity,
            location=location,
            charge_points={cp.charge_point_id: cp for cp in charge_points},
        )
        site._record(
            EventType.SITE_REGISTERED,
            {
                "name": name,
                "customer_id": customer_id,
                "site_type": site_type.value,
                "grid_capacity_kw": grid_capacity.kw,
                "charge_points": len(charge_points),
            },
        )
        return site

    # -- kommandoer

    def start_session(self, session_id: str, charge_point_id: str, requested: Power, at: datetime) -> ChargingSession:
        """En bil er tilsluttet og godkendt. Tildeler effekt uden at bryde invariant 1 og 2."""
        if session_id in self.sessions:
            return self.sessions[session_id]  # idempotent: samme besked to gange giver samme session
        charge_point = self._charge_point(charge_point_id)
        if charge_point.status is not ChargePointStatus.AVAILABLE:
            raise ChargePointUnavailable(
                f"{charge_point_id} er {charge_point.status.value} og kan ikke starte en session"
            )
        if requested.kw < MIN_SESSION_POWER.kw:
            raise InvalidValue(f"En session skal bede om mindst {MIN_SESSION_POWER.kw} kW")

        session = ChargingSession(session_id, charge_point_id, requested, started_at=at)
        allocation = fair_share(self._demands(at, extra=session), self.grid_capacity.kw)
        if min(allocation.values()) < MIN_SESSION_POWER.kw:
            raise SiteAtCapacity(
                f"{self.site_id} kan ikke give {len(allocation)} sessioner mindst {MIN_SESSION_POWER.kw} kW "
                f"inden for nettilslutningens {self.grid_capacity.kw} kW"
            )

        self.sessions[session_id] = session
        charge_point.status = ChargePointStatus.CHARGING
        changes = self._apply(allocation, skip=session_id)
        started = self._record(
            EventType.CHARGING_SESSION_STARTED,
            {
                "session_id": session_id,
                "requested_kw": requested.kw,
                "allocated_kw": session.allocated.kw,
                "curtailed": session.allocated.kw < self._demand(session, at),
                "peak_plan_active": self.peak_plan is not None and self.peak_plan.applies_at(at),
            },
            charge_point_id=charge_point_id,
            at=at,
        )
        self._record_reallocation(changes, reason="ny session", causation_id=started.event_id, at=at)
        return session

    def end_session(self, session_id: str, energy: Energy, at: datetime) -> ChargingSession:
        """Bilen er koblet fra. Den frigjorte effekt fordeles mellem de øvrige sessioner."""
        session = self.sessions.pop(session_id, None)
        if session is None:
            raise SessionNotFound(f"Ingen aktiv session {session_id} på {self.site_id}")
        session.status = SessionStatus.ENDED
        session.ended_at = at
        session.energy = energy
        charge_point = self.charge_points[session.charge_point_id]
        if charge_point.status is ChargePointStatus.CHARGING:
            charge_point.status = ChargePointStatus.AVAILABLE
        ended = self._record(
            EventType.CHARGING_SESSION_ENDED,
            {"session_id": session_id, "energy_kwh": energy.kwh, "duration_minutes": session.duration_minutes()},
            charge_point_id=session.charge_point_id,
            at=at,
        )
        self._rebalance(at, reason="session afsluttet", causation_id=ended.event_id)
        return session

    def register_meter_value(self, charge_point_id: str, power: Power, at: datetime) -> float:
        """Måling fra ladestanderen (OCPP MeterValues). Returnerer ladestedets samlede målte effekt.

        Nogle ladestandere overholder ikke den tildelte grænse (leverandørvariation, casen A4.1).
        Overstiger den målte effekt kapaciteten, rejses GridCapacityExceeded, så driften kan reagere.
        """
        self._charge_point(charge_point_id)
        for session in self.sessions.values():
            if session.charge_point_id == charge_point_id:
                session.measured = power
        total = round(sum(s.measured.kw for s in self.sessions.values() if s.measured is not None), 1)
        exceeded = total > self.grid_capacity.kw
        if exceeded and not self.capacity_exceeded:  # kun én hændelse pr. overskridelse, ikke en pr. måling
            self._record(
                EventType.GRID_CAPACITY_EXCEEDED,
                {"measured_total_kw": total, "grid_capacity_kw": self.grid_capacity.kw},
                charge_point_id=charge_point_id,
                at=at,
            )
        self.capacity_exceeded = exceeded
        return total

    def report_fault(self, charge_point_id: str, error_code: str, at: datetime) -> None:
        """Ladestanderen melder fejl. En aktiv session på den afbrydes, og effekten fordeles igen."""
        charge_point = self._charge_point(charge_point_id)
        if charge_point.status is ChargePointStatus.FAULTED:
            return
        interrupted = next((s for s in self.sessions.values() if s.charge_point_id == charge_point_id), None)
        if interrupted is not None:
            del self.sessions[interrupted.session_id]
            interrupted.status = SessionStatus.INTERRUPTED
            interrupted.ended_at = at
        charge_point.status = ChargePointStatus.FAULTED
        charge_point.last_error_code = error_code
        charge_point.faulted_at = at
        faulted = self._record(
            EventType.CHARGE_POINT_FAULTED,
            {
                "error_code": error_code,
                "interrupted_session_id": interrupted.session_id if interrupted else None,
            },
            charge_point_id=charge_point_id,
            at=at,
        )
        self._interrupted = interrupted
        self._rebalance(at, reason="ladestander i fejl", causation_id=faulted.event_id)

    def report_recovered(self, charge_point_id: str, at: datetime) -> None:
        charge_point = self._charge_point(charge_point_id)
        if charge_point.status is not ChargePointStatus.FAULTED:
            return
        downtime = round((at - charge_point.faulted_at) / timedelta(minutes=1), 1) if charge_point.faulted_at else None
        charge_point.status = ChargePointStatus.AVAILABLE
        charge_point.faulted_at = None
        self._record(
            EventType.CHARGE_POINT_RECOVERED,
            {"downtime_minutes": downtime, "last_error_code": charge_point.last_error_code},
            charge_point_id=charge_point_id,
            at=at,
        )

    def apply_peak_plan(self, plan: PeakPlan, at: datetime, causation_id: str | None = None) -> None:
        """Handling på beslutningen PeakRiskDetected: begræns effekten pr. session i spidslasttimerne."""
        self.peak_plan = plan
        applied = self._record(
            EventType.PEAK_PLAN_APPLIED,
            {
                "peak_hours": [h.isoformat() for h in plan.peak_hours],
                "session_cap_kw": plan.session_cap.kw,
                "reason": plan.reason,
            },
            causation_id=causation_id,
            at=at,
        )
        self._rebalance(at, reason="spidslastplan", causation_id=applied.event_id)

    def lift_peak_plan(self, at: datetime, causation_id: str | None = None) -> None:
        """Den nye prognose viser ingen spidslast: effekten pr. bil må igen gå op til standerens maksimum."""
        if self.peak_plan is None:
            return
        self.peak_plan = None
        lifted = self._record(
            EventType.PEAK_PLAN_LIFTED, {"reason": "ingen spidslast i ny prognose"}, causation_id=causation_id, at=at
        )
        self._rebalance(at, reason="spidslastplan ophævet", causation_id=lifted.event_id)

    # -- forespørgsler

    def total_allocated(self) -> float:
        return round(sum(s.allocated.kw for s in self.sessions.values()), 1)

    def pull_events(self) -> list[DomainEvent]:
        """Afleverer de events, aggregatet har rejst, til application service'en, som gemmer dem."""
        events, self._events = self._events, []
        return events

    def take_interrupted(self) -> ChargingSession | None:
        """Den session, en fejl på ladestanderen afbrød, så repository'et kan gemme dens sluttilstand."""
        interrupted, self._interrupted = self._interrupted, None
        return interrupted

    # -- interne hjælpere

    def _charge_point(self, charge_point_id: str) -> ChargePoint:
        charge_point = self.charge_points.get(charge_point_id)
        if charge_point is None:
            raise ChargePointNotFound(f"{charge_point_id} hører ikke til ladestedet {self.site_id}")
        return charge_point

    def _demand(self, session: ChargingSession, at: datetime) -> float:
        """Det, sessionen kan bruge: hvad bilen beder om, hvad standeren kan, og evt. spidslastloftet."""
        demand = min(session.requested.kw, self.charge_points[session.charge_point_id].max_power.kw)
        if self.peak_plan is not None and self.peak_plan.applies_at(at):
            demand = min(demand, self.peak_plan.session_cap.kw)
        return demand

    def _demands(self, at: datetime, extra: ChargingSession | None = None) -> dict[str, float]:
        sessions = list(self.sessions.values()) + ([extra] if extra else [])
        return {s.session_id: self._demand(s, at) for s in sessions}

    def _apply(self, allocation: Mapping[str, float], skip: str | None = None) -> list[dict]:
        changes = []
        for session_id, kw in allocation.items():
            session = self.sessions[session_id]
            if session_id != skip and session.allocated.kw != kw:
                changes.append({"session_id": session_id, "from_kw": session.allocated.kw, "to_kw": kw})
            session.allocated = Power(kw)
        return changes

    def _rebalance(self, at: datetime, reason: str, causation_id: str | None) -> None:
        if not self.sessions:
            return
        changes = self._apply(fair_share(self._demands(at), self.grid_capacity.kw))
        self._record_reallocation(changes, reason, causation_id, at)

    def _record_reallocation(
        self, changes: list[dict], reason: str, causation_id: str | None, at: datetime | None = None
    ) -> None:
        if changes:
            self._record(
                EventType.POWER_REALLOCATED,
                {"reason": reason, "changes": changes, "total_allocated_kw": self.total_allocated()},
                causation_id=causation_id,
                at=at,
            )

    def _record(
        self,
        event_type: EventType,
        payload: dict,
        charge_point_id: str | None = None,
        causation_id: str | None = None,
        at: datetime | None = None,
    ) -> DomainEvent:
        event = DomainEvent(
            event_type=event_type,
            site_id=self.site_id,
            payload=payload,
            charge_point_id=charge_point_id,
            causation_id=causation_id,
            occurred_at=at or utcnow(),
        )
        self._events.append(event)
        return event
