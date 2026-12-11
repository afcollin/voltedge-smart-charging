"""Simulatoren (simulator/simulate.py) køres mod det rigtige API via testklienten i stedet for over netværket."""

from __future__ import annotations

import pytest

from simulator.simulate import Api, SimulationError, evening_peak, main
from tests.conftest import DEVICE_KEY, OPERATOR_KEY, device, operator


def make_api(client, device_key: str = DEVICE_KEY) -> Api:
    def send(method, path, body, headers):
        response = client.request(method, path, json=body, headers=headers)
        return response.status_code, response.json() if response.content else None

    return Api(send, device_key, OPERATOR_KEY)


def test_evening_peak_redistributes_and_rejects_car_eight(client):
    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert summary["accepted"] == 7
    assert summary["rejected"] == [8]
    assert summary["allocations"][0] == [11.0]
    assert summary["allocations"][1] == [5.5, 5.5]
    assert summary["allocations"][6] == [1.5] * 7  # 11 / 7 = 1,57 rundet ned til 0,1 kW (fair_share)
    assert any("Bil 8" in line and "SiteAtCapacity" in line for line in lines)
    assert client.get("/api/v1/sites/VE-SIM-01", headers=operator()).json()["active_sessions"] == []


def test_second_run_reuses_the_site_and_gives_the_same_result(client):
    evening_peak(make_api(client), out=lambda line: None)
    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert "findes allerede og genbruges" in lines[0]
    assert summary["accepted"] == 7 and summary["rejected"] == [8]


def test_leftover_session_from_an_interrupted_run_is_stopped_first(client):
    evening_peak(make_api(client), out=lambda line: None)
    body = {"session_id": "SIM-GAMMEL-01", "charge_point_id": "CP-SIM-01-01", "requested_kw": 11}
    assert client.post("/api/v1/sites/VE-SIM-01/sessions", json=body, headers=device()).status_code == 201

    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert any("SIM-GAMMEL-01" in line for line in lines)
    assert summary["accepted"] == 7 and summary["rejected"] == [8]


def test_wrong_device_key_stops_the_run(client):
    with pytest.raises(SimulationError, match="401"):
        evening_peak(make_api(client, device_key="forkert-noegle"), out=lambda line: None)


def test_keys_are_required(monkeypatch):
    monkeypatch.delenv("DEVICE_API_KEY", raising=False)
    monkeypatch.delenv("OPERATOR_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        main(["--url", "http://localhost:1"])
