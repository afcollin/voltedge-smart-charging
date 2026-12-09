"""Bygger datawarehouse-lagene bronze, silver og gold fra VoltEdges CSV-kilder."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd

ROOT: Final = Path(__file__).resolve().parents[1]
INPUT_DIR: Final = ROOT / "data" / "synthetic"
EXTERNAL_DIR: Final = ROOT / "data" / "external"
WAREHOUSE_DIR: Final = ROOT / "analytics" / "warehouse"

SOURCE_COLUMNS: Final = {
    "customers": ["customer_id", "name", "segment", "country"],
    "contracts": [
        "contract_id",
        "customer_id",
        "site_id",
        "product",
        "sla_uptime_pct",
        "monthly_fee_dkk",
        "price_per_kwh_dkk",
        "start_date",
    ],
    "sites": [
        "site_id",
        "name",
        "customer_id",
        "site_type",
        "city",
        "grid_capacity_kw",
        "latitude",
        "longitude",
    ],
    "charge_points": ["charge_point_id", "site_id", "vendor", "max_power_kw"],
    "sessions": [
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
    "site_hourly_load": [
        "site_id",
        "hour_start",
        "demand_kw",
        "delivered_kw",
        "active_sessions",
        "lost_arrivals",
        "temperature_c",
    ],
    "charge_point_faults": [
        "charge_point_id",
        "site_id",
        "vendor",
        "faulted_at",
        "recovered_at",
        "downtime_minutes",
        "error_code",
    ],
}
WEATHER_COLUMNS: Final = ["city", "hour_start", "temperature_c"]
FACT_SOURCES: Final = {
    "fact_session": "sessions",
    "fact_site_hour": "site_hourly_load",
    "fact_fault": "charge_point_faults",
}


def _read_csv(path: Path, expected_columns: list[str]) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f"Datakilden findes ikke: {path}")
    frame = pd.read_csv(path, dtype="string", keep_default_na=False)
    missing = sorted(set(expected_columns) - set(frame.columns))
    if missing:
        raise ValueError(f"{path.name} mangler kolonner: {', '.join(missing)}")
    return frame.loc[:, expected_columns].copy()


def _new_reasons(frame: pd.DataFrame) -> list[list[str]]:
    return [[] for _ in range(len(frame))]


def _add_reason(reasons: list[list[str]], mask: pd.Series, message: str) -> None:
    for position in np.flatnonzero(mask.fillna(False).to_numpy()):
        reasons[position].append(message)


def _check_unique(frame: pd.DataFrame, reasons: list[list[str]], columns: list[str]) -> None:
    missing_key = frame[columns].astype("string").apply(lambda column: column.str.strip().eq("")).any(axis=1)
    duplicate = frame.duplicated(columns, keep=False)
    _add_reason(reasons, missing_key, f"mangler nøgle ({', '.join(columns)})")
    _add_reason(reasons, duplicate, f"ikke unik nøgle ({', '.join(columns)})")


def _check_numeric(
    frame: pd.DataFrame,
    reasons: list[list[str]],
    column: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    integer: bool = False,
) -> pd.Series:
    values = pd.to_numeric(frame[column], errors="coerce")
    valid = values.notna() & np.isfinite(values.fillna(0))
    if minimum is not None:
        valid &= values.ge(minimum)
    if maximum is not None:
        valid &= values.le(maximum)
    if integer:
        valid &= values.mod(1).eq(0)
    _add_reason(reasons, ~valid, f"ugyldig tal i {column}")
    return values


def _parse_utc(values: pd.Series) -> tuple[pd.Series, pd.Series]:
    text = values.astype("string").str.strip()
    has_timezone = text.str.contains(r"(?:Z|[+-]\d{2}:?\d{2})$", case=False, regex=True, na=False)
    parsed = pd.to_datetime(text.where(has_timezone), format="ISO8601", utc=True, errors="coerce")
    canonical = parsed.dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return parsed, canonical


def _check_utc(frame: pd.DataFrame, reasons: list[list[str]], column: str) -> pd.Series:
    parsed, _ = _parse_utc(frame[column])
    _add_reason(reasons, parsed.isna(), f"ugyldigt eller ikke tidszoneangivet tidspunkt i {column}")
    return parsed


def _split(frame: pd.DataFrame, reasons: list[list[str]]) -> tuple[pd.DataFrame, pd.DataFrame]:
    has_error = pd.Series([bool(row) for row in reasons], index=frame.index)
    good = frame.loc[~has_error].copy()
    rejected = frame.loc[has_error].copy()
    rejected["quarantine_reason"] = ["; ".join(reasons[position]) for position in np.flatnonzero(has_error)]
    return good, rejected


def _write(frame: pd.DataFrame, path: Path, columns: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    output = frame.loc[:, columns] if columns is not None else frame
    output.to_csv(path, index=False, encoding="utf-8", lineterminator="\n")


def _write_quarantine(frame: pd.DataFrame, path: Path, source_columns: list[str]) -> None:
    columns = [*source_columns, "quarantine_reason"]
    _write(frame, path, columns)


def _is_missing(frame: pd.DataFrame, column: str) -> pd.Series:
    return frame[column].astype("string").str.strip().eq("")


def _check_required(frame: pd.DataFrame, reasons: list[list[str]], columns: list[str]) -> None:
    for column in columns:
        _add_reason(reasons, _is_missing(frame, column), f"mangler værdi i {column}")


def _normalise_utc(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    result = frame.copy()
    for column in columns:
        _, canonical = _parse_utc(result[column])
        result[column] = canonical
    return result


def _canonical_date(values: pd.Series) -> tuple[pd.Series, pd.Series]:
    parsed = pd.to_datetime(values.astype("string"), format="%Y-%m-%d", errors="coerce")
    return parsed, parsed.dt.strftime("%Y-%m-%d")


def _run_etl(input_dir: Path, external_dir: Path, warehouse_dir: Path) -> dict[str, int]:
    bronze_dir = warehouse_dir / "bronze"
    silver_dir = warehouse_dir / "silver"
    gold_dir = warehouse_dir / "gold"
    frames = {name: _read_csv(input_dir / f"{name}.csv", columns) for name, columns in SOURCE_COLUMNS.items()}
    weather = _read_csv(external_dir / "weather_hourly.csv", WEATHER_COLUMNS)

    # Bronze bevarer de indlæste CSV-filer råt, så lineage kan følges tilbage til kilden.
    for name in SOURCE_COLUMNS:
        bronze_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(input_dir / f"{name}.csv", bronze_dir / f"{name}.csv")
    bronze_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(external_dir / "weather_hourly.csv", bronze_dir / "weather_hourly.csv")

    # Kunder valideres først, da de er forældre for både ladesteder og kontrakter.
    customers = frames["customers"]
    reasons = _new_reasons(customers)
    _check_unique(customers, reasons, ["customer_id"])
    _check_required(customers, reasons, ["name", "segment", "country"])
    customers, rejected = _split(customers, reasons)
    _write(customers, silver_dir / "customers.csv")
    _write_quarantine(rejected, silver_dir / "quarantine_customers.csv", SOURCE_COLUMNS["customers"])
    customer_ids = set(customers["customer_id"])

    # Kontrakter gennemgås før sites, så et site uden gyldig kontrakt ikke bliver en gold-dimension.
    contracts = frames["contracts"]
    reasons = _new_reasons(contracts)
    _check_unique(contracts, reasons, ["contract_id"])
    _check_unique(contracts, reasons, ["site_id"])
    _check_required(contracts, reasons, ["customer_id", "site_id", "product"])
    _add_reason(reasons, ~contracts["customer_id"].isin(customer_ids), "ukendt customer_id")
    for column, maximum in (("sla_uptime_pct", 100), ("monthly_fee_dkk", None), ("price_per_kwh_dkk", None)):
        _check_numeric(contracts, reasons, column, minimum=0, maximum=maximum)
    contract_dates, _ = _canonical_date(contracts["start_date"])
    _add_reason(reasons, contract_dates.isna(), "ugyldig start_date")
    contract_candidates, rejected_contracts = _split(contracts, reasons)

    # Ladesteder skal pege på kendte kunder og have præcis én anvendelig kontrakt med samme kunde.
    sites = frames["sites"]
    reasons = _new_reasons(sites)
    _check_unique(sites, reasons, ["site_id"])
    _check_required(sites, reasons, ["name", "customer_id", "site_type", "city"])
    _add_reason(reasons, ~sites["customer_id"].isin(customer_ids), "ukendt customer_id")
    _check_numeric(sites, reasons, "grid_capacity_kw", minimum=0.000001)
    _check_numeric(sites, reasons, "latitude", minimum=-90, maximum=90)
    _check_numeric(sites, reasons, "longitude", minimum=-180, maximum=180)
    contract_customer = contract_candidates.set_index("site_id")["customer_id"]
    matching_customer = sites["site_id"].map(contract_customer).eq(sites["customer_id"])
    _add_reason(reasons, ~matching_customer, "mangler kontrakt med samme kunde")
    sites, rejected_sites = _split(sites, reasons)
    valid_site_ids = set(sites["site_id"])

    # Kontrakter, der henviser til et karantæneramt site, skal også ende i karantæne.
    rejected_contracts = pd.concat(
        [
            rejected_contracts,
            contract_candidates.loc[~contract_candidates["site_id"].isin(valid_site_ids)].assign(
                quarantine_reason="ukendt eller ugyldigt site_id"
            ),
        ],
        ignore_index=True,
    )
    contracts = contract_candidates.loc[contract_candidates["site_id"].isin(valid_site_ids)].copy()
    _, contract_date_text = _canonical_date(contracts["start_date"])
    contracts["start_date"] = contract_date_text
    _write(sites, silver_dir / "sites.csv")
    _write(contracts, silver_dir / "contracts.csv")
    _write_quarantine(rejected_sites, silver_dir / "quarantine_sites.csv", SOURCE_COLUMNS["sites"])
    _write_quarantine(rejected_contracts, silver_dir / "quarantine_contracts.csv", SOURCE_COLUMNS["contracts"])

    charge_points = frames["charge_points"]
    reasons = _new_reasons(charge_points)
    _check_unique(charge_points, reasons, ["charge_point_id"])
    _check_required(charge_points, reasons, ["vendor", "site_id"])
    _add_reason(reasons, ~charge_points["site_id"].isin(valid_site_ids), "ukendt eller ugyldigt site_id")
    _check_numeric(charge_points, reasons, "max_power_kw", minimum=0.000001)
    charge_points, rejected = _split(charge_points, reasons)
    _write(charge_points, silver_dir / "charge_points.csv")
    _write_quarantine(rejected, silver_dir / "quarantine_charge_points.csv", SOURCE_COLUMNS["charge_points"])
    valid_charge_points = set(charge_points["charge_point_id"])
    charge_point_sites = charge_points.set_index("charge_point_id")["site_id"]

    # Temperaturkilden er ekstern og sammenkobles på by og UTC-time.
    reasons = _new_reasons(weather)
    _check_required(weather, reasons, ["city"])
    _check_utc(weather, reasons, "hour_start")
    weather_temperatures = _check_numeric(weather, reasons, "temperature_c")
    _check_unique(weather, reasons, ["city", "hour_start"])
    weather, rejected_weather = _split(weather, reasons)
    weather = _normalise_utc(weather, ["hour_start"])
    weather["temperature_c"] = weather_temperatures.loc[weather.index].astype(float)
    _write(weather, silver_dir / "weather_hourly.csv")
    _write_quarantine(rejected_weather, silver_dir / "quarantine_weather_hourly.csv", WEATHER_COLUMNS)
    weather_lookup = {(row.city, row.hour_start): float(row.temperature_c) for row in weather.itertuples(index=False)}

    # Fact-sessions: unik id, positive tidsinterval, valide mål og referencer.
    sessions = frames["sessions"]
    reasons = _new_reasons(sessions)
    _check_unique(sessions, reasons, ["session_id"])
    _check_required(sessions, reasons, ["site_id", "charge_point_id", "payment_type"])
    plug_in = _check_utc(sessions, reasons, "plug_in_at")
    plug_out = _check_utc(sessions, reasons, "plug_out_at")
    _add_reason(
        reasons, plug_out.le(plug_in) | plug_in.isna() | plug_out.isna(), "plug_out_at skal være efter plug_in_at"
    )
    for column in ("requested_kw", "wanted_kwh", "energy_kwh", "peak_kw", "revenue_dkk"):
        _check_numeric(sessions, reasons, column, minimum=0)
    _add_reason(reasons, ~sessions["site_id"].isin(valid_site_ids), "ukendt eller ugyldigt site_id")
    _add_reason(
        reasons, ~sessions["charge_point_id"].isin(valid_charge_points), "ukendt eller ugyldigt charge_point_id"
    )
    _add_reason(
        reasons,
        sessions["charge_point_id"].map(charge_point_sites).ne(sessions["site_id"]),
        "ladestanderen tilhører et andet site",
    )
    valid_sessions, quarantine_sessions = _split(sessions, reasons)
    valid_sessions = _normalise_utc(valid_sessions, ["plug_in_at", "plug_out_at"])
    _write(valid_sessions, silver_dir / "sessions.csv")
    _write_quarantine(quarantine_sessions, silver_dir / "quarantine_sessions.csv", SOURCE_COLUMNS["sessions"])

    # Fact-site-hour: unik site/time, ikke-negative målinger og et match i den eksterne vejrserie.
    hourly = frames["site_hourly_load"]
    reasons = _new_reasons(hourly)
    _check_unique(hourly, reasons, ["site_id", "hour_start"])
    _add_reason(reasons, ~hourly["site_id"].isin(valid_site_ids), "ukendt eller ugyldigt site_id")
    _check_utc(hourly, reasons, "hour_start")
    hourly_numeric: dict[str, pd.Series] = {}
    for column in ("demand_kw", "delivered_kw", "active_sessions", "lost_arrivals"):
        hourly_numeric[column] = _check_numeric(
            hourly,
            reasons,
            column,
            minimum=0,
            integer=column in {"active_sessions", "lost_arrivals"},
        )
    _check_numeric(hourly, reasons, "temperature_c")
    cities = sites.set_index("site_id")["city"]
    city_values = hourly["site_id"].map(cities)
    canonical_hours = _parse_utc(hourly["hour_start"])[1]
    weather_values = pd.Series(
        [weather_lookup.get((city, hour)) for city, hour in zip(city_values, canonical_hours, strict=True)],
        index=hourly.index,
    )
    _add_reason(reasons, weather_values.isna(), "mangler temperatur for by og UTC-time")
    valid_hourly, quarantine_hourly = _split(hourly, reasons)
    valid_hourly = _normalise_utc(valid_hourly, ["hour_start"])
    _write(valid_hourly, silver_dir / "site_hourly_load.csv")
    _write_quarantine(
        quarantine_hourly, silver_dir / "quarantine_site_hourly_load.csv", SOURCE_COLUMNS["site_hourly_load"]
    )

    # Fact-fault: unik ladestander/tid, valide intervaller, varighed og referencer.
    faults = frames["charge_point_faults"]
    reasons = _new_reasons(faults)
    _check_unique(faults, reasons, ["charge_point_id", "faulted_at"])
    _check_required(faults, reasons, ["charge_point_id", "site_id", "vendor", "error_code"])
    faulted = _check_utc(faults, reasons, "faulted_at")
    recovered = _check_utc(faults, reasons, "recovered_at")
    _add_reason(
        reasons, recovered.lt(faulted) | faulted.isna() | recovered.isna(), "recovered_at må ikke være før faulted_at"
    )
    _check_numeric(faults, reasons, "downtime_minutes", minimum=0)
    _add_reason(reasons, ~faults["site_id"].isin(valid_site_ids), "ukendt eller ugyldigt site_id")
    _add_reason(reasons, ~faults["charge_point_id"].isin(valid_charge_points), "ukendt eller ugyldigt charge_point_id")
    _add_reason(
        reasons,
        faults["charge_point_id"].map(charge_point_sites).ne(faults["site_id"]),
        "ladestanderen tilhører et andet site",
    )
    valid_faults, quarantine_faults = _split(faults, reasons)
    valid_faults = _normalise_utc(valid_faults, ["faulted_at", "recovered_at"])
    _write(valid_faults, silver_dir / "charge_point_faults.csv")
    _write_quarantine(
        quarantine_faults, silver_dir / "quarantine_charge_point_faults.csv", SOURCE_COLUMNS["charge_point_faults"]
    )

    # Gold-dimensioner følger de nøgler, som powerBI bruger i relationerne.
    site_dimension = (
        sites.merge(customers[["customer_id", "name", "segment"]], on="customer_id", suffixes=("", "_customer"))
        .merge(contracts[["site_id", "sla_uptime_pct"]], on="site_id", validate="one_to_one")
        .rename(columns={"name": "site_name", "name_customer": "customer_name"})
    )
    site_dimension["grid_capacity_kw"] = pd.to_numeric(site_dimension["grid_capacity_kw"]).astype(float)
    site_dimension["sla_uptime_pct"] = pd.to_numeric(site_dimension["sla_uptime_pct"]).astype(float)
    dim_site = site_dimension[
        [
            "site_id",
            "site_name",
            "customer_id",
            "customer_name",
            "segment",
            "city",
            "site_type",
            "grid_capacity_kw",
            "sla_uptime_pct",
        ]
    ].sort_values("site_id")
    dim_charge_point = charge_points.copy()
    dim_charge_point["max_power_kw"] = pd.to_numeric(dim_charge_point["max_power_kw"]).astype(float)
    dim_charge_point = dim_charge_point.sort_values("charge_point_id")

    date_inputs = [
        pd.to_datetime(valid_sessions["plug_in_at"], utc=True),
        pd.to_datetime(valid_hourly["hour_start"], utc=True),
        pd.to_datetime(valid_faults["faulted_at"], utc=True),
    ]
    all_dates = pd.concat(date_inputs, ignore_index=True).dropna()
    if all_dates.empty:
        dim_date = pd.DataFrame(
            columns=["date_key", "date", "year", "quarter", "month", "day", "day_of_week", "is_weekend"]
        )
    else:
        dates = pd.date_range(all_dates.min().normalize(), all_dates.max().normalize(), freq="D")
        dim_date = pd.DataFrame({"date": dates.strftime("%Y-%m-%d")})
        date_parts = pd.to_datetime(dim_date["date"])
        dim_date["date_key"] = date_parts.dt.strftime("%Y%m%d").astype(int)
        dim_date["year"] = date_parts.dt.year
        dim_date["quarter"] = date_parts.dt.quarter
        dim_date["month"] = date_parts.dt.month
        dim_date["day"] = date_parts.dt.day
        dim_date["day_of_week"] = date_parts.dt.day_of_week + 1
        dim_date["is_weekend"] = date_parts.dt.day_of_week >= 5
        dim_date = dim_date[["date_key", "date", "year", "quarter", "month", "day", "day_of_week", "is_weekend"]]
    _write(dim_date, gold_dir / "dim_date.csv")
    _write(dim_site, gold_dir / "dim_site.csv")
    _write(
        dim_charge_point,
        gold_dir / "dim_charge_point.csv",
        ["charge_point_id", "site_id", "vendor", "max_power_kw"],
    )

    sites_by_id = sites.set_index("site_id")
    date_keys = dim_date.set_index("date")["date_key"] if not dim_date.empty else pd.Series(dtype="int64")
    session_gold = valid_sessions.copy()
    session_gold["date_key"] = (
        pd.to_datetime(session_gold["plug_in_at"], utc=True).dt.strftime("%Y-%m-%d").map(date_keys)
    )
    for column in ("requested_kw", "wanted_kwh", "energy_kwh", "peak_kw", "revenue_dkk"):
        session_gold[column] = pd.to_numeric(session_gold[column]).astype(float)
    session_gold = session_gold[
        [
            "session_id",
            "date_key",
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
        ]
    ].sort_values("session_id")

    hour_gold = valid_hourly.copy()
    hour_gold["date_key"] = pd.to_datetime(hour_gold["hour_start"], utc=True).dt.strftime("%Y-%m-%d").map(date_keys)
    for column, values in hourly_numeric.items():
        hour_gold[column] = values.loc[valid_hourly.index].astype(
            float if column in {"demand_kw", "delivered_kw"} else int
        )
    hour_gold["grid_capacity_kw"] = (
        hour_gold["site_id"].map(pd.to_numeric(sites_by_id["grid_capacity_kw"])).astype(float)
    )
    hour_gold["temperature_c"] = weather_values.loc[valid_hourly.index].astype(float)
    hour_gold = hour_gold[
        [
            "date_key",
            "site_id",
            "hour_start",
            "demand_kw",
            "delivered_kw",
            "grid_capacity_kw",
            "active_sessions",
            "lost_arrivals",
            "temperature_c",
        ]
    ].sort_values(["site_id", "hour_start"])

    fault_gold = valid_faults.copy()
    fault_gold["date_key"] = pd.to_datetime(fault_gold["faulted_at"], utc=True).dt.strftime("%Y-%m-%d").map(date_keys)
    fault_gold["downtime_minutes"] = pd.to_numeric(fault_gold["downtime_minutes"]).astype(float)
    fault_gold["fault_id"] = fault_gold["charge_point_id"] + "|" + fault_gold["faulted_at"]
    fault_gold = fault_gold[
        [
            "fault_id",
            "date_key",
            "site_id",
            "charge_point_id",
            "vendor",
            "faulted_at",
            "recovered_at",
            "downtime_minutes",
            "error_code",
        ]
    ].sort_values(["charge_point_id", "faulted_at"])

    gold_frames = {
        "fact_session": session_gold,
        "fact_site_hour": hour_gold,
        "fact_fault": fault_gold,
    }
    quarantines = {
        "fact_session": quarantine_sessions,
        "fact_site_hour": quarantine_hourly,
        "fact_fault": quarantine_faults,
    }
    summary: dict[str, int] = {}
    for fact_name, source_name in FACT_SOURCES.items():
        input_count = len(frames[source_name])
        output_count = len(gold_frames[fact_name])
        quarantine_count = len(quarantines[fact_name])
        if input_count != output_count + quarantine_count:
            raise RuntimeError(
                f"Afstemning fejlede for {fact_name}: ind={input_count}, "
                f"ud={output_count}, karantæne={quarantine_count}"
            )
        _write(gold_frames[fact_name], gold_dir / f"{fact_name}.csv")
        summary[f"{fact_name}_input"] = input_count
        summary[f"{fact_name}_output"] = output_count
        summary[f"{fact_name}_quarantine"] = quarantine_count
    return summary


def run_etl(
    input_dir: Path = INPUT_DIR,
    external_dir: Path = EXTERNAL_DIR,
    warehouse_dir: Path = WAREHOUSE_DIR,
) -> dict[str, int]:
    """Byg warehouse fra de interne og eksterne CSV-kilder."""
    return _run_etl(input_dir, external_dir, warehouse_dir)


def main() -> None:
    summary = run_etl()
    for fact_name in FACT_SOURCES:
        print(
            f"{fact_name}: ind={summary[f'{fact_name}_input']}, "
            f"ud={summary[f'{fact_name}_output']}, karantæne={summary[f'{fact_name}_quarantine']}"
        )
    print(f"Warehouse oprettet i {WAREHOUSE_DIR}")


if __name__ == "__main__":
    main()
