"""HTTP API: happy paths, error mapping, batch limits."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from bondengine.api import app

client = TestClient(app)

GSEC: dict[str, Any] = {"id": "GS", "market": "INR_GSEC", "issue_date": "2024-04-15",
                        "maturity_date": "2034-04-15", "coupon_rate": "0.0718"}


def test_health() -> None:
    assert client.get("/health").json()["status"] == "ok"


def test_ui_served() -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Bond Pricing Engine" in r.text


def test_ui_assets_served() -> None:
    assert "/v1/price" in client.get("/static/app.js").text
    assert client.get("/static/style.css").status_code == 200


def test_price_then_yield_round_trip() -> None:
    r = client.post("/v1/price", json={"termsheet": GSEC, "settlement_date": "2026-12-04",
                                       "yield": 0.0705})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dirty"] == pytest.approx(body["clean"] + body["accrued"], abs=1e-12)
    r2 = client.post("/v1/price", json={"termsheet": GSEC, "settlement_date": "2026-12-04",
                                        "clean_price": body["clean"]})
    assert r2.json()["yield"] == pytest.approx(0.0705, abs=1e-12)


def test_trade_date_rolls_to_settlement() -> None:
    r = client.post("/v1/price", json={"termsheet": GSEC, "trade_date": "2026-12-11",
                                       "yield": 0.07})
    # Friday 11 Dec 2026 + T+1 skips the 2nd Saturday and Sunday
    assert r.json()["settlement_date"] == "2026-12-14"


@pytest.mark.parametrize("body", [
    {"termsheet": GSEC, "settlement_date": "2026-12-04"},  # neither yield nor price
    {"termsheet": GSEC, "settlement_date": "2026-12-04", "yield": 0.07, "clean_price": 99},
    {"termsheet": GSEC, "yield": 0.07},  # no dates
    {"termsheet": {**GSEC, "coupon": 0.07}, "settlement_date": "2026-12-04", "yield": 0.07},
    {"termsheet": GSEC, "settlement_date": "2040-01-01", "yield": 0.07},
])
def test_engine_errors_become_422_with_problems(body: dict[str, Any]) -> None:
    r = client.post("/v1/price", json=body)
    assert r.status_code == 422
    assert r.json()["problems"]


def test_schedule_endpoint() -> None:
    r = client.post("/v1/schedule", json={"termsheet": GSEC})
    assert len(r.json()["flows"]) == 20


def test_batch_yields() -> None:
    items = [{"termsheet": GSEC, "settlement_date": "2026-12-04", "clean_price": p}
             for p in (98.0, 100.0, 102.0)]
    r = client.post("/v1/batch/yields", json={"items": items})
    ys = r.json()["yields"]
    assert ys[0] > ys[1] > ys[2]


def test_batch_limits() -> None:
    assert client.post("/v1/batch/yields", json={"items": []}).status_code == 422
