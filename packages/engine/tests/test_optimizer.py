"""Unit tests for the Alchemy optimization engine.

Run: python packages/engine/tests/test_optimizer.py   (or: python -m pytest packages/engine/tests -q)
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from optimizer import Txn, Wallet  # noqa: E402

GROCERY_4 = {
    "id": "g4", "unit": "cashback", "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [{"category": "grocery", "rate": 4.0,
                    "cap": {"amount": 500, "period": "month", "basis": "spend"}}],
}
FLAT_2 = {"id": "flat2", "unit": "cashback", "base_rate": 2.0, "annual_fee": 0, "earn_rules": []}
POINTS_5X = {
    "id": "pts", "unit": "points", "point_value_cents": 1.0, "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [{"category": "dining", "rate": 5.0}],
}
SHARED_POOL = {
    "id": "pool", "unit": "cashback", "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [
        {"category": "grocery", "rate": 4.0,
         "cap": {"amount": 1000, "period": "year", "basis": "spend", "shared_pool": "p4"}},
        {"category": "recurring", "rate": 4.0,
         "cap": {"amount": 1000, "period": "year", "basis": "spend", "shared_pool": "p4"}},
    ],
}
ROTATING = {
    "id": "rot", "unit": "cashback", "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [{"category": "gas", "rate": 5.0, "months": [1, 2, 3]}],
}
SCOPED = {
    "id": "scoped", "unit": "points", "point_value_cents": 0.1, "base_rate": 10, "annual_fee": 0,
    "earn_rules": [{"category": "grocery", "rate": 30, "merchant_scope": ["loblaw-banners"]}],
}


def txn(amount, cat, d=date(2026, 1, 15), tags=()):
    return Txn(amount=amount, category=cat, date=d, tags=tags)


def test_picks_category_bonus_over_flat():
    w = Wallet([GROCERY_4, FLAT_2])
    assert w.best(txn(100, "grocery")).card_id == "g4"
    assert w.best(txn(100, "other")).card_id == "flat2"


def test_points_normalized_to_cash_value():
    w = Wallet([POINTS_5X, FLAT_2])
    ev = w.evaluate("pts", txn(100, "dining"))
    assert abs(ev.value - 5.00) < 1e-9          # 5 pts/$ at 1.0c = 5%
    assert w.best(txn(100, "dining")).card_id == "pts"


def test_point_value_override_changes_ranking():
    w = Wallet([POINTS_5X, FLAT_2], point_value_overrides={"pts": 0.3})
    assert w.best(txn(100, "dining")).card_id == "flat2"  # 5*0.3c = 1.5% < 2%


def test_cap_blending_within_one_txn():
    w = Wallet([GROCERY_4])
    w.apply("g4", txn(400, "grocery"))           # $100 of bonus room left
    ev = w.evaluate("g4", txn(300, "grocery"))   # 100@4% + 200@1% = 6.00
    assert abs(ev.value - 6.00) < 1e-9


def test_optimizer_switches_cards_when_cap_exhausted():
    w = Wallet([GROCERY_4, FLAT_2])
    w.apply("g4", txn(500, "grocery"))           # cap gone
    assert w.best(txn(100, "grocery")).card_id == "flat2"


def test_monthly_cap_resets_next_month():
    w = Wallet([GROCERY_4])
    w.apply("g4", txn(500, "grocery", date(2026, 1, 20)))
    ev = w.evaluate("g4", txn(100, "grocery", date(2026, 2, 1)))
    assert abs(ev.value - 4.00) < 1e-9


def test_shared_pool_consumed_across_categories():
    w = Wallet([SHARED_POOL])
    w.apply("pool", txn(800, "grocery"))
    ev = w.evaluate("pool", txn(400, "recurring"))  # 200@4% + 200@1%
    assert abs(ev.value - (200 * 0.04 + 200 * 0.01)) < 1e-9


def test_rotating_category_months():
    w = Wallet([ROTATING])
    assert abs(w.evaluate("rot", txn(100, "gas", date(2026, 2, 1))).value - 5.0) < 1e-9
    assert abs(w.evaluate("rot", txn(100, "gas", date(2026, 6, 1))).value - 1.0) < 1e-9


def test_merchant_scoped_rule_needs_tag():
    w = Wallet([SCOPED])
    at_loblaws = w.evaluate("scoped", txn(100, "grocery", tags=("loblaw-banners",)))
    elsewhere = w.evaluate("scoped", txn(100, "grocery"))
    assert abs(at_loblaws.value - 3.00) < 1e-9   # 30 pts/$ at 0.1c
    assert abs(elsewhere.value - 1.00) < 1e-9    # base 10 pts/$


def test_apply_returns_same_value_as_evaluate():
    w = Wallet([GROCERY_4])
    e1 = w.evaluate("g4", txn(200, "grocery"))
    e2 = w.apply("g4", txn(200, "grocery"))
    assert abs(e1.value - e2.value) < 1e-9


THEN_RATE = {
    "id": "then", "unit": "points", "point_value_cents": 1.0, "base_rate": 1.0, "annual_fee": 0,
    "earn_rules": [
        {"category": "grocery", "rate": 5.0,
         "cap": {"amount": 2500, "period": "month", "basis": "spend", "shared_pool": "p5",
                 "then_rate": 2.0}},
        {"category": "dining", "rate": 5.0,
         "cap": {"amount": 2500, "period": "month", "basis": "spend", "shared_pool": "p5",
                 "then_rate": 2.0}},
    ],
}


def test_cap_overflow_pays_then_rate_not_base():
    w = Wallet([THEN_RATE])
    w.apply("then", txn(2000, "grocery"))                     # 500 of room left
    ev = w.evaluate("then", txn(1000, "dining"))               # shared pool
    assert abs(ev.value - (500 * 0.05 + 500 * 0.02)) < 1e-9
    assert ev.breakdown == [(5.0, 500), (2.0, 500)]


def test_then_rate_does_not_consume_cap_and_resets_next_period():
    w = Wallet([THEN_RATE])
    w.apply("then", txn(3000, "grocery"))                      # 2500 bonus + 500 overflow
    assert abs(w.evaluate("then", txn(100, "grocery")).value - 2.0) < 1e-9
    feb = txn(100, "grocery", date(2026, 2, 15))
    assert abs(w.evaluate("then", feb).value - 5.0) < 1e-9     # new month, full room
    assert abs(w.evaluate("then", txn(100, "other")).value - 1.0) < 1e-9  # base untouched


def test_without_then_rate_overflow_still_pays_base():
    w = Wallet([GROCERY_4])
    w.apply("g4", txn(500, "grocery"))
    assert abs(w.evaluate("g4", txn(100, "grocery")).value - 1.0) < 1e-9


def test_bonus_threshold_beats_then_rate():
    card = dict(THEN_RATE, id="then_th", bonus_threshold={"amount": 3000, "period": "month"})
    w = Wallet([card])
    w.apply("then_th", txn(2400, "other"))                     # threshold room 600, cap room 2500
    ev = w.evaluate("then_th", txn(1000, "grocery"))
    # 600 at 5x (threshold binds first), nothing past the cap, 400 past threshold at base
    assert abs(ev.value - (600 * 0.05 + 400 * 0.01)) < 1e-9


def test_then_rate_with_threshold_between_cap_and_threshold():
    card = dict(THEN_RATE, id="then_th2", bonus_threshold={"amount": 4000, "period": "month"})
    w = Wallet([card])
    ev = w.evaluate("then_th2", txn(5000, "grocery"))
    # 2500 at 5x (cap), 1500 at 2x (past cap, under threshold), 1000 at base (past threshold)
    assert abs(ev.value - (2500 * 0.05 + 1500 * 0.02 + 1000 * 0.01)) < 1e-9


# ---------------------------------------------------------------- retro analyzer (T-011)

import json  # noqa: E402
import tempfile  # noqa: E402

import retro_analyzer as ra  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "data", "tools"))
import mcc_table  # noqa: E402

_MERCHANTS = json.load(open(ra.MERCHANTS, encoding="utf-8"))
_RULES = _MERCHANTS["merchants"]
_MCC = _MERCHANTS["_meta"]["mcc_categories"]["codes"]
_CATS = ra.load_categories(ra.CARDS)


def _row(descriptor, **cols):
    text = "date,descriptor,amount," + ",".join(cols) + "\n"
    text += f"2026-09-01,{descriptor},10.00," + ",".join(cols.values()) + "\n"
    return ra.parse_rows(text)[0]


def _resolve(descriptor, **cols):
    return ra.resolve_category(_row(descriptor, **cols), _RULES, _MCC, _CATS)


def test_retro_category_column_beats_descriptor():
    assert _resolve("PROVIGO #8124 MONTREAL QC")[0::2] == ("grocery", "descriptor")
    assert _resolve("PROVIGO #8124 MONTREAL QC", category="Dining")[0::2] == ("dining", "category")
    # a value outside our vocabulary is ignored, not trusted
    assert _resolve("PROVIGO #8124 MONTREAL QC", category="Food")[0::2] == ("grocery", "descriptor")


def test_retro_mcc_beats_issuer_category_and_descriptor():
    assert _MCC["5812"] == "dining" and _MCC["5411"] == "grocery"
    cat, _, src = _resolve("SQ *SOMEWHERE", mcc="5812", issuer_category="grocery")
    assert (cat, src) == ("dining", "mcc")
    assert _row("X", mcc="05411")["mcc"] == "5411"
    assert _row("X", mcc="5411.0")["mcc"] == "5411"
    assert _row("X", mcc="541")["mcc"] == ""
    # a code the table leaves out (issuers disagree on 5499) falls through to the next source
    assert "5499" not in _MCC
    assert _resolve("PROVIGO #8124 MONTREAL QC", mcc="5499")[0::2] == ("grocery", "descriptor")


def test_retro_issuer_category_used_only_when_in_vocabulary():
    assert _resolve("ZZZ UNKNOWN SHOP", issuer_category="Gas")[0::2] == ("gas", "issuer_category")
    assert _resolve("ZZZ UNKNOWN SHOP", issuer_category="Restaurants")[0::2] == ("other", "uncategorized")


def test_retro_tags_come_from_descriptor_even_when_a_column_sets_the_category():
    cat, tags, src = _resolve("LOBLAWS #1049 TORONTO ON", mcc="5411")
    assert (cat, src) == ("grocery", "mcc")
    assert "loblaw-banners" in tags


def _analyze(csv_text, cards):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump({"_meta": {"categories": _CATS}, "cards": cards}, f)
    try:
        return ra.analyze(csv_text, cards_path=f.name)
    finally:
        os.unlink(f.name)


def test_retro_reports_uncategorized_and_bonus_eligible_shares():
    csv_text = ("date,descriptor,amount,mcc\n"
                "2026-09-01,ZZZ UNKNOWN SHOP,100.00,\n"          # uncategorized
                "2026-09-02,ZZZ UNKNOWN SHOP,100.00,5411\n"      # grocery via MCC → 4% bonus
                "2026-09-03,PROVIGO #8124 MONTREAL QC,200.00,\n")  # grocery via descriptor
    out = _analyze(csv_text, [GROCERY_4, FLAT_2])
    assert out["spend"] == 400.0
    assert out["uncategorized_share"] == 0.25
    assert out["category_sources"]["uncategorized"] == 100.0
    assert out["category_sources"]["mcc"] == 100.0
    assert out["category_sources"]["descriptor"] == 200.0
    # bonus: the 300 grocery dollars on g4 (4% > its 1% base); the 100 'other' goes to flat 2% base
    assert out["bonus_eligible_share"] == 0.75
    assert [ln["source"] for ln in out["lines"]] == ["uncategorized", "mcc", "descriptor"]


def test_retro_bonus_share_counts_only_dollars_under_the_cap():
    csv_text = "date,descriptor,amount,category\n2026-09-01,X,800.00,grocery\n"
    out = _analyze(csv_text, [GROCERY_4])   # $500/month cap at 4%, the rest at base
    assert out["bonus_eligible_share"] == round(500 / 800, 4)


def test_retro_without_new_columns_matches_descriptor_categorization():
    out = ra.analyze(ra.DEMO_CSV)
    for ln in out["lines"]:
        assert ln["category"] == ra.categorize(ln["descriptor"], _RULES)[0]
    assert set(out["category_sources"]) == set(ra.SOURCES)


def test_mcc_table_is_derivable_and_catches_contradictions():
    assert not mcc_table.problems(_MCC, _RULES)
    assert all(c in _CATS and c != "online" for c in _MCC.values())
    bad = _RULES + [{"pattern": "X", "mcc": "5812", "category": "grocery"}]
    assert any("5812" in p for p in mcc_table.problems(_MCC, bad))


# ---------------------------------------------------------------- T-027 carried balances

AVION_LIKE = {"id": "avion", "unit": "points", "point_value_cents": 1.0, "base_rate": 1.0,
              "annual_fee": 120, "purchase_apr_pct": 20.99, "earn_rules": []}
LOW_RATE = {"id": "lowrate", "card_class": "no-rewards", "unit": "cashback", "base_rate": 0.0,
            "annual_fee": 20, "purchase_apr_pct": 12.99, "earn_rules": []}
LOW_RATE_NO_APR = {"id": "lowrate2", "card_class": "no-rewards", "unit": "cashback",
                   "base_rate": 0.0, "annual_fee": 0, "earn_rules": []}

def approx(a, b, eps=1e-9):
    return abs(a - b) < eps


_T27 = Txn(amount=100.0, category="other", date=date(2026, 11, 23))


def test_no_balance_ranking_unchanged():
    plain = Wallet([AVION_LIKE, LOW_RATE, FLAT_2]).rank(_T27)
    empty = Wallet([AVION_LIKE, LOW_RATE, FLAT_2], balances=[]).rank(_T27)
    assert [(e.card_id, e.value) for e in plain] == [(e.card_id, e.value) for e in empty]
    assert plain[0].card_id == "flat2" and plain[0].interest_cost == 0.0
    assert not any(e.carrying_balance for e in plain)


def test_balance_on_best_card_routes_away():
    w = Wallet([AVION_LIKE, LOW_RATE], balances={"avion"})
    ranked = w.rank(_T27)
    assert ranked[0].card_id == "lowrate"
    av = next(e for e in ranked if e.card_id == "avion")
    # 1 pt/$ at 1c (1% back) minus 20.99% x 30/365 of interest on $100
    assert approx(av.interest_cost, 100 * 0.2099 * 30 / 365)
    assert approx(av.value, 1.0 - 100 * 0.2099 * 30 / 365)
    assert av.carrying_balance and av.apr_pct == 20.99 and not av.apr_assumed


def test_balance_cost_is_netted_not_a_veto():
    # The spec's cost model (APR x 30/365) is a cost, not a ban: a 4% earner carrying a
    # balance (4% - 1.73% = 2.27%) still beats a 1% card that carries none.
    w = Wallet([GROCERY_4, {**FLAT_2, "id": "one", "base_rate": 1.0}], balances={"g4"})
    t = Txn(amount=100.0, category="grocery", date=date(2026, 3, 1))
    assert w.best(t).card_id == "g4"


def test_balance_cost_is_proportional_to_days():
    w = Wallet([AVION_LIKE], balances={"avion"}, balance_days=60)
    assert approx(w.evaluate("avion", _T27).interest_cost, 100 * 0.2099 * 60 / 365)


def test_balance_on_every_card_routes_to_lowest_apr():
    # FLAT_2 has no sourced APR -> assumed 20.99; the low-rate card's 12.99 wins even though
    # the 2% card nets more value this month.
    w = Wallet([FLAT_2, LOW_RATE, AVION_LIKE], balances={"flat2", "lowrate", "avion"})
    ranked = w.rank(_T27)
    assert ranked[0].card_id == "lowrate"
    flat = next(e for e in ranked if e.card_id == "flat2")
    assert flat.apr_assumed and flat.apr_pct == 20.99
    # equal APR -> value breaks the tie (flat 2% beats avion 1%)
    assert [e.card_id for e in ranked[1:]] == ["flat2", "avion"]


def test_unknown_apr_is_assumed_and_flagged():
    w = Wallet([LOW_RATE_NO_APR], balances={"lowrate2"})
    ev = w.evaluate("lowrate2", _T27)
    assert ev.apr_assumed and ev.apr_pct == 20.99 and ev.value < 0


def test_balance_does_not_touch_cap_usage():
    w = Wallet([GROCERY_4], balances={"g4"})
    t = Txn(amount=200.0, category="grocery", date=date(2026, 3, 1))
    w.apply("g4", t)
    assert sum(w.usage.values()) == 200.0


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"ok  {fn.__name__}")
    print(f"\n{len(fns)} tests passed")
