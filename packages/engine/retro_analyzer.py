"""Retroactive savings analyzer (asset 6, minimal version).

Input: a CSV of real transactions — date,descriptor,amount[,card_id]
       [,category][,mcc][,issuer_category]
Output: what the wallet COULD have earned (Alchemy-optimal) vs what it DID
earn (if card_id column present), i.e. "you left $X on the table", plus how
much of the spend could be categorized at all and how much was bonus-eligible.

Category resolution per row (T-011), first usable source wins:
  1. `category`        — already in our vocabulary (cards.json _meta.categories)
  2. `mcc`             — via merchants.json _meta.mcc_categories (derived table;
                         MCC is what issuers pay bonuses on, docs/learn/04)
  3. `issuer_category` — the issuer's own label, when it is one of our categories
                         (issuer label vocabularies get a sourced map once a real
                         feed shows them)
  4. the statement descriptor, matched against merchants.json rules
  5. otherwise "other", counted as UNCATEGORIZED
Merchant tags (e.g. loblaw-banners) always come from the descriptor match, so
store-scoped earn rules still apply when a column supplies the category.

This is the acquisition hook, and the simulator uses the same engine — so
running simulate.py IS running this analyzer on synthetic statements.

Usage:
  python packages/engine/retro_analyzer.py statement.csv
  python packages/engine/retro_analyzer.py --demo          # built-in sample statement
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
from datetime import datetime
from typing import Iterable, Optional

sys.path.insert(0, os.path.dirname(__file__))
from optimizer import Txn, Wallet, load_cards  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
CARDS = os.path.join(ROOT, "data", "cards.json")
MERCHANTS = os.path.join(ROOT, "data", "merchants.json")

DEMO_CSV = """date,descriptor,amount,card_id
2026-09-02,PROVIGO #8124 MONTREAL QC,96.40,maple-cashback
2026-09-04,NETFLIX.COM 866-716-0414,18.99,maple-cashback
2026-09-06,PETRO-CANADA 06788 LAVAL,62.00,maple-cashback
2026-09-09,TIM HORTONS #2214,8.45,maple-cashback
2026-09-12,LOBLAWS #1049 TORONTO ON,142.77,maple-cashback
2026-09-14,SHOPPERS DRUG MART #0789,34.20,maple-cashback
2026-09-17,UBER EATS TORONTO ON,41.60,maple-cashback
2026-09-20,WAL-MART SUPERCENTER#3115,88.13,maple-cashback
2026-09-23,ESSO CIRCLE K 7712,54.30,maple-cashback
2026-09-26,BELL CANADA MOBILITY,95.48,maple-cashback
"""


def load_merchants(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["merchants"]


def load_merchants_meta(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["_meta"]


def load_categories(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["_meta"]["categories"]


def match_descriptor(descriptor: str, merchants: list[dict]) -> Optional[dict]:
    up = descriptor.upper()
    for m in merchants:
        if re.search(m["pattern"], up):
            return m
    return None


def categorize(descriptor: str, merchants: list[dict]) -> tuple[str, tuple]:
    m = match_descriptor(descriptor, merchants)
    return (m["category"], tuple(m.get("tags", []))) if m else ("other", ())


OPTIONAL_COLUMNS = ("category", "mcc", "issuer_category")
SOURCES = ("category", "mcc", "issuer_category", "descriptor", "uncategorized")


def resolve_category(row: dict, merchants: list[dict], mcc_table: dict[str, str],
                     categories: Iterable[str]) -> tuple[str, tuple, str]:
    """(category, tags, source) for one parsed row; source is one of SOURCES."""
    known = set(categories)
    hit = match_descriptor(row.get("descriptor", ""), merchants)
    tags = tuple(hit.get("tags", [])) if hit else ()
    cat = (row.get("category") or "").lower()
    if cat in known:
        return cat, tags, "category"
    mcc = row.get("mcc") or ""
    if mcc in mcc_table:
        return mcc_table[mcc], tags, "mcc"
    issuer = (row.get("issuer_category") or "").lower()
    if issuer in known:
        return issuer, tags, "issuer_category"
    if hit:
        return hit["category"], tags, "descriptor"
    return "other", (), "uncategorized"


def parse_rows(text: str):
    """Parse the CSV. Optional columns category/mcc/issuer_category are kept,
    trimmed (mcc reduced to its 4 digits; anything else becomes blank)."""
    rows = list(csv.DictReader(io.StringIO(text)))
    for r in rows:
        r["amount"] = float(r["amount"])
        r["date"] = datetime.strptime(r["date"].strip(), "%Y-%m-%d").date()
        for col in OPTIONAL_COLUMNS:
            r[col] = (r.get(col) or "").strip()
        m = re.fullmatch(r"0*(\d{4})(\.0+)?", r["mcc"])
        r["mcc"] = m.group(1) if m else ""
    return sorted(rows, key=lambda r: r["date"])


def analyze(csv_text: str, cards_path: str = CARDS, merchants_path: str = MERCHANTS) -> dict:
    cards = load_cards(cards_path)
    merchants = load_merchants(merchants_path)
    mcc_table = load_merchants_meta(merchants_path).get("mcc_categories", {}).get("codes", {})
    categories = load_categories(cards_path)
    rows = parse_rows(csv_text)

    optimal_w = Wallet(cards)
    actual_w = Wallet(cards)
    optimal = actual = spend = 0.0
    lines = []
    has_actual = all(r.get("card_id") for r in rows)
    by_source = {s: 0.0 for s in SOURCES}
    bonus_spend = 0.0

    for r in rows:
        cat, tags, source = resolve_category(r, merchants, mcc_table, categories)
        t = Txn(amount=r["amount"], category=cat, date=r["date"], tags=tags)
        spend += t.amount
        by_source[source] += t.amount
        best = optimal_w.best(t)
        # Bonus-eligible: dollars the optimal card earns above its own base rate.
        base = optimal_w._base_pct(optimal_w.cards[best.card_id], t.date)
        bonus_spend += sum(d for pct, d in best.breakdown if pct > base + 1e-9)
        optimal_w.apply(best.card_id, t)
        optimal += best.value
        line = {"descriptor": r["descriptor"], "category": cat, "source": source,
                "amount": t.amount, "optimal_card": best.card_id,
                "optimal_value": round(best.value, 2)}
        if has_actual:
            got = actual_w.apply(r["card_id"], t)
            actual += got.value
            line["actual_card"] = r["card_id"]
            line["actual_value"] = round(got.value, 2)
        lines.append(line)

    share = (lambda x: round(x / spend, 4) if spend else 0.0)
    out = {"transactions": len(rows), "spend": round(spend, 2),
           "optimal_earned": round(optimal, 2),
           "uncategorized_share": share(by_source["uncategorized"]),
           "bonus_eligible_share": share(bonus_spend),
           "category_sources": {k: round(v, 2) for k, v in by_source.items()},
           "lines": lines}
    if has_actual:
        out["actual_earned"] = round(actual, 2)
        out["missed"] = round(optimal - actual, 2)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path", nargs="?")
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()

    if args.demo or not args.csv_path:
        text = DEMO_CSV
        print("(demo statement)\n")
    else:
        with open(args.csv_path, "r", encoding="utf-8") as f:
            text = f.read()

    res = analyze(text)
    for ln in res["lines"]:
        got = f"  got {ln['actual_value']:>5.2f} on {ln['actual_card']}" if "actual_value" in ln else ""
        print(f"{ln['descriptor'][:34]:<36}{ln['category']:<10}"
              f"${ln['amount']:>8.2f}  -> {ln['optimal_card']:<22}"
              f"${ln['optimal_value']:>5.2f}{got}")
    print(f"\nspend ${res['spend']:,.2f} | optimal ${res['optimal_earned']:,.2f}"
          + (f" | actual ${res['actual_earned']:,.2f} | MISSED ${res['missed']:,.2f}"
             if "missed" in res else ""))
    srcs = ", ".join(f"{k} ${v:,.2f}" for k, v in res["category_sources"].items() if v)
    print(f"uncategorized {res['uncategorized_share']:.1%} of spend | "
          f"bonus-eligible {res['bonus_eligible_share']:.1%} of spend | by source: {srcs}")


if __name__ == "__main__":
    main()
