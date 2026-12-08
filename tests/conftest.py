"""Fælles test-fixtures.

Integrationstestene kører mod SQLite lokalt og mod en rigtig PostgreSQL i CI (TEST_DATABASE_URL),
så persisteringen også er testet mod den database, der bruges i drift.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.config import Settings
from app.domain.events import DomainEvent
from app.main import create_app
from app.persistence import Base

DEVICE_KEY = "test-device-key"
OPERATOR_KEY = "test-operator-key"
NOW = datetime(2026, 12, 7, 15, 30, tzinfo=UTC)  # en mandag eftermiddag


class FakeModel:
    """Test-dobbelt for den trænede model: returnerer en fast værdi pr. time."""

    version = "test-1"

    def __init__(self, value: float = 50.0, fail: bool = False) -> None:
        self.value = value
        self.fail = fail
        self.rows: list[Sequence[float]] = []

    def predict(self, rows: Sequence[Sequence[float]]) -> list[float]:
        if self.fail:
            raise RuntimeError("modellen er nede")
        self.rows = list(rows)
        return [self.value] * len(rows)


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[DomainEvent] = []

    def notify(self, event: DomainEvent) -> None:
        self.sent.append(event)


class FixedClock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


def _database_url(tmp_path) -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        engine = create_engine(url)
        Base.metadata.drop_all(engine)  # hver test starter med en tom database
        engine.dispose()
        return url
    return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"


@pytest.fixture
def make_client(tmp_path, notifier, clock) -> Iterator[Callable[..., TestClient]]:
    """Fabrik til testklienter, så den enkelte test kan ændre indstillinger og model."""
    opened: list[TestClient] = []

    def _make(model=None, raise_server_exceptions: bool = True, **overrides) -> TestClient:
        settings = Settings(
            _env_file=None,
            database_url=_database_url(tmp_path) if not opened else opened[0].app.state.settings.database_url,
            device_api_key=DEVICE_KEY,
            operator_api_key=OPERATOR_KEY,
            environment="test",
            log_level="WARNING",
            **overrides,
        )
        app = create_app(settings=settings, notifier=notifier, model=model, clock=clock)
        test_client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
        test_client.__enter__()  # kører app'ens lifespan (opretter tabeller)
        opened.append(test_client)
        return test_client

    yield _make
    for test_client in opened:
        test_client.__exit__(None, None, None)


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


def device(**extra) -> dict[str, str]:
    return {"X-Device-Key": DEVICE_KEY, **extra}


def operator(**extra) -> dict[str, str]:
    return {"X-Operator-Key": OPERATOR_KEY, **extra}


def site_body(site_id: str = "VE-TEST-01", capacity: float = 40, charge_points: int = 5, max_kw: float = 22) -> dict:
    return {
        "site_id": site_id,
        "name": "Testladested",
        "customer_id": "C-999",
        "site_type": "RESIDENTIAL",
        "grid_capacity_kw": capacity,
        "latitude": 55.67,
        "longitude": 12.57,
        "charge_points": [
            {"charge_point_id": f"CP-T-{i:02d}", "max_power_kw": max_kw, "vendor": "VoltBox"}
            for i in range(1, charge_points + 1)
        ],
    }
