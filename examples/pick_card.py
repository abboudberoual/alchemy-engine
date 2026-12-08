"""Pick the best of three fictional cards for a few purchases.

Run from the repo root:  python examples/pick_card.py
"""
import json
import os
import sys
from datetime import date

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "packages", "engine"))

from optimizer import Txn, Wallet  # noqa: E402

cards = json.load(open(os.path.join(ROOT, "packages", "data", "cards.json"), encoding="utf-8"))["cards"]
names = {c["id"]: f'{c["issuer"]} {c["name"]}' for c in cards}
wallet = Wallet(cards)

purchases = [
    ("Groceries", Txn(amount=142.77, category="grocery", date=date(2026, 9, 12))),
    ("Dinner", Txn(amount=86.00, category="dining", date=date(2026, 9, 13))),
    ("Gas", Txn(amount=62.00, category="gas", date=date(2026, 9, 14))),
    ("Hardware store", Txn(amount=120.00, category="other", date=date(2026, 9, 15))),
    ("Hotel in New York (USD)", Txn(amount=300.00, category="travel", date=date(2026, 9, 16), currency="USD")),
]

for label, txn in purchases:
    best = wallet.best(txn)
    verb = "earns" if best.value >= 0 else "costs"
    print(f"{label:<26} ${txn.amount:>7.2f}  ->  {names[best.card_id]:<34} {verb} ${abs(best.value):.2f}")
