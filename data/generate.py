"""Genererer syntetiske data for VoltEdge Mobility A/S.

Eksamensopgaven tillader syntetiske data (afsnit 1.2). Alle navne er opdigtede. Temperaturerne er
rigtige målinger fra Open-Meteo (CC BY 4.0), så sammenhængen mellem kulde og ladebehov er realistisk.

Kør:  python data/generate.py            (bruger data/external/weather_hourly.csv, hvis den findes)
      python data/generate.py --refresh-weather

Simuleringen time for time pr. ladested:
  1. Biler ankommer (Poisson) efter kundetypens døgnprofil, vækst i elbiler (+30 % om året) og temperatur
  2. En bil får en ledig ladestander, ellers mistes den (lost_arrivals)
  3. Smart charging fordeler nettilslutningens kapacitet ligeligt (samme regel som app/domain/model.py)
  4. Bilen kører, når den skal, også selvom den ikke er fuldt opladet (unmet energy)
  5. Ladestandere går i fejl med en leverandørafhængig fejlrate (casen A4.1) og kan ikke bruges imens

Output (UTF-8 CSV, tider i UTC):
  data/synthetic/customers.csv           CRM: kunder i casens segmenter
  data/synthetic/contracts.csv           CRM: kontrakter med SLA (oppetid) og priser
  data/synthetic/sites.csv               ladesteder
  data/synthetic/charge_points.csv       ladestandere
  data/synthetic/sessions.csv            ladesessioner (svarer til udtræk fra Load Management og Billing)
  data/synthetic/site_hourly_load.csv    belastning pr. time: demand_kw (ønsket) og delivered_kw (leveret)
  data/synthetic/charge_point_faults.csv fejl og nedetid pr. ladestander (operations data)
  data/external/weather_hourly.csv       temperatur pr. time og by (Open-Meteo)
  data/demo/*.csv                        de seneste seks uger til seed af API'et
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
START = datetime(2025, 1, 1, tzinfo=UTC)
END = datetime(2026, 12, 1, tzinfo=UTC)  # til og med 30. november 2026
SEED = 42
DEMO_WEEKS = 6
MIN_KW = 1.4

CITIES = {
    "Aarhus": (56.15, 10.20),
    "København": (55.67, 12.57),
    "Odense": (55.40, 10.39),
    "Kolding": (55.49, 9.47),
    "Aalborg": (57.05, 9.92),
}

CUSTOMERS = [
    ("C-101", "Kommune Midt (fiktiv)", "Kommune"),
    ("C-102", "Nordlys Boligforening (fiktiv)", "Boligforening"),
    ("C-103", "ParkCity Danmark ApS (fiktiv)", "Parkeringsoperatør"),
    ("C-104", "Fjordlog Transport A/S (fiktiv)", "Erhverv og flåde"),
    ("C-105", "Kommune Nord (fiktiv)", "Kommune"),
    ("C-106", "Havnestaden Ejendomme A/S (fiktiv)", "Ejendomsoperatør"),
]

# site_id, navn, kunde, type, by, kapacitet (kW), antal standere, standerens maks (kW)
SITES = [
    ("VE-AAR-01", "Aarhus C offentlig parkering", "C-101", "PUBLIC", "Aarhus", 120, 8, 22),
    ("VE-CPH-01", "Nordlys Boligforening, Amager", "C-102", "RESIDENTIAL", "København", 80, 12, 11),
    ("VE-ODE-01", "ParkCity P-hus Odense Banegård", "C-103", "PARKING", "Odense", 200, 16, 22),
    ("VE-KOL-01", "Fjordlog depot Kolding", "C-104", "FLEET", "Kolding", 160, 10, 22),
    ("VE-AAL-01", "Aalborg Havnefront", "C-105", "PUBLIC", "Aalborg", 90, 6, 22),
    ("VE-CPH-02", "Havnestaden, Valby", "C-106", "RESIDENTIAL", "København", 110, 20, 11),
]

# Fiktive leverandører med forskellig fejlrate (casen A4.1: heterogene ladestandere)
VENDORS = {"VoltBox": 1 / 70, "ChargeNord": 1 / 45, "AmpereLine": 1 / 30, "Kilowatt Systems": 1 / 55}

# Sessioner pr. ladestander pr. døgn (hverdag, weekend) og ankomster time for time (relative vægte)
DAILY_RATE = {"PUBLIC": (2.4, 1.8), "RESIDENTIAL": (0.85, 0.8), "PARKING": (1.3, 0.45), "FLEET": (1.0, 0.25)}


def _profile(peaks: list[tuple[int, float, float]]) -> list[float]:
    """Døgnprofil (lokal tid) som sum af normalfordelinger: (time, bredde, vægt)."""
    raw = [sum(w * math.exp(-((h - c) ** 2) / (2 * s**2)) for c, s, w in peaks) + 0.02 for h in range(24)]
    total = sum(raw)
    return [r / total for r in raw]


PROFILES = {
    "PUBLIC": (_profile([(10, 2, 1.0), (15, 2, 0.9), (19, 1.5, 0.4)]), _profile([(12, 3, 1.0), (17, 2, 0.5)])),
    "RESIDENTIAL": (_profile([(17.5, 1.5, 1.0), (20, 1.5, 0.4)]), _profile([(14, 3, 0.6), (18, 2, 0.8)])),
    "PARKING": (_profile([(7.5, 1, 1.0), (12, 2, 0.2)]), _profile([(11, 2, 1.0)])),
    "FLEET": (_profile([(16, 1, 1.0), (17.5, 1, 0.6)]), _profile([(15, 2, 1.0)])),
}


def local_offset(at: datetime) -> int:
    """Dansk tid: UTC+2 fra sidste søndag i marts til sidste søndag i oktober, ellers UTC+1."""
    year = at.year
    march = max(date(year, 3, d) for d in range(25, 32) if date(year, 3, d).weekday() == 6)
    october = max(date(year, 10, d) for d in range(25, 32) if date(year, 10, d).weekday() == 6)
    summer_start = datetime(year, march.month, march.day, 1, tzinfo=UTC)
    summer_end = datetime(year, october.month, october.day, 1, tzinfo=UTC)
    return 2 if summer_start <= at < summer_end else 1


def is_holiday(day: date) -> bool:
    return (day.month, day.day) in {(1, 1), (12, 24), (12, 25), (12, 26), (12, 31)}


# --- Vejr ---------------------------------------------------------------------------


def fetch_weather(path: Path) -> None:
    rows = []
    for city, (lat, lon) in CITIES.items():
        url = (
            "https://archive-api.open-meteo.com/v1/archive?"
            f"latitude={lat}&longitude={lon}&start_date={START:%Y-%m-%d}&end_date={END - timedelta(days=1):%Y-%m-%d}"
            "&hourly=temperature_2m&timezone=UTC"
        )
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fast https-adresse)
            hourly = json.load(response)["hourly"]
        rows += [
            (city, f"{t}:00+00:00", temp)
            for t, temp in zip(hourly["time"], hourly["temperature_2m"], strict=True)
            if temp is not None
        ]
        print(f"  vejr hentet: {city} ({len(hourly['time'])} timer)")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["city", "hour_start", "temperature_c"])
        writer.writerows(rows)


def load_weather(path: Path) -> dict[tuple[str, datetime], float]:
    weather = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            weather[(row["city"], datetime.fromisoformat(row["hour_start"]))] = float(row["temperature_c"])
    return weather


def synthetic_temperature(rng: random.Random, at: datetime) -> float:
    day = at.timetuple().tm_yday
    return 8.5 - 8 * math.cos((day - 15) / 365 * 2 * math.pi) + 3 * math.cos((at.hour - 14) / 24 * 2 * math.pi)


# --- Simulering ------------------------------------------------------------------------


@dataclass
class ChargerState:
    charge_point_id: str
    vendor: str
    max_kw: float
    busy_until: datetime = START
    fault_until: datetime = START


@dataclass
class Car:
    session_id: str
    charge_point: ChargerState
    plug_in: datetime
    plug_out: datetime
    car_max_kw: float
    wanted_kwh: float
    payment_type: str
    delivered_kwh: float = 0.0
    peak_kw: float = 0.0
    cost: float = field(default=0.0)

    @property
    def demand_kw(self) -> float:
        return min(self.car_max_kw, self.charge_point.max_kw, self.wanted_kwh - self.delivered_kwh)


def interrupted_by_fault(car: Car, hour: datetime) -> bool:
    """Afbryder en fejl på ladestanderen bilens session i denne time?

    Fejl opstår ved timens start, mens nye biler ankommer senere i timen. En bil, der sætter i, efter at fejlen er
    rettet, må ikke afbrydes. Derfor sammenlignes med det seneste af timens start og bilens ankomst (issue #15).
    """
    return car.charge_point.fault_until > max(hour, car.plug_in)


def water_fill(demands: dict[str, float], capacity: float) -> dict[str, float]:
    """Samme fordelingsregel som Site i app/domain/model.py."""
    allocation, remaining = {}, capacity
    pending = sorted(demands.items(), key=lambda kv: kv[1])
    while pending:
        share = remaining / len(pending)
        sid, demand = pending[0]
        if demand <= share:
            allocation[sid], remaining = demand, remaining - demand
            pending.pop(0)
        else:
            for sid, _ in pending:
                allocation[sid] = share
            break
    return allocation


def tariff(local_hour: int, base: float) -> float:
    """Slutbrugerpris pr. kWh: tillæg i elnettets spidslast kl. 17-21 (time-of-use, casen A4.4)."""
    return round(base + (1.2 if 17 <= local_hour < 21 else 0.0), 2)


def simulate_site(rng, site, weather, sessions_out, hourly_out, faults_out, charge_points_out, price_base):
    site_id, _, _, site_type, city, capacity, n_cp, cp_max = site
    vendors = list(VENDORS)
    offset = sum(map(ord, site_id))  # deterministisk (hash() skifter mellem kørsler)
    chargers = [
        ChargerState(f"CP-{site_id[3:]}-{i:02d}", vendors[(i + offset) % len(vendors)], cp_max)
        for i in range(1, n_cp + 1)
    ]
    for c in chargers:
        charge_points_out.append([c.charge_point_id, site_id, c.vendor, c.max_kw])

    active: list[Car] = []
    counter = 0
    hour = START
    while hour < END:
        local = hour + timedelta(hours=local_offset(hour))
        temp = weather.get((city, hour)) if weather else None
        if temp is None:
            temp = synthetic_temperature(rng, hour)

        # Fejl: hver ladestander kan gå i fejl (leverandørens fejlrate pr. døgn)
        for c in chargers:
            if c.fault_until <= hour and rng.random() < VENDORS[c.vendor] / 24:
                hours_down = min(120.0, rng.lognormvariate(math.log(6), 1.0))
                c.fault_until = hour + timedelta(hours=hours_down)
                faults_out.append(
                    [
                        c.charge_point_id,
                        site_id,
                        c.vendor,
                        hour.isoformat(),
                        c.fault_until.isoformat(),
                        round(hours_down * 60),
                        rng.choice(
                            [
                                "GroundFailure",
                                "OverCurrent",
                                "ConnectorLockFailure",
                                "PowerMeterFailure",
                                "EVCommunicationError",
                            ]
                        ),
                    ]
                )

        # Ankomster
        weekend = local.weekday() >= 5 or is_holiday(local.date())
        years = (hour - START).days / 365
        growth = 1.30**years
        cold = 1 + 0.006 * max(0.0, 10 - temp)
        rate = DAILY_RATE[site_type][weekend] * n_cp * PROFILES[site_type][weekend][local.hour] * growth * cold
        lost = 0
        for _ in range(_poisson(rng, rate)):
            minute = rng.random()
            plug_in = hour + timedelta(hours=minute)
            free = [c for c in chargers if c.busy_until <= plug_in and c.fault_until <= plug_in]
            if not free:
                lost += 1
                continue
            charger = rng.choice(free)
            car_max, wanted, stay, payment = _car(rng, site_type, local, temp)
            counter += 1
            car = Car(
                f"S-{site_id[3:]}-{counter:06d}",
                charger,
                plug_in,
                plug_in + timedelta(hours=stay),
                car_max,
                wanted,
                payment,
            )
            charger.busy_until = car.plug_out
            active.append(car)

        # Smart charging: fordel kapaciteten mellem bilerne, der stadig mangler energi
        demands = {car.session_id: car.demand_kw for car in active if car.demand_kw > 0.05}
        allocation = water_fill(demands, capacity)
        demand_total = sum(demands.values())
        delivered = 0.0
        for car in active:
            kw = allocation.get(car.session_id, 0.0)
            if interrupted_by_fault(car, hour):  # standeren gik i fejl: sessionen afbrydes
                kw = 0.0
                car.plug_out = min(car.plug_out, hour)
            energy = kw  # én time
            car.delivered_kwh += energy
            car.peak_kw = max(car.peak_kw, kw)
            car.cost += energy * tariff(local.hour, price_base)
            delivered += kw
        hourly_out.append(
            [site_id, hour.isoformat(), round(demand_total, 1), round(delivered, 1), len(active), lost, round(temp, 1)]
        )

        # Biler, der kører
        next_hour = hour + timedelta(hours=1)
        still = []
        for car in active:
            if car.plug_out <= next_hour:
                sessions_out.append(
                    [
                        car.session_id,
                        site_id,
                        car.charge_point.charge_point_id,
                        car.plug_in.isoformat(timespec="minutes"),
                        car.plug_out.isoformat(timespec="minutes"),
                        min(car.car_max_kw, car.charge_point.max_kw),
                        round(car.wanted_kwh, 2),
                        round(car.delivered_kwh, 2),
                        round(car.peak_kw, 1),
                        car.payment_type,
                        round(car.cost, 2),
                    ]
                )
            else:
                still.append(car)
        active = still
        hour = next_hour


def _poisson(rng: random.Random, lam: float) -> int:
    threshold, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= threshold:
            return k
        k += 1


def _car(rng: random.Random, site_type: str, local: datetime, temp: float) -> tuple[float, float, float, str]:
    """Bilens maks. ladeeffekt, ønsket energi, opholdstid og betalingstype."""
    car_max = rng.choices([7.4, 11.0, 22.0], weights=[0.25, 0.6, 0.15])[0]
    winter = 1 + 0.015 * max(0.0, 12 - temp)  # kulde: mere energi pr. km og batteriopvarmning
    if site_type == "PUBLIC":
        wanted, stay = rng.uniform(6, 24), rng.uniform(0.7, 3.5)
        payment = rng.choices(["app", "roaming"], weights=[0.65, 0.35])[0]
    elif site_type == "RESIDENTIAL":
        car_max = rng.choices([7.4, 11.0], weights=[0.3, 0.7])[0]
        wanted, stay = rng.uniform(8, 32), rng.uniform(9, 14)
        payment = "beboerabonnement"
    elif site_type == "PARKING":
        wanted, stay = rng.uniform(10, 32), rng.uniform(6, 10) if local.weekday() < 5 else rng.uniform(2, 6)
        payment = rng.choices(["app", "roaming"], weights=[0.7, 0.3])[0]
    else:  # FLEET: varebiler kommer hjem om eftermiddagen og kører igen kl. 6-7
        car_max = rng.choices([11.0, 22.0], weights=[0.5, 0.5])[0]
        wanted = rng.uniform(25, 60)
        departure = local.replace(hour=6, minute=0) + timedelta(days=1, minutes=rng.uniform(0, 75))
        stay = max(2.0, (departure - local).total_seconds() / 3600)
        payment = "flådeaftale"
    return car_max, wanted * winter, stay, payment


def write(path: Path, header: list[str], rows: list[list]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)
    print(f"  {path.relative_to(ROOT.parent)}: {len(rows)} rækker")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--refresh-weather", action="store_true", help="hent temperaturer fra Open-Meteo igen")
    args = parser.parse_args()

    weather_path = ROOT / "external" / "weather_hourly.csv"
    if args.refresh_weather or not weather_path.exists():
        print("Henter rigtige temperaturer fra Open-Meteo …")
        try:
            fetch_weather(weather_path)
        except OSError as exc:
            print(f"  kunne ikke hente vejr ({exc}) – bruger syntetiske temperaturer")
    weather = load_weather(weather_path) if weather_path.exists() else {}

    rng = random.Random(SEED)
    sessions, hourly, faults, charge_points = [], [], [], []
    prices = {"PUBLIC": 3.95, "RESIDENTIAL": 2.75, "PARKING": 3.75, "FLEET": 2.45}
    print("Simulerer ladesteder …")
    for site in SITES:
        simulate_site(rng, site, weather, sessions, hourly, faults, charge_points, prices[site[3]])
        print(f"  {site[0]} færdig")

    out = ROOT / "synthetic"
    write(out / "customers.csv", ["customer_id", "name", "segment", "country"], [[*c, "DK"] for c in CUSTOMERS])
    write(
        out / "contracts.csv",
        [
            "contract_id",
            "customer_id",
            "site_id",
            "product",
            "sla_uptime_pct",
            "monthly_fee_dkk",
            "price_per_kwh_dkk",
            "start_date",
        ],
        [
            [
                f"K-{i:03d}",
                s[2],
                s[0],
                "Managed Charging Pro" if s[6] >= 10 else "Managed Charging Basic",
                99.0 if s[3] in ("PUBLIC", "FLEET") else 97.5,
                450 * s[6],
                prices[s[3]],
                "2024-10-01",
            ]
            for i, s in enumerate(SITES, start=1)
        ],
    )
    site_rows = [[s[0], s[1], s[2], s[3], s[4], s[5], *CITIES[s[4]]] for s in SITES]
    write(
        out / "sites.csv",
        ["site_id", "name", "customer_id", "site_type", "city", "grid_capacity_kw", "latitude", "longitude"],
        site_rows,
    )
    write(out / "charge_points.csv", ["charge_point_id", "site_id", "vendor", "max_power_kw"], charge_points)
    write(
        out / "sessions.csv",
        [
            "session_id",
            "site_id",
            "charge_point_id",
            "plug_in_at",
            "plug_out_at",
            "requested_kw",
            "wanted_kwh",
            "energy_kwh",
            "peak_kw",
            "payment_type",
            "revenue_dkk",
        ],
        sessions,
    )
    write(
        out / "site_hourly_load.csv",
        ["site_id", "hour_start", "demand_kw", "delivered_kw", "active_sessions", "lost_arrivals", "temperature_c"],
        hourly,
    )
    write(
        out / "charge_point_faults.csv",
        ["charge_point_id", "site_id", "vendor", "faulted_at", "recovered_at", "downtime_minutes", "error_code"],
        faults,
    )

    demo = ROOT / "demo"
    cutoff = (END - timedelta(weeks=DEMO_WEEKS)).isoformat()
    write(
        demo / "sites.csv",
        ["site_id", "name", "customer_id", "site_type", "city", "grid_capacity_kw", "latitude", "longitude"],
        site_rows,
    )
    write(demo / "charge_points.csv", ["charge_point_id", "site_id", "vendor", "max_power_kw"], charge_points)
    write(
        demo / "hourly_load.csv",
        ["site_id", "hour_start", "delivered_kw"],
        [[r[0], r[1], r[3]] for r in hourly if r[1] >= cutoff],
    )

    by_site = defaultdict(lambda: [0, 0])
    for r in hourly:
        cap = next(s[5] for s in SITES if s[0] == r[0])
        by_site[r[0]][0] += r[3] > 0.9 * cap
        by_site[r[0]][1] += 1
    print("Timer over 90 % af kapaciteten:", {k: v[0] for k, v in by_site.items()})


if __name__ == "__main__":
    main()
