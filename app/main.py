"""Opstart af VoltEdge Smart Charging API (bounded context Load Management).

Kør lokalt:   uvicorn app.main:create_app --factory --reload
Swagger:      http://localhost:8000/docs
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app import __version__, metrics
from app.api import router
from app.config import Settings
from app.domain.errors import (
    ChargePointNotFound,
    ChargePointUnavailable,
    DomainError,
    InvalidValue,
    SessionNotFound,
    SiteAlreadyExists,
    SiteAtCapacity,
    SiteNotFound,
)
from app.domain.events import new_id, utcnow
from app.domain.forecasting import LoadForecastModel, LoadForecastService, PeakRiskPolicy
from app.domain.model import Power
from app.logging_setup import configure_logging
from app.ml_adapter import load_model
from app.notifier import LogNotifier, WebhookNotifier
from app.persistence import create_db_engine, create_session_factory, database_is_healthy, init_db
from app.schemas import HealthOut
from app.security import RateLimiter, client_ip
from app.seed import seed_demo_data
from app.service import Notifier, WeatherProvider
from app.weather import ClimateNormalWeather, OpenMeteoWeather

logger = logging.getLogger("app")

DESCRIPTION = """
MVP for **VoltEdge Mobility A/S**, bounded context **Load Management** (smart charging, core subdomain).

Ladestedet fordeler nettilslutningens kapacitet mellem bilerne, der lader, og en belastningsprognose
(ML-model som domain service) afgør, om effekten pr. bil skal begrænses i de kommende timer.

* **Ladestandere** (via OCPP-gatewayen) bruger headeren `X-Device-Key`
* **Driften** bruger headeren `X-Operator-Key`

Klik på **Authorize** for at angive nøglerne.
"""

_ERROR_STATUS: dict[type[DomainError], int] = {
    InvalidValue: 422,
    SiteNotFound: 404,
    ChargePointNotFound: 404,
    SessionNotFound: 404,
    ChargePointUnavailable: 409,
    SiteAtCapacity: 409,
    SiteAlreadyExists: 409,
}
_REQUEST_ID = re.compile(r"^[A-Za-z0-9\-]{1,64}$")

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # browseren må ikke gætte indholdstypen
    "Cross-Origin-Resource-Policy": "same-origin",  # andre websites må ikke indlejre svarene
    "X-Frame-Options": "DENY",  # Swagger-siden må ikke vises i en iframe (clickjacking)
}

_LOAD_FROM_SETTINGS: Any = object()


def create_app(
    settings: Settings | None = None,
    notifier: Notifier | None = None,
    model: LoadForecastModel | None = _LOAD_FROM_SETTINGS,
    weather: WeatherProvider | None = None,
    clock: Callable[[], datetime] = utcnow,
) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    if model is _LOAD_FROM_SETTINGS:
        model = load_model(settings.model_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_db(engine)
        if settings.seed_demo_data:
            seed_demo_data(session_factory, settings.demo_data_dir, clock())
        logger.info(f"VoltEdge Smart Charging API {__version__} startet ({settings.environment})")
        yield
        engine.dispose()

    app = FastAPI(
        title="VoltEdge Smart Charging API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.clock = clock
    app.state.forecaster = LoadForecastService(model)
    app.state.policy = PeakRiskPolicy(settings.peak_threshold_ratio, Power(settings.peak_session_cap_kw))
    if weather is None:
        weather = OpenMeteoWeather() if settings.weather_api_enabled else ClimateNormalWeather()
    app.state.weather = weather
    if notifier is None:
        notifier = WebhookNotifier(settings.notify_webhook_url) if settings.notify_webhook_url else LogNotifier()
    app.state.notifier = notifier
    app.state.rate_limiter = RateLimiter(settings.rate_limit_per_minute) if settings.rate_limit_per_minute > 0 else None

    @app.middleware("http")
    async def audit_log(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """Audit-log: hvert kald logges med tid, klient, endpoint, statuskode og varighed. Aldrig API-nøgler."""
        incoming = request.headers.get("X-Request-ID", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else new_id()
        request.state.request_id = request_id
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            _observe_http(request, 500, start)
            raise
        _observe_http(request, response.status_code, start)
        response.headers["X-Request-ID"] = request_id
        response.headers.update(_SECURITY_HEADERS)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if request.url.path in ("/health", "/metrics") and response.status_code == 200:
            return response  # health probes og Prometheus ville ellers drukne de rigtige kald i loggen
        logger.info(
            "HTTP-request",
            extra={
                "request_id": request_id,
                "client_ip": client_ip(request),
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1),
            },
        )
        return response

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """Fejl sikkert: detaljer i loggen, kun en generisk besked og et request-id til klienten."""
        request_id = getattr(request.state, "request_id", None) or new_id()
        logger.error("Uventet fejl", exc_info=exc, extra={"request_id": request_id, "path": request.url.path})
        return JSONResponse(
            status_code=500,
            content={
                "error": "InternalServerError",
                "detail": "Der opstod en intern fejl. Kontakt driften og oplys request_id.",
                "request_id": request_id,
            },
            headers={"X-Request-ID": request_id},
        )

    @app.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        status_code = next((code for cls, code in _ERROR_STATUS.items() if isinstance(exc, cls)), 400)
        if isinstance(exc, SiteAtCapacity):
            metrics.observe_rejected_session()
        logger.warning(
            str(exc), extra={"path": request.url.path, "status_code": status_code, "error": type(exc).__name__}
        )
        return JSONResponse(status_code=status_code, content={"error": type(exc).__name__, "detail": str(exc)})

    @app.get("/health", response_model=HealthOut, tags=["Drift"], summary="Health check til monitorering")
    def health(response: Response) -> HealthOut:
        healthy = database_is_healthy(app.state.session_factory)
        if not healthy:
            response.status_code = 503
        version = app.state.forecaster.model_version
        return HealthOut(
            status="ok" if healthy else "degraded",
            database="ok" if healthy else "unavailable",
            environment=settings.environment,
            version=__version__,
            model=f"model:{version}" if version else "fallback",
        )

    if settings.metrics_enabled:

        @app.get("/metrics", include_in_schema=False)
        def prometheus_metrics() -> Response:
            return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.include_router(router)
    return app


def _observe_http(request: Request, status_code: int, start: float) -> None:
    if request.url.path == "/metrics":
        return
    # Endpoint-skabelonen (fx /api/v1/sites/{site_id}) i stedet for den konkrete sti, så antallet af
    # tidsserier ikke vokser med hvert id. Ukendte stier (404) samles under "unmatched".
    route = getattr(request.scope.get("route"), "path", None)
    if route is None:
        route = "unmatched" if status_code == 404 else request.url.path
    metrics.HTTP_REQUESTS.labels(method=request.method, route=route, status=str(status_code)).inc()
    metrics.HTTP_DURATION.labels(method=request.method, route=route).observe(time.perf_counter() - start)
