"""Tests for data warehouse-kvalitet og spotpriser."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from analytics import etl


def _write_inputs(root: Path) -> tuple[Path, Path, Path]:
    input_dir = root / "synthetic"
    external_dir = root / "external"
    warehouse_dir = root / "warehouse"
    input_dir.mkdir()
    external_dir.mkdir()
    sources = {
        "customers": [
            {"customer_id": "C1", "name": "Kunde", "segment": "Erhverv", "country": "DK"},
        ],
        "contracts": [
            {
                "contract_id": "K1",
                "customer_id": "C1",
                "site_id": "S1",
                "product": "Standard",
                "sla_uptime_pct": 99.0,
                "monthly_fee_dkk": 100,
                "price_per_kwh_dkk": 2.5,
                "start_date": "2025-01-01",
            },
        ],
        "sites": [
            {
                "site_id": "S1",
                "name": "Ladested Aarhus",
                "customer_id": "C1",
                "site_type": "PUBLIC",
                "city": "Aarhus",
                "grid_capacity_kw": 50,
                "latitude": 56,
                "longitude": 10,
            },
        ],
        "charge_points": [
            {"charge_point_id": "CP1", "site_id": "S1", "vendor": "Volt", "max_power_kw": 22},
        ],
        "sessions": [
            {
                "session_id": "SS1",
                "site_id": "S1",
                "charge_point_id": "CP1",
                "plug_in_at": "2025-01-01T00:00:00Z",
                "plug_out_at": "2025-01-01T01:00:00Z",
                "requested_kw": 11,
                "wanted_kwh": 11,
                "energy_kwh": 10,
                "peak_kw": 11,
                "payment_type": "CARD",
                "revenue_dkk": 25,
            },
            {
                "session_id": "SS2",
                "site_id": "S1",
                "charge_point_id": "CP1",
                "plug_in_at": "2025-01-01T01:00:00Z",
                "plug_out_at": "2025-01-01T02:00:00Z",
                "requested_kw": 11,
                "wanted_kwh": 11,
                "energy_kwh": -1,
                "peak_kw": 11,
                "payment_type": "CARD",
                "revenue_dkk": 25,
            },
            {
                "session_id": "SS3",
                "site_id": "UNKNOWN",
                "charge_point_id": "CP1",
                "plug_in_at": "2025-01-01T02:00:00Z",
                "plug_out_at": "2025-01-01T03:00:00Z",
                "requested_kw": 11,
                "wanted_kwh": 11,
                "energy_kwh": 10,
                "peak_kw": 11,
                "payment_type": "CARD",
                "revenue_dkk": 25,
            },
        ],
        "site_hourly_load": [
            {
                "site_id": "S1",
                "hour_start": "2025-01-01T00:00:00Z",
                "demand_kw": 12,
                "delivered_kw": 10,
                "active_sessions": 1,
                "lost_arrivals": 0,
                "temperature_c": 5,
            },
            {
                "site_id": "S1",
                "hour_start": "2025-01-01T01:00:00+01:00",
                "demand_kw": 12,
                "delivered_kw": 10,
                "active_sessions": 1,
                "lost_arrivals": 0,
                "temperature_c": 5,
            },
            {
                "site_id": "S1",
                "hour_start": "2025-01-01T01:00:00Z",
                "demand_kw": 12,
                "delivered_kw": 10,
                "active_sessions": 1,
                "lost_arrivals": 0,
                "temperature_c": 5,
            },
        ],
        "charge_point_faults": [
            {
                "charge_point_id": "CP1",
                "site_id": "S1",
                "vendor": "Volt",
                "faulted_at": "2025-01-01T00:30:00Z",
                "recovered_at": "2025-01-01T01:00:00Z",
                "downtime_minutes": 30,
                "error_code": "E1",
            },
        ],
    }
    for name, rows in sources.items():
        pd.DataFrame(rows, columns=etl.SOURCE_COLUMNS[name]).to_csv(input_dir / f"{name}.csv", index=False)
    pd.DataFrame(
        [
            {"city": "Aarhus", "hour_start": "2025-01-01T00:00:00Z", "temperature_c": 5},
            {"city": "Aarhus", "hour_start": "2025-01-01T01:00:00Z", "temperature_c": 5},
        ],
        columns=etl.WEATHER_COLUMNS,
    ).to_csv(external_dir / "weather_hourly.csv", index=False)
    pd.DataFrame(
        [
            {"hour_start": "2025-01-01T00:00:00Z", "price_area": "DK1", "spot_price_dkk_mwh": 500},
            {"hour_start": "2025-01-01T01:00:00Z", "price_area": "DK1", "spot_price_dkk_mwh": 600},
        ],
        columns=etl.SPOTPRICE_COLUMNS,
    ).to_csv(external_dir / "spotprices_dk.csv", index=False)
    return input_dir, external_dir, warehouse_dir


def test_etl_adds_spotprice_local_time_and_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    input_dir, external_dir, warehouse_dir = _write_inputs(tmp_path)
    monkeypatch.setattr(etl, "_fetch_spotprices", lambda: (_ for _ in ()).throw(AssertionError("cache expected")))

    first_summary = etl.run_etl(input_dir, external_dir, warehouse_dir)
    first_gold = {
        path.name: path.read_bytes() for path in (warehouse_dir / "gold").glob("*.csv")
    }
    second_summary = etl.run_etl(input_dir, external_dir, warehouse_dir)

    assert first_summary == second_summary
    assert first_gold == {path.name: path.read_bytes() for path in (warehouse_dir / "gold").glob("*.csv")}
    hourly = pd.read_csv(warehouse_dir / "gold" / "fact_site_hour.csv")
    assert len(hourly) == 1
    assert hourly.loc[0, "hour_start"] == "2025-01-01T01:00:00Z"
    assert hourly.loc[0, "hour_local"] == "2025-01-01T02:00:00+01:00"
    assert hourly.loc[0, "spot_price_dkk_kwh"] == 0.6
    assert first_summary["fact_site_hour_input"] == 3
    assert first_summary["fact_site_hour_output"] == 1
    assert first_summary["fact_site_hour_quarantine"] == 2
    assert first_summary["fact_session_input"] == 3
    assert first_summary["fact_session_output"] == 1
    assert first_summary["fact_session_quarantine"] == 2
    assert (warehouse_dir / "bronze" / "spotprices_dk.csv").is_file()
    assert (warehouse_dir / "silver" / "spotprices_dk.csv").is_file()
    reasons = pd.read_csv(warehouse_dir / "silver" / "quarantine_site_hourly_load.csv")
    assert reasons["quarantine_reason"].str.contains("UTC").all()
    session_reasons = pd.read_csv(warehouse_dir / "silver" / "quarantine_sessions.csv")
    assert "energy_kwh" in session_reasons.loc[0, "quarantine_reason"]


def test_spotprice_cache_allows_offline_etl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, external_dir, _ = _write_inputs(tmp_path)
    monkeypatch.setattr(etl, "_fetch_spotprices", lambda: (_ for _ in ()).throw(AssertionError("offline cache used")))

    cached = etl._load_spotprices(external_dir)

    assert len(cached) == 2
    assert set(cached["price_area"]) == {"DK1"}


def test_missing_spotprice_is_quarantined(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    input_dir, external_dir, warehouse_dir = _write_inputs(tmp_path)
    cache = pd.read_csv(external_dir / "spotprices_dk.csv")
    pd.DataFrame(cache.loc[cache["hour_start"].ne("2025-01-01T01:00:00Z")]).to_csv(
        external_dir / "spotprices_dk.csv", index=False
    )
    monkeypatch.setattr(etl, "_fetch_spotprices", lambda: (_ for _ in ()).throw(OSError("offline")))

    summary = etl.run_etl(input_dir, external_dir, warehouse_dir)

    assert summary["fact_site_hour_output"] == 0
    assert summary["fact_site_hour_quarantine"] == 3
    quarantine = pd.read_csv(warehouse_dir / "silver" / "quarantine_site_hourly_load.csv")
    assert quarantine["quarantine_reason"].str.contains("spotpris").any()


def test_fetcher_combines_hourly_and_quarter_hour_datasets(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_records(dataset: str, start: str, end: str) -> list[dict[str, object]]:
        if dataset == "Elspotprices":
            return [{"HourUTC": "2025-09-30T23:00:00", "PriceArea": "DK1", "SpotPriceDKK": 400}]
        return [
            {
                "TimeUTC": f"2025-10-01T00:{minute:02}:00",
                "PriceArea": "DK1",
                "DayAheadPriceDKK": price,
            }
            for minute, price in ((0, 100), (15, 200), (30, 300), (45, 400))
        ] + [
            {
                "TimeUTC": f"2025-10-01T00:{minute:02}:00",
                "PriceArea": "DK2",
                "DayAheadPriceDKK": 800,
            }
            for minute in (0, 15, 30, 45)
        ]

    monkeypatch.setattr(etl, "_request_records", fake_records)

    prices = etl._fetch_spotprices()

    assert prices.loc[prices["price_area"].eq("DK1"), "spot_price_dkk_mwh"].tolist() == [400, 250]
    assert prices.loc[prices["price_area"].eq("DK2"), "spot_price_dkk_mwh"].tolist() == [800]


def test_copenhagen_uses_dk2() -> None:
    assert etl.PRICE_AREAS_BY_CITY["København"] == "DK2"


def test_failed_reconciliation_leaves_existing_gold_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_dir, external_dir, warehouse_dir = _write_inputs(tmp_path)
    gold_dir = warehouse_dir / "gold"
    gold_dir.mkdir(parents=True)
    marker = gold_dir / "previous.csv"
    marker.write_text("previous gold\n", encoding="utf-8")
    original_split = etl._split

    def drop_one_session(frame: pd.DataFrame, reasons: list[list[str]]) -> tuple[pd.DataFrame, pd.DataFrame]:
        good, bad = original_split(frame, reasons)
        if "session_id" in frame.columns:
            return pd.concat([good, good]), bad.iloc[:-1]
        return good, bad

    monkeypatch.setattr(etl, "_split", drop_one_session)
    monkeypatch.setattr(etl, "_fetch_spotprices", lambda: (_ for _ in ()).throw(AssertionError("cache expected")))

    with pytest.raises(RuntimeError, match="Afstemning fejlede for fact_session"):
        etl.run_etl(input_dir, external_dir, warehouse_dir)

    assert marker.read_text(encoding="utf-8") == "previous gold\n"
    assert list(gold_dir.iterdir()) == [marker]
