"""Tjekker Postman-collectionens opbygning, så den ikke går i stykker ved en fejlredigering.

Selve kaldene køres mod det kørende API med Newman i pipelinen (job build i ci-cd.yml).
"""

from __future__ import annotations

import json
from pathlib import Path

POSTMAN = Path(__file__).resolve().parent.parent / "postman"
FOLDERS = [
    "1. Health",
    "2. Ladesteder (driften)",
    "3. Session-flow",
    "4. Prognose og spidslast",
    "5. Fejl på ladestander",
    "6. Sikkerhed",
]


def _load(name: str) -> dict:
    return json.loads((POSTMAN / name).read_text(encoding="utf-8"))


def _requests(collection: dict) -> list[dict]:
    return [item for folder in collection["item"] for item in folder["item"]]


def test_folders_are_in_the_agreed_order():
    collection = _load("VoltEdge.postman_collection.json")
    assert [folder["name"] for folder in collection["item"]] == FOLDERS


def test_every_request_tests_the_status_code():
    for item in _requests(_load("VoltEdge.postman_collection.json")):
        scripts = [e["script"]["exec"] for e in item["event"] if e["listen"] == "test"]
        code = "\n".join(line for script in scripts for line in script)
        assert "pm.test(" in code and "to.have.status(" in code, item["name"]


def test_requests_use_variables_not_hardcoded_urls_or_keys():
    collection_text = (POSTMAN / "VoltEdge.postman_collection.json").read_text(encoding="utf-8")
    assert "localhost" not in collection_text
    assert "local-device-key" not in collection_text and "local-operator-key" not in collection_text
    for item in _requests(json.loads(collection_text)):
        assert item["request"]["url"]["raw"].startswith("{{baseUrl}}"), item["name"]


def test_every_started_session_is_stopped_again():
    # Collectionen skal kunne køre flere gange i træk mod samme database uden at efterlade aktive sessioner
    flow = next(f for f in _load("VoltEdge.postman_collection.json")["item"] if f["name"] == "3. Session-flow")
    started = {
        json.loads(item["request"]["body"]["raw"])["session_id"]
        for item in flow["item"]
        if item["request"]["method"] == "POST" and item["request"]["url"]["raw"].endswith("/sessions")
    }
    stopped = {
        item["request"]["url"]["path"][-2] for item in flow["item"] if item["request"]["url"]["raw"].endswith("/stop")
    }
    assert started and started == stopped


def test_environment_has_the_three_variables():
    environment = _load("local.postman_environment.json")
    assert {v["key"] for v in environment["values"]} == {"baseUrl", "deviceKey", "operatorKey"}
