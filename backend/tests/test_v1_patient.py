"""Answers that take long keep the connection alive (V1-BACK-13)."""

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from manager.api import patient
from manager.errors import InstallerError

pytestmark = pytest.mark.req("V1-BACK-13")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(patient, "QUICK_SECONDS", 0.05)
    monkeypatch.setattr(patient, "BEAT_SECONDS", 0.05)
    app = FastAPI()

    def slow(result):
        def work():
            time.sleep(0.3)
            if isinstance(result, Exception):
                raise result
            return result

        return lambda: patient.patiently(work)

    app.get("/good")(slow({"a": 1}))
    app.get("/refused")(slow(InstallerError("BACKUP_CORRUPT", "why")))
    app.get("/broken")(slow(ValueError("a value nobody should read")))
    app.get("/quick")(lambda: patient.patiently(lambda: {"a": 2}))
    return TestClient(app)


def test_a_long_answer_starts_before_it_is_known_and_ends_as_json(client):
    r = client.get("/good")
    assert r.status_code == 200 and r.text.startswith("\n") and r.json() == {"a": 1}


def test_a_refusal_that_took_long_says_so_inside(client):
    failed = json.loads(client.get("/refused").text)["failed"]
    assert failed["code"] == "BACKUP_CORRUPT" and failed["detail"] == "why" and failed["message"]
    r = client.get("/broken")
    assert r.json()["failed"]["code"] == "INTERNAL_ERROR" and "nobody" not in r.text


def test_a_quick_answer_is_an_ordinary_one(client):
    r = client.get("/quick")
    assert r.json() == {"a": 2} and not r.text.startswith("\n")
    with pytest.raises(InstallerError):
        patient.patiently(lambda: (_ for _ in ()).throw(InstallerError("BACKUP_CORRUPT")))
