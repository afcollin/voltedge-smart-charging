"""Metrics til Prometheus og Grafana (observability).

/metrics udstiller to slags målinger (to perspektiver, jf. underviserens feedback):
- Drift (RED-metoden): antal kald, fejl og svartider pr. endpoint
- Domænet: sessioner, begrænsninger, afvisninger, overskridelser af nettilslutningen og prognoser

Domænemålingerne tælles ud fra de domain events, servicen rejser (observe_event), så domænet og
servicen ikke selv kender til Prometheus.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

from app.domain.events import DomainEvent, EventType

# --- Drift ---
HTTP_REQUESTS = Counter("http_requests_total", "HTTP-kald pr. endpoint og statuskode", ["method", "route", "status"])
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "Svartid pr. endpoint",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

# --- Domænet (Load Management) ---
DOMAIN_EVENTS = Counter("voltedge_domain_events_total", "Domain events pr. type", ["event_type"])
SESSIONS_STARTED = Counter(
    "voltedge_sessions_started_total", "Startede ladesessioner, og om de fik mindre end ønsket", ["curtailed"]
)
SESSIONS_REJECTED = Counter(
    "voltedge_sessions_rejected_total", "Afviste sessioner, fordi nettilslutningen var fuldt udnyttet"
)
FORECASTS = Counter("voltedge_forecasts_total", "Belastningsprognoser pr. kilde (model eller fallback)", ["source"])
SESSION_ENERGY = Histogram(
    "voltedge_session_energy_kwh",
    "Leveret energi pr. afsluttet session",
    buckets=(1, 5, 10, 20, 30, 40, 60, 80, 120),
)
ALLOCATED_KW = Gauge("voltedge_site_allocated_kw", "Tildelt effekt lige nu pr. ladested", ["site_id"])


def observe_event(event: DomainEvent) -> None:
    DOMAIN_EVENTS.labels(event_type=event.event_type.value).inc()
    if event.event_type is EventType.CHARGING_SESSION_STARTED:
        SESSIONS_STARTED.labels(curtailed=str(bool(event.payload.get("curtailed"))).lower()).inc()
    elif event.event_type is EventType.CHARGING_SESSION_ENDED:
        SESSION_ENERGY.observe(float(event.payload.get("energy_kwh", 0.0)))
    elif event.event_type is EventType.LOAD_FORECAST_CREATED:
        FORECASTS.labels(source=str(event.payload.get("source"))).inc()


def observe_rejected_session() -> None:
    SESSIONS_REJECTED.inc()


def set_allocated(site_id: str, kw: float) -> None:
    ALLOCATED_KW.labels(site_id=site_id).set(kw)
