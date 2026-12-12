"""Simulatoren (simulator/simulate.py) køres mod det rigtige API via testklienten i stedet for over netværket."""

from __future__ import annotations

import pytest

from simulator.simulate import Api, SimulationError, evening_peak, main
from tests.conftest import DEVICE_KEY, OPERATOR_KEY, device, operator, site_body


def make_api(client, device_key: str = DEVICE_KEY, fail=None) -> Api:
    """fail(method, path) kan returnere et falsk svar, fx for at efterligne en serverfejl eller rate limiting."""

    def send(method, path, body, headers):
        if fail and (fake := fail(method, path)):
            return fake
        response = client.request(method, path, json=body, headers=headers)
        return response.status_code, response.json() if response.content else None

    return Api(send, device_key, OPERATOR_KEY)


def register_test_site(client, charge_points: int) -> None:
    """Et ladested, simulatoren ikke selv har oprettet (VE-TEST-01, ladestandere CP-T-01 osv.)."""
    body = site_body(charge_points=charge_points, max_kw=11)
    assert client.post("/api/v1/sites", json=body, headers=operator()).status_code == 201


def active_sessions(client, site_id: str = "VE-SIM-01") -> list[dict]:
    return client.get(f"/api/v1/sites/{site_id}", headers=operator()).json()["active_sessions"]


def start(client, session_id: str, charge_point_id: str, site_id: str = "VE-SIM-01") -> None:
    body = {"session_id": session_id, "charge_point_id": charge_point_id, "requested_kw": 11}
    assert client.post(f"/api/v1/sites/{site_id}/sessions", json=body, headers=device()).status_code == 201


def test_evening_peak_redistributes_and_rejects_car_eight(client):
    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert summary["accepted"] == 7
    assert summary["rejected"] == [8]
    assert summary["allocations"][0] == [11.0]
    assert summary["allocations"][1] == [5.5, 5.5]
    assert summary["allocations"][6] == [1.5] * 7  # 11 / 7 = 1,57 rundet ned til 0,1 kW (fair_share)
    assert any("Bil 8" in line and "SiteAtCapacity" in line for line in lines)
    # bilerne kører én ad gangen, og de tilbageværende får mere
    assert summary["departures"] == [[1.8] * 6, [2.2] * 5, [2.7] * 4, [3.6] * 3, [5.5] * 2, [11.0], []]
    assert active_sessions(client) == []


def test_second_run_reuses_the_site_and_gives_the_same_result(client):
    evening_peak(make_api(client), out=lambda line: None)
    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert "findes allerede og genbruges" in lines[0]
    assert summary["accepted"] == 7 and summary["rejected"] == [8]


def test_leftover_sessions_from_an_interrupted_run_are_stopped_and_the_run_is_complete(client):
    evening_peak(make_api(client), out=lambda line: None)
    for n in range(1, 8):  # syv efterladte ladesessioner optager syv ladestandere
        start(client, f"SIM-GAMMEL-{n:02d}", f"CP-SIM-01-{n:02d}")

    lines: list[str] = []
    summary = evening_peak(make_api(client), out=lines.append)

    assert sum("SIM-GAMMEL" in line for line in lines) == 7
    assert summary["accepted"] == 7 and summary["rejected"] == [8]


def test_sessions_the_simulator_did_not_start_are_left_alone(client):
    register_test_site(client, charge_points=10)
    start(client, "KUNDE-1", "CP-T-01", site_id="VE-TEST-01")

    lines: list[str] = []
    evening_peak(make_api(client), site_id="VE-TEST-01", out=lines.append)

    remaining = active_sessions(client, "VE-TEST-01")
    assert [s["session_id"] for s in remaining] == ["KUNDE-1"]
    assert remaining[0]["measured_kw"] is None  # simulatoren har ikke sendt målinger for den
    assert not any("KUNDE-1" in line for line in lines)


def test_too_few_free_charge_points_stops_before_any_car_arrives(client):
    register_test_site(client, charge_points=5)
    with pytest.raises(SimulationError, match="kun 5 ledige ladestandere"):
        evening_peak(make_api(client), site_id="VE-TEST-01", out=lambda line: None)


def test_failed_clean_up_does_not_hide_the_error_and_the_next_run_cleans_up(client):
    starts = 0

    def fail(method, path):
        nonlocal starts
        if path.endswith("/sessions"):
            starts += 1
            if starts == 3:  # bil 3 får en serverfejl
                return 500, {"error": "InternalServerError"}
        if path.endswith("/stop"):  # og oprydningen bliver ramt af rate limiting
            return 429, {"detail": "For mange kald"}
        return None

    lines: list[str] = []
    with pytest.raises(SimulationError, match="Bil 3 kunne ikke starte: 500"):
        evening_peak(make_api(client, fail=fail), out=lines.append)
    assert sum("Kunne ikke stoppe" in line for line in lines) == 2
    assert len(active_sessions(client)) == 2

    summary = evening_peak(make_api(client), out=lambda line: None)
    assert summary["accepted"] == 7 and active_sessions(client) == []


def test_wrong_device_key_stops_the_run(client):
    with pytest.raises(SimulationError, match="401"):
        evening_peak(make_api(client, device_key="forkert-noegle"), out=lambda line: None)


def test_unreachable_api_gives_a_message_and_exit_code_1(capsys):
    assert main(["--url", "http://127.0.0.1:9", "--device-key", "a", "--operator-key", "b"]) == 1
    assert "Kan ikke nå API'et" in capsys.readouterr().err


def test_keys_are_required(monkeypatch):
    monkeypatch.delenv("DEVICE_API_KEY", raising=False)
    monkeypatch.delenv("OPERATOR_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        main(["--url", "http://localhost:1"])
