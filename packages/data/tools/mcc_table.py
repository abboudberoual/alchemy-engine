"""MCC → category table for merchants.json `_meta.mcc_categories` (T-011).

The table is DERIVED, never hand-typed: a code enters only when every merchants.json rule whose
`mcc` is exactly that 4-digit code agrees on one category, and at least MIN_RULES rules carry
it. Each of those rules holds its own sources, so the table inherits them. Codes the rules
disagree on (5499 misc food, 5651 family clothing, 5732 electronics, 4112 rail…) stay out on
purpose: issuers treat them differently, and the descriptor rules decide those. `online` is
excluded because it is a channel, not something an MCC states.

Usage (repo root):
  python packages/data/tools/mcc_table.py           # print the derived table
  python packages/data/tools/mcc_table.py --write   # write it into merchants.json _meta
validate.py fails when a stored code is contradicted by a rule (a rule with that exact mcc and
another category) or falls below MIN_RULES; re-run with --write to refresh. New codes becoming
eligible do not fail validation, so the nightly merchant runs are not blocked.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
MERCHANTS = os.path.join(HERE, "..", "merchants.json")
MIN_RULES = 2
EXCLUDED_CATEGORIES = {"online"}
NOTE = ("Derived by packages/data/tools/mcc_table.py from the merchants.json rules (exact 4-digit "
        "mcc, unanimous category, >=2 rules; each rule carries its sources). Used by "
        "retro_analyzer when a statement row has an mcc column. Do not edit by hand.")


def derive(merchants: list[dict]) -> dict[str, str]:
    by_code: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for m in merchants:
        code = str(m.get("mcc", "")).strip()
        if re.fullmatch(r"\d{4}", code):
            by_code[code][m["category"]] += 1
    table = {}
    for code in sorted(by_code):
        cats = by_code[code]
        if len(cats) != 1:
            continue
        (cat, n), = cats.items()
        if n >= MIN_RULES and cat not in EXCLUDED_CATEGORIES:
            table[code] = cat
    return table


def problems(stored: dict[str, str], merchants: list[dict]) -> list[str]:
    """Stored codes that the rules no longer support (empty list = consistent)."""
    fresh = derive(merchants)
    return [f"merchants _meta.mcc_categories[{code}]={cat!r} no longer derivable from the rules "
            f"(now {fresh.get(code)!r}); run python packages/data/tools/mcc_table.py --write"
            for code, cat in stored.items() if fresh.get(code) != cat]


def stored_block(table: dict[str, str]) -> dict:
    return {"_note": NOTE, "codes": table}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    with open(MERCHANTS, "r", encoding="utf-8") as f:
        raw = f.read()
    doc = json.loads(raw)
    # Keep whatever indentation the file already uses (the merchant agent writes indent=1).
    second = raw.split("\n", 2)[1] if "\n" in raw else ""
    indent = len(second) - len(second.lstrip(" ")) or 2
    table = derive(doc["merchants"])
    if a.write:
        doc["_meta"]["mcc_categories"] = stored_block(table)
        with open(MERCHANTS, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=indent, ensure_ascii=False)
            f.write("\n")
    for code, cat in table.items():
        print(f"{code}  {cat}")
    print(f"{len(table)} codes" + (" → merchants.json _meta.mcc_categories" if a.write else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
