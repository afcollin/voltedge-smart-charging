"""Indlæser demodata (syntetiske ladesteder og seks ugers belastningshistorik) i en tom database.

Bruges lokalt og i Azure, når SEED_DEMO_DATA=true, så prognosen har historik at arbejde med.
Historikken flyttes et helt antal uger frem, så den slutter tæt på nu, uden at ugedagene forskubbes.
Filerne laves af data/generate.py.
"""

from __future__ import annotations

import csv
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.domain.model import ChargePoint, Location, Power, Site, SiteType
from app.persistence import SqlSiteRepository, _utc

logger = logging.getLogger(__name__)


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def seed_demo_data(session_factory: sessionmaker[Session], data_dir: str | Path, now: datetime) -> int:
    """Returnerer antal indlæste ladesteder (0, hvis databasen ikke var tom eller filerne mangler)."""
    data = Path(data_dir)
    if not (data / "sites.csv").exists():
        logger.warning("Demodata mangler – kør python data/generate.py", extra={"path": str(data)})
        return 0
    with session_factory() as session:
        repo = SqlSiteRepository(session)
        if repo.list_site_ids():
            return 0  # kun i en tom database, så rigtige data aldrig overskrives

        charge_points: dict[str, list[ChargePoint]] = defaultdict(list)
        for row in _read(data / "charge_points.csv"):
            charge_points[row["site_id"]].append(
                ChargePoint(row["charge_point_id"], Power(float(row["max_power_kw"])), row["vendor"])
            )
        sites = _read(data / "sites.csv")
        for row in sites:
            site = Site.register(
                row["site_id"],
                row["name"],
                row["customer_id"],
                SiteType(row["site_type"]),
                Power(float(row["grid_capacity_kw"])),
                Location(float(row["latitude"]), float(row["longitude"])),
                charge_points[row["site_id"]],
            )
            repo.add(site)
            repo.add_events(site.pull_events())

        loads: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
        for row in _read(data / "hourly_load.csv"):
            loads[row["site_id"]].append((_utc(datetime.fromisoformat(row["hour_start"])), float(row["delivered_kw"])))
        last = max(hour for rows in loads.values() for hour, _ in rows)
        shift = timedelta(weeks=max(0, (now - timedelta(hours=1) - last) // timedelta(weeks=1)))
        for site_id, rows in loads.items():
            repo.add_hourly_load(site_id, [(hour + shift, kw) for hour, kw in rows])
        repo.commit()
        logger.info(f"Demodata indlæst: {len(sites)} ladesteder, historik flyttet {shift.days} dage frem")
        return len(sites)
