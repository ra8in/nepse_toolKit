"""Automated tests for NEPSE Toolkit calculation engine and FastAPI endpoints."""

from __future__ import annotations

import importlib
import pytest
from fastapi.testclient import TestClient

from api.index import app

client = TestClient(app)


def test_health_and_rates_endpoints():
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "nepse-toolkit"}

    rates = client.get("/api/rates")
    assert rates.status_code == 200
    body = rates.json()
    assert body["minimum_commission"] == 10.0
    assert body["sebon_fee_pct"] == 0.015
    assert body["dp_charge_per_leg"] == 25.0
    assert body["capital_gains_tax"]["short_term_rate_pct"] == 5.0
    assert body["capital_gains_tax"]["long_term_rate_pct"] == 3.75
    assert body["capital_gains_tax"]["institutional_rate_pct"] == 10.0
    assert body["dividend_tax_pct"] == 5.0
    assert len(body["commission_slabs"]) == 5


def test_frontend_served_locally():
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "NEPSE Toolkit" in res.text
    assert '<div id="root"></div>' in res.text


def test_buy_mode_calculation():
    res = client.post("/api/buy-sell", json={"mode": "buy", "qty": 100, "price": 500})
    assert res.status_code == 200
    data = res.json()
    assert data["share_amount"] == 50000.0
    assert data["commission_rate_pct"] == 0.36
    assert data["commission"] == 180.0
    assert data["sebon_fee"] == 7.5
    assert data["dp_fee"] == 25.0
    assert data["total_cost"] == 50212.5
    assert data["effective_price"] == 502.13


def test_sell_mode_buy_price_short_long_and_institutional():
    # Short-term individual (5%)
    short = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": 100,
            "price": 560,
            "is_wacc_entry": False,
            "purchase_price": 500,
            "investor_type": "individual",
            "holding_period": "short",
        },
    ).json()
    assert short["total_cost_basis"] == 50212.5
    assert short["cgt_rate_pct"] == 5.0
    assert short["gross_profit"] == 5569.3
    assert short["cgt"] == 278.47
    assert short["net_receivable"] == 55503.33
    assert short["net_profit"] == 5290.83
    assert short["is_profit"] is True

    # Long-term individual (3.75%)
    long_res = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": 100,
            "price": 560,
            "is_wacc_entry": False,
            "purchase_price": 500,
            "investor_type": "individual",
            "holding_period": "long",
        },
    ).json()
    assert long_res["cgt_rate_pct"] == 3.75
    assert long_res["cgt"] == 208.85
    assert long_res["net_profit"] == 5360.45

    # Institutional (10%)
    inst_res = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": 100,
            "price": 560,
            "is_wacc_entry": False,
            "purchase_price": 500,
            "investor_type": "institutional",
        },
    ).json()
    assert inst_res["cgt_rate_pct"] == 10.0
    assert inst_res["cgt"] == 556.93


def test_sell_mode_wacc_entry_and_loss_has_zero_cgt():
    res = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": 10,
            "price": 95,
            "is_wacc_entry": True,
            "purchase_price": 105,
            "investor_type": "individual",
            "holding_period": "short",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["total_cost_basis"] == 1050.0
    assert data["min_commission_applied"] is True
    assert data["commission"] == 10.0
    assert data["cgt"] == 0.0
    assert data["net_profit"] < 0
    assert data["is_profit"] is False


@pytest.mark.parametrize(
    "qty,buy_price,expected_rate",
    [
        (100, 20, 0.36),        # Rs 2,000 (min comm Rs 10 applies)
        (100, 400, 0.36),       # Rs 40,000 (<= 50k)
        (100, 500, 0.36),       # Rs 50,000 boundary
        (1000, 500, 0.33),      # Rs 5,00,000 boundary
        (2000, 800, 0.31),      # Rs 16,00,000 (5L - 20L)
        (5000, 1000, 0.27),     # Rs 50,00,000 (20L - 1Cr)
        (20000, 1000, 0.24),    # Rs 2,00,00,000 (> 1Cr)
    ],
)
def test_commission_slabs_and_exact_break_even(qty, buy_price, expected_rate):
    buy_res = client.post("/api/buy-sell", json={"mode": "buy", "qty": qty, "price": buy_price}).json()
    assert buy_res["commission_rate_pct"] == expected_rate

    sell_init = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": qty,
            "price": buy_price,
            "is_wacc_entry": False,
            "purchase_price": buy_price,
        },
    ).json()
    be_price = sell_init["break_even_price"]
    assert be_price > buy_price

    at_be = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": qty,
            "price": be_price,
            "is_wacc_entry": False,
            "purchase_price": buy_price,
        },
    ).json()
    assert at_be["net_profit"] >= 0

    below_be = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": qty,
            "price": round(be_price - 0.01, 2),
            "is_wacc_entry": False,
            "purchase_price": buy_price,
        },
    ).json()
    assert below_be["net_profit"] < 0


def test_break_even_right_across_50k_slab_boundary():
    res = client.post(
        "/api/buy-sell",
        json={
            "mode": "sell",
            "qty": 100,
            "price": 500,
            "is_wacc_entry": False,
            "purchase_price": 495.85,
        },
    ).json()
    assert res["break_even_price"] == 500.01


def test_adjustment_bonus_and_right_separate():
    bonus = client.post(
        "/api/adjustment",
        json={"type": "bonus", "ltp": 600, "percent": 15},
    )
    assert bonus.status_code == 200
    assert bonus.json()["adjusted_price"] == 521.74

    right = client.post(
        "/api/adjustment",
        json={"type": "right", "ltp": 600, "percent": 20, "paid_up": 100},
    )
    assert right.status_code == 200
    assert right.json()["adjusted_price"] == 516.67


def test_dividend_standard_and_tax_shortfall():
    res = client.post(
        "/api/dividend",
        json={"qty": 100, "bonus_percent": 15, "cash_percent": 5, "face_value": 100},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["bonus_units"] == 15.0
    assert data["gross_cash"] == 500.0
    assert data["tax_on_cash"] == 25.0
    assert data["tax_on_bonus"] == 75.0
    assert data["total_tax"] == 100.0
    assert data["net_cash_receivable"] == 400.0
    assert data["payable_by_user"] == 0.0

    shortfall = client.post(
        "/api/dividend",
        json={"qty": 15, "bonus_percent": 10, "cash_percent": 0, "face_value": 100},
    )
    assert shortfall.status_code == 200
    sdata = shortfall.json()
    assert sdata["bonus_units"] == 1.5
    assert sdata["whole_bonus_units"] == 1
    assert sdata["fractional_bonus_units"] == 0.5
    assert sdata["net_cash_receivable"] == 0.0
    assert sdata["payable_by_user"] == 7.5

    # Non-100 face values (e.g. SHL Rs 10, HATHY Rs 50)
    shl = client.post(
        "/api/dividend",
        json={"qty": 100, "bonus_percent": 10, "cash_percent": 20, "face_value": 10},
    )
    assert shl.status_code == 200
    shl_data = shl.json()
    assert shl_data["face_value"] == 10.0
    assert shl_data["gross_cash"] == 200.0
    assert shl_data["tax_on_cash"] == 10.0
    assert shl_data["tax_on_bonus"] == 5.0
    assert shl_data["net_cash_receivable"] == 185.0

    hathy_right = client.post(
        "/api/adjustment",
        json={"type": "right", "ltp": 600, "percent": 50, "paid_up": 50},
    )
    assert hathy_right.status_code == 200
    assert hathy_right.json()["adjusted_price"] == 416.67


def test_dividend_with_right_shares():
    res = client.post(
        "/api/dividend",
        json={
            "qty": 103,
            "bonus_percent": 10,
            "cash_percent": 5,
            "right_percent": 25,
            "face_value": 100,
        },
    )
    assert res.status_code == 200
    d = res.json()
    # 103 * 25% = 25.75 -> whole right = 25 (fractional 0.75 ineligible)
    assert d["right_units"] == 25.75
    assert d["whole_right_units"] == 25
    assert d["fractional_right_units"] == 0.75
    assert d["right_shares_cost"] == 2500.0
    # Bonus: 10.3 -> 10 whole; Cash: 103*5 = 515; Tax: cash 25.75 + bonus 51.50 = 77.25
    assert d["net_cash_receivable"] == 437.75
    assert d["net_cash_after_right"] == 0.0
    assert d["total_cash_payable_with_right"] == 2062.25
    assert d["total_shares_after"] == 103 + 10 + 25


def test_averaging_buy_and_par_lots():
    res = client.post(
        "/api/averaging",
        json={
            "rows": [
                {"qty": 100, "price": 500, "lot_type": "buy"},
                {"qty": 15, "price": 100, "lot_type": "par"},
            ]
        },
    )
    assert res.status_code == 200
    data = res.json()
    # Lot 1 buy cost = 50212.50, Lot 2 par cost = 1500.00 -> total = 51712.50 / 115 = 449.67
    assert data["total_qty"] == 115
    assert data["total_investment"] == 51712.5
    assert data["average_wacc"] == 449.67
    assert data["rows"][0]["fees"] == 212.5
    assert data["rows"][1]["fees"] == 0.0


@pytest.mark.parametrize(
    "endpoint,payload,bad_field",
    [
        ("/api/buy-sell", {"mode": "buy", "qty": 0, "price": 500}, "qty"),
        ("/api/buy-sell", {"mode": "buy", "qty": 10.5, "price": 500}, "qty"),
        ("/api/buy-sell", {"mode": "buy", "qty": "abc", "price": 500}, "qty"),
        ("/api/buy-sell", {"mode": "buy", "qty": True, "price": 500}, "qty"),
        ("/api/buy-sell", {"mode": "sell", "qty": 100, "price": 500}, "input"),
        ("/api/adjustment", {"type": "bonus", "ltp": 0, "percent": 15}, "ltp"),
        ("/api/adjustment", {"type": "right", "ltp": 500, "percent": -5}, "percent"),
        ("/api/dividend", {"qty": 100, "bonus_percent": -1, "cash_percent": 5}, "bonus_percent"),
        ("/api/averaging", {"rows": []}, "rows"),
    ],
)
def test_validation_returns_clear_422_errors(endpoint, payload, bad_field):
    res = client.post(endpoint, json=payload)
    assert res.status_code == 422
    data = res.json()
    assert "message" in data and len(data["message"]) > 0
    assert bad_field in data["errors"]
    assert "Value error," not in data["errors"][bad_field]


def test_vercel_mode_skips_static_mount_and_keeps_api(monkeypatch):
    import api.index as index_mod

    monkeypatch.setenv("VERCEL", "1")
    reloaded = importlib.reload(index_mod)
    vercel_client = TestClient(reloaded.app)
    assert vercel_client.get("/api/health").status_code == 200
    assert vercel_client.get("/").status_code == 404

    monkeypatch.delenv("VERCEL", raising=False)
    importlib.reload(index_mod)
