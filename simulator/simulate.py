"""Simulator: spiller ladestandere på et ladested en aften (issue #5). Kun Pythons standardbibliotek.

Scenariet evening-peak viser smart charging i praksis. Det opretter sit eget lille ladested (VE-SIM-01: 11 kW
nettilslutning og 10 ladestandere på 11 kW), for demo-ladestederne er for store til at blive fyldt: hver bil skal
have mindst 1,4 kW (MIN_SESSION_POWER), så fx 80 kW rækker til 57 biler.

Bilerne ankommer én ad gangen og beder om 11 kW. Efter hver bil udskrives tildelingen, så omfordelingen kan ses:
bil 2 giver 5,5 kW hver, og bil 7 giver 1,5 kW hver (11 / 7 = 1,57 kW, men fair_share runder ned til 0,1 kW, så
summen aldrig overstiger nettilslutningen). Bil 8 afvises med SiteAtCapacity (11 / 8 = 1,375 kW < 1,4 kW).
Til sidst kører bilerne igen, og den frigivne effekt fordeles på de tilbageværende.

Simulatoren rører kun ladesessioner, hvis id begynder med SIM-. Andres ladesessioner på ladestedet lader den være.

Kør kun mod lokal eller staging, aldrig mod production:

    python simulator/simulate.py --url http://localhost:8000 --device-key local-device-key \
        --operator-key local-operator-key
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable

API = "/api/v1"
SIM_SITE_ID = "VE-SIM-01"
SIM_CAPACITY_KW = 11
SIM_CHARGE_POINTS = 10
CAR_KW = 11
CARS = 8  # én bil mere, end ladestedet kan have: den sidste afvises

# transport(method, path, body, headers) -> (statuskode, JSON-svar). Testene giver deres egen.
Transport = Callable[[str, str, dict | None, dict[str, str]], tuple[int, dict | list | None]]


SIM_PREFIX = "SIM-"  # simulatoren rører kun ladesessioner, hvis id begynder sådan


class SimulationError(Exception):
    """API'et svarede noget, scenariet ikke forventede, eller kunne ikke nås."""


def http_transport(base_url: str, timeout: float = 10) -> Transport:
    def send(method: str, path: str, body: dict | None, headers: dict[str, str]) -> tuple[int, dict | list | None]:
        data = json.dumps(body).encode() if body is not None else None
        url = base_url.rstrip("/") + path
        headers = {"Content-Type": "application/json", **headers}
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as error:  # 4xx og 5xx er svar, ikke netværksfejl
            status, raw = error.code, error.read()
        except (urllib.error.URLError, TimeoutError) as error:
            reason = getattr(error, "reason", error)
            raise SimulationError(f"Kan ikke nå API'et på {base_url}: {reason}") from error
        try:
            return status, json.loads(raw) if raw else None
        except json.JSONDecodeError as error:
            raise SimulationError(f"API'et svarede {status} uden gyldig JSON på {method} {path}") from error

    return send


class Api:
    """De få kald, simulatoren bruger. Ladestanderne bruger device-nøglen, opsætningen operator-nøglen."""

    def __init__(self, transport: Transport, device_key: str, operator_key: str) -> None:
        self._send = transport
        self._device = {"X-Device-Key": device_key}
        self._operator = {"X-Operator-Key": operator_key}

    def register_site(self, body: dict) -> tuple[int, dict]:
        return self._send("POST", f"{API}/sites", body, self._operator)

    def get_site(self, site_id: str) -> dict:
        return self._expect(200, self._send("GET", f"{API}/sites/{site_id}", None, self._operator))

    def start_session(self, site_id: str, session_id: str, charge_point_id: str, requested_kw: float):
        body = {"session_id": session_id, "charge_point_id": charge_point_id, "requested_kw": requested_kw}
        return self._send("POST", f"{API}/sites/{site_id}/sessions", body, self._device)

    def meter_value(self, site_id: str, charge_point_id: str, power_kw: float) -> dict:
        body = {"charge_point_id": charge_point_id, "power_kw": power_kw}
        return self._expect(200, self._send("POST", f"{API}/sites/{site_id}/meter-values", body, self._device))

    def stop_session(self, site_id: str, session_id: str, energy_kwh: float) -> dict:
        path = f"{API}/sites/{site_id}/sessions/{session_id}/stop"
        return self._expect(200, self._send("POST", path, {"energy_kwh": energy_kwh}, self._device))

    @staticmethod
    def _expect(expected: int, result: tuple[int, dict | list | None]):
        status, data = result
        if status != expected:
            raise SimulationError(f"API'et svarede {status}: {data}")
        return data


def sim_site_body(site_id: str) -> dict:
    code = site_id.removeprefix("VE-")  # samme navngivning som demo-ladestederne: CP-SIM-01-01
    return {
        "site_id": site_id,
        "name": "Simuleret ladested (kun test)",
        "customer_id": "C-SIM",
        "site_type": "PUBLIC",
        "grid_capacity_kw": SIM_CAPACITY_KW,
        "latitude": 55.68,
        "longitude": 12.57,
        "charge_points": [
            {"charge_point_id": f"CP-{code}-{n:02d}", "max_power_kw": CAR_KW, "vendor": "Simulator"}
            for n in range(1, SIM_CHARGE_POINTS + 1)
        ],
    }


def kw(value: float) -> str:
    return f"{value:.2f}".replace(".", ",")


def describe(site: dict) -> str:
    """Tildelingen lige nu, fx '7 biler: 1,50 kW hver (i alt 10,50 af 11,00 kW)'."""
    allocated = [s["allocated_kw"] for s in site["active_sessions"]]
    total = f"i alt {kw(site['total_allocated_kw'])} af {kw(site['grid_capacity_kw'])} kW"
    if not allocated:
        return f"ingen biler lader ({total})"
    if max(allocated) - min(allocated) < 0.005:
        return f"{len(allocated)} {'bil' if len(allocated) == 1 else 'biler'}: {kw(allocated[0])} kW hver ({total})"
    return f"{len(allocated)} biler: {', '.join(kw(a) for a in allocated)} kW ({total})"


def evening_peak(api: Api, site_id: str = SIM_SITE_ID, out: Callable[[str], None] = print) -> dict:
    """Kører scenariet og returnerer et resumé (bruges af testene)."""
    status, data = api.register_site(sim_site_body(site_id))
    if status == 201:
        out(f"Ladestedet {site_id} er oprettet: {SIM_CAPACITY_KW} kW og {SIM_CHARGE_POINTS} ladestandere")
    elif status == 409 and (data or {}).get("error") == "SiteAlreadyExists":
        out(f"Ladestedet {site_id} findes allerede og genbruges")
    else:  # SiteAtCapacity giver også 409, så feltet "error" afgør det
        raise SimulationError(f"Kunne ikke oprette {site_id}: {status} {data}")

    site = api.get_site(site_id)
    for leftover in site["active_sessions"]:  # kun simulatorens egne, fx fra en kørsel, der blev afbrudt
        if leftover["session_id"].startswith(SIM_PREFIX):
            api.stop_session(site_id, leftover["session_id"], energy_kwh=0)
            out(f"Stoppede ladesessionen {leftover['session_id']} fra en tidligere kørsel")
    site = api.get_site(site_id)  # hent igen, så de frigivne ladestandere tæller som ledige
    charge_points = [cp["charge_point_id"] for cp in site["charge_points"] if cp["status"] == "AVAILABLE"]
    if len(charge_points) < CARS:
        raise SimulationError(f"{site_id} har kun {len(charge_points)} ledige ladestandere, scenariet kræver {CARS}")

    run = uuid.uuid4().hex[:12]  # nye id'er hver gang, ellers er start idempotent (samme id = samme ladesession)
    started: list[tuple[int, str, str]] = []  # (bil, session_id, charge_point_id)
    summary: dict = {"accepted": 0, "rejected": [], "allocations": [], "departures": []}
    try:
        out(f"\nAftenen begynder. Hver bil beder om {CAR_KW} kW.")
        for car, charge_point_id in enumerate(charge_points[:CARS], start=1):
            session_id = f"{SIM_PREFIX}{run}-{car:02d}"
            status, data = api.start_session(site_id, session_id, charge_point_id, CAR_KW)
            if status == 409 and (data or {}).get("error") == "SiteAtCapacity":
                summary["rejected"].append(car)
                out(f"Bil {car} ved {charge_point_id}: AFVIST med SiteAtCapacity ({data['detail']})")
                continue
            if status != 201:
                raise SimulationError(f"Bil {car} kunne ikke starte: {status} {data}")
            started.append((car, session_id, charge_point_id))
            summary["accepted"] += 1
            site = api.get_site(site_id)
            own = {session_id for _, session_id, _ in started}
            for session in site["active_sessions"]:  # simulatorens ladestandere måler det, de har fået tildelt
                if session["session_id"] in own:
                    api.meter_value(site_id, session["charge_point_id"], session["allocated_kw"])
            summary["allocations"].append([s["allocated_kw"] for s in site["active_sessions"]])
            out(f"Bil {car} ved {charge_point_id}: {describe(site)}")

        out("\nBilerne kører igen, og effekten fordeles på de tilbageværende.")
        while started:
            car, session_id, charge_point_id = started[0]
            api.stop_session(site_id, session_id, energy_kwh=round(CAR_KW / 2, 1))
            started.pop(0)  # først når ladesessionen er stoppet, ellers bliver den ikke ryddet op
            site = api.get_site(site_id)
            summary["departures"].append([s["allocated_kw"] for s in site["active_sessions"]])
            out(f"Bil {car} ved {charge_point_id} kører: {describe(site)}")
    finally:
        _clean_up(api, site_id, [session_id for _, session_id, _ in started], out)
    return summary


def _clean_up(api: Api, site_id: str, session_ids: list[str], out: Callable[[str], None]) -> None:
    """Stopper simulatorens ladesessioner, hvis scenariet stoppede halvvejs.

    Hver ladesession prøves for sig, og en fejl her må ikke skjule den fejl, der stoppede scenariet.
    """
    for session_id in session_ids:
        try:
            api.stop_session(site_id, session_id, energy_kwh=0)
        except SimulationError as error:
            out(f"Kunne ikke stoppe ladesessionen {session_id}: {error}. Den stoppes ved næste kørsel")


SCENARIOS = {"evening-peak": evening_peak}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Simulerer ladestandere på et ladested. Kør kun mod lokal eller staging, aldrig production."
    )
    parser.add_argument("--url", default="http://localhost:8000", help="API'ets adresse (standard: lokal)")
    parser.add_argument("--device-key", default=os.environ.get("DEVICE_API_KEY"), help="standard: $DEVICE_API_KEY")
    parser.add_argument(
        "--operator-key", default=os.environ.get("OPERATOR_API_KEY"), help="opretter ladestedet ($OPERATOR_API_KEY)"
    )
    parser.add_argument("--site", default=SIM_SITE_ID, help=f"ladestedet, der simuleres (standard: {SIM_SITE_ID})")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="evening-peak")
    args = parser.parse_args(argv)
    if not args.device_key or not args.operator_key:
        parser.error("--device-key og --operator-key skal angives (eller DEVICE_API_KEY og OPERATOR_API_KEY)")

    api = Api(http_transport(args.url), args.device_key, args.operator_key)
    try:
        SCENARIOS[args.scenario](api, args.site)
    except SimulationError as error:
        print(f"Simuleringen stoppede: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
