"""Tests for schema v0.2 constructs (ticket T-008).

Run: python packages/engine/tests/test_schema_v02.py
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from optimizer import (  # noqa: E402
    DEFAULT_FX_FEE_PCT, Txn, Wallet, annual_fee_on, fx_fee_pct_of, materialize_chooser,
)


def txn(amount, cat, d=date(2026, 6, 15), tags=(), units=None):
    return Txn(amount=amount, category=cat, date=d, tags=tags, units=units)


# ---- effective dates --------------------------------------------------------

DATED = {
    "id": "dated", "unit": "cashback", "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [
        {"category": "grocery", "rate": 4.0, "effective_to": "2026-11-18"},
        {"category": "grocery", "rate": 2.0, "effective_from": "2026-11-18"},
    ],
}


def test_effective_dates_select_rule_set_by_txn_date():
    w = Wallet([DATED])
    assert abs(w.evaluate("dated", txn(100, "grocery", date(2026, 11, 17))).value - 4.0) < 1e-9
    assert abs(w.evaluate("dated", txn(100, "grocery", date(2026, 11, 18))).value - 2.0) < 1e-9


# ---- fee schedules & monthly billing -----------------------------------------

def test_fee_schedule_and_monthly_billing():
    card = {"id": "f", "annual_fee": 139, "fee_schedule": [{"from": "2027-01-12", "annual_fee": 159}]}
    assert annual_fee_on(card, date(2027, 1, 11)) == 139
    assert annual_fee_on(card, date(2027, 1, 12)) == 159
    monthly = {"id": "m", "fee_billing": "monthly", "monthly_fee": 15.99}
    assert abs(annual_fee_on(monthly, date(2026, 1, 1)) - 191.88) < 1e-9


def test_base_rate_schedule():
    card = {"id": "b", "unit": "cashback", "base_rate": 1.5, "annual_fee": 0, "earn_rules": [],
            "base_rate_schedule": [{"from": "2026-11-18", "base_rate": 1.0}]}
    w = Wallet([card])
    assert abs(w.evaluate("b", txn(100, "other", date(2026, 11, 1))).value - 1.5) < 1e-9
    assert abs(w.evaluate("b", txn(100, "other", date(2026, 12, 1))).value - 1.0) < 1e-9


# ---- account-level bonus threshold -------------------------------------------

THRESHOLD = {
    "id": "th", "unit": "cashback", "base_rate": 1.0, "annual_fee": 0,
    "bonus_threshold": {"amount": 1000, "period": "year"},
    "earn_rules": [{"category": "grocery", "rate": 4.0}],
}


def test_threshold_counts_all_spend_and_blends():
    w = Wallet([THRESHOLD])
    w.apply("th", txn(900, "other"))                 # non-bonus spend still counts
    ev = w.evaluate("th", txn(300, "grocery"))        # 100@4% + 200@1% = 6.00
    assert abs(ev.value - 6.00) < 1e-9
    w.apply("th", txn(300, "grocery"))
    assert abs(w.evaluate("th", txn(100, "grocery")).value - 1.00) < 1e-9  # exhausted
    assert abs(w.evaluate("th", txn(100, "grocery", date(2027, 1, 5))).value - 4.00) < 1e-9  # new year


# ---- per-unit earn -----------------------------------------------------------

PER_LITRE = {
    "id": "pl", "unit": "points", "point_value_cents": 0.1, "base_rate": 10, "annual_fee": 0,
    "earn_rules": [{"category": "gas", "per_unit": {"unit": "litre", "points": 30, "assumed_unit_price": 1.50},
                    "merchant_scope": ["esso-mobil"]}],
}


def test_per_unit_uses_units_when_known_else_assumed_price():
    w = Wallet([PER_LITRE])
    known = w.evaluate("pl", txn(75, "gas", tags=("esso-mobil",), units=40))   # 1200 pts = $1.20
    assert abs(known.value - 1.20) < 1e-9
    est = w.evaluate("pl", txn(75, "gas", tags=("esso-mobil",)))               # 50 L → 1500 pts = $1.50
    assert abs(est.value - 1.50) < 1e-9
    elsewhere = w.evaluate("pl", txn(75, "gas"))                               # base 10 pts/$ = $0.75
    assert abs(elsewhere.value - 0.75) < 1e-9


# ---- conditional rules & wildcard category -----------------------------------

CONDITIONAL = {
    "id": "cond", "unit": "cashback", "base_rate": 1.5, "annual_fee": 0,
    "earn_rules": [{"category": "*", "rate": 2.0, "requires": ["telecom-customer"],
                    "cap": {"amount": 61000, "period": "year", "basis": "spend"}}],
}


def test_requires_attribute_and_wildcard_category():
    plain = Wallet([CONDITIONAL])
    assert abs(plain.evaluate("cond", txn(100, "grocery")).value - 1.5) < 1e-9
    customer = Wallet([CONDITIONAL], attributes={"telecom-customer"})
    assert abs(customer.evaluate("cond", txn(100, "grocery")).value - 2.0) < 1e-9
    assert abs(customer.evaluate("cond", txn(100, "other")).value - 2.0) < 1e-9
    customer.apply("cond", txn(61000, "other"))
    assert abs(customer.evaluate("cond", txn(100, "other")).value - 1.5) < 1e-9  # cap gone


# ---- chooser cards -----------------------------------------------------------

CHOOSER = {
    "id": "ch", "unit": "cashback", "base_rate": 0.5, "annual_fee": 0, "earn_rules": [],
    "chooser": {"count": 2, "rate": 2.0, "options": ["grocery", "gas", "dining", "recurring"],
                "bonus_choice": {"requires": ["savings-account"], "count": 3},
                "default_choices": ["grocery", "gas", "recurring"]},
}


def test_chooser_materializes_count_and_bonus_choice():
    w = Wallet([CHOOSER])
    assert abs(w.evaluate("ch", txn(100, "grocery")).value - 2.0) < 1e-9
    assert abs(w.evaluate("ch", txn(100, "recurring")).value - 0.5) < 1e-9   # third pick not allowed
    w3 = Wallet([CHOOSER], attributes={"savings-account"})
    assert abs(w3.evaluate("ch", txn(100, "recurring")).value - 2.0) < 1e-9
    wx = Wallet([CHOOSER], choices={"ch": ["dining", "gas"]})
    assert abs(wx.evaluate("ch", txn(100, "dining")).value - 2.0) < 1e-9
    assert abs(wx.evaluate("ch", txn(100, "grocery")).value - 0.5) < 1e-9
    assert [r["category"] for r in materialize_chooser(CHOOSER, ["gas", "other", "dining"])] == ["gas", "dining"]


# ---- foreign-transaction fee (T-023) ------------------------------------------

POINTS_FX = {  # 1 pt/$ at 1c, 2.5% FX — the 2026-11-20 test's USD loser
    "id": "pts", "unit": "points", "point_value_cents": 1.0, "base_rate": 1.0,
    "annual_fee": 120, "fx_fee_pct": 2.5, "earn_rules": [],
}
NO_FX = {  # 1 pt/$ at 1c, no FX fee (a Passport-style card)
    "id": "nofx", "unit": "points", "point_value_cents": 1.0, "base_rate": 1.0,
    "annual_fee": 150, "fx_fee_pct": 0, "earn_rules": [],
}
RICH_UNKNOWN = {  # 2% cash, fee not sourced yet
    "id": "rich", "unit": "cashback", "base_rate": 2.0, "annual_fee": 0, "earn_rules": [],
}


def fx(amount, cur, cat="online"):
    return Txn(amount=amount, category=cat, date=date(2026, 11, 20), currency=cur)


def test_cad_purchase_ignores_fx_fee():
    w = Wallet([POINTS_FX, NO_FX, RICH_UNKNOWN])
    ev = w.evaluate("pts", fx(100, "CAD"))
    assert abs(ev.value - 1.0) < 1e-9 and ev.fx_fee == 0.0 and not ev.fx_fee_assumed
    assert w.best(fx(100, "CAD")).card_id == "rich"
    # default currency is CAD: existing callers are unchanged
    assert abs(w.evaluate("pts", txn(100, "online")).value - 1.0) < 1e-9


def test_usd_purchase_nets_the_fee_and_routes_to_no_fx_card():
    w = Wallet([POINTS_FX, NO_FX, RICH_UNKNOWN])
    t = fx(30, "USD")
    pts = w.evaluate("pts", t)
    assert abs(pts.fx_fee - 0.75) < 1e-9 and abs(pts.value - (0.30 - 0.75)) < 1e-9  # loses money
    assert not pts.fx_fee_assumed and pts.fx_fee_pct == 2.5
    nofx = w.evaluate("nofx", t)
    assert abs(nofx.value - 0.30) < 1e-9 and nofx.fx_fee == 0.0
    rich = w.evaluate("rich", t)
    assert rich.fx_fee_assumed and rich.fx_fee_pct == DEFAULT_FX_FEE_PCT
    assert abs(rich.value - (0.60 - 0.75)) < 1e-9
    assert [e.card_id for e in w.rank(t)] == ["nofx", "rich", "pts"]
    assert abs(nofx.effective_pct - 1.0) < 1e-9


def test_fx_fee_does_not_consume_cap_room_differently():
    capped = {"id": "cap", "unit": "cashback", "base_rate": 1.0, "fx_fee_pct": 2.5,
              "earn_rules": [{"category": "online", "rate": 4.0, "cap": {"amount": 50, "period": "month"}}]}
    w = Wallet([capped])
    w.apply("cap", fx(40, "USD"))
    ev = w.evaluate("cap", fx(40, "USD"))
    assert ev.breakdown == [(4.0, 10.0), (1.0, 30.0)]
    assert abs(ev.value - (0.40 + 0.30 - 1.0)) < 1e-9


def test_fx_fee_pct_of():
    assert fx_fee_pct_of({"fx_fee_pct": 0}) == (0.0, False)
    assert fx_fee_pct_of({"fx_fee_pct": 2.5}) == (2.5, False)
    assert fx_fee_pct_of({}) == (DEFAULT_FX_FEE_PCT, True)
    assert fx_fee_pct_of({"fx_fee_pct": None}) == (DEFAULT_FX_FEE_PCT, True)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"ok  {fn.__name__}")
    print(f"\n{len(fns)} tests passed")
