"""Alchemy optimization engine (schema v0.2).

Pure, dependency-free core: given a wallet (cards + cap usage state) and a
purchase (category, amount, date, optional merchant tags / units), rank every
card by the marginal dollar value it returns on this purchase.

Schema v0.1 behaviours:
- Cashback vs points cards normalized via point_value_cents (overridable per
  user preference, e.g. valuing a transferable points currency at 1.8c for travel redeemers).
- Spend caps (monthly/annual), including caps SHARED across categories via
  `shared_pool` (e.g. 4% on groceries+recurring up to a combined $25k/yr).
- Cap blending: if a $300 purchase has $100 of bonus room left, value is
  100*bonus + 200*base.
- Cap overflow rate (T-014): cap["then_rate"] (rate-units) is paid on spend
  past the cap instead of base, e.g. 5 pts/$ -> 2 pts/$ after $2,500/month.
  A card-level bonus_threshold still wins: past it, everything pays base.
- Rotating windows via rule["months"] (list of month numbers).
- Merchant-scoped rules via rule["merchant_scope"] matched against txn tags.
- Chronological state: apply() mutates usage so simulations are path-aware.

Schema v0.2 additions (ticket T-008 — constructs found in verification):
- Effective dates: rule["effective_from"] / rule["effective_to"] (ISO dates,
  inclusive/exclusive) so restructures can be encoded ahead of time and the
  engine picks the right rule set for the transaction date.
- Fee schedules: card["fee_schedule"] = [{"from": ISO, "annual_fee": x}] and
  monthly billing (card["fee_billing"]="monthly", card["monthly_fee"]) — see
  annual_fee_on(card, date).
- Account-level bonus threshold: card["bonus_threshold"] =
  {"amount": N, "period": "year"|"month"} — once TOTAL spend on the card in
  the period passes N, every bonus rule drops to base (blended within a txn).
- Per-unit earn: rule["per_unit"] = {"unit": "litre", "points": 30,
  "assumed_unit_price": 1.55} — value is points × units; when the txn has no
  units, units = amount / assumed_unit_price.
- Conditional rules: rule["requires"] = ["telecom-customer", ...] must all be
  present in Wallet(attributes=...) for the rule to apply.
- Wildcard category: rule["category"] = "*" applies to every category.
- Chooser cards: card["chooser"] = {"count": 2, "rate": 2.0,
  "options": [...], "bonus_choice": {"requires": [...], "count": 3},
  "default_choices": [...]} materializes into earn_rules at Wallet init from
  Wallet(choices={card_id: [categories]}) (or default_choices, or the first
  `count` options).

Foreign currency (T-023):
- card["fx_fee_pct"] (optional number, sourced like any rate; absent = unknown)
  is the issuer's foreign-transaction fee. When Txn.currency is not CAD, the
  card's value is earn minus amount × fee; an unknown fee is assumed to be
  DEFAULT_FX_FEE_PCT and the eval says so (fx_fee_assumed), so a no-FX card
  rises above a richer earner that would lose money on the fee. CAD purchases
  (the default) are untouched.

Carried balances and low-rate cards (T-027):
- card["card_class"] = "no-rewards" marks a low-rate / no-reward card (base_rate 0, no
  earn_rules); card["purchase_apr_pct"] (optional, sourced) is its purchase interest rate.
- Wallet(balances={card_id, ...}) names the cards the user is carrying a balance on. A card
  carrying a balance has no grace period, so the purchase costs interest from day one:
  amount × APR × balance_days/365 (default 30 days) is netted from its value (an unknown APR
  is assumed DEFAULT_PURCHASE_APR_PCT and the eval says so). When EVERY candidate card carries
  a balance, rank() routes to the lowest APR (value breaks ties). No balances = unchanged.

This module is the IP core; keep it pure (no I/O) and fully unit-tested.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date as Date
from typing import Iterable, Optional

WILDCARD = "*"
TOTAL_POOL = "__total__"
HOME_CURRENCY = "CAD"
# T-023: the common Canadian foreign-transaction fee, assumed when a card's is unknown.
DEFAULT_FX_FEE_PCT = 2.5
# T-027: the common Canadian purchase APR, assumed when a card's is not sourced.
DEFAULT_PURCHASE_APR_PCT = 20.99
# T-027: days of interest charged on a purchase made on a card carrying a balance.
DEFAULT_BALANCE_DAYS = 30
NO_REWARDS = "no-rewards"


# ---------------------------------------------------------------- data model

@dataclass
class Txn:
    amount: float
    category: str
    date: Date
    merchant: str = ""
    tags: tuple = ()          # e.g. ("loblaw-banners",)
    units: Optional[float] = None  # e.g. litres of fuel, when known
    currency: str = HOME_CURRENCY  # T-023: ISO code of the purchase; non-CAD pays the FX fee


@dataclass
class CardEval:
    card_id: str
    value: float            # dollars back on this txn
    effective_pct: float    # value / amount * 100
    breakdown: list = field(default_factory=list)  # [(rate_pct, dollars_at_rate)]
    fx_fee: float = 0.0           # T-023: dollars of foreign-transaction fee netted from value
    fx_fee_pct: float = 0.0       # the fee rate used (card's, or DEFAULT_FX_FEE_PCT)
    fx_fee_assumed: bool = False  # True when the card has no sourced fx_fee_pct
    interest_cost: float = 0.0    # T-027: dollars of interest netted (card carries a balance)
    apr_pct: float = 0.0          # the purchase APR used (card's, or DEFAULT_PURCHASE_APR_PCT)
    apr_assumed: bool = False     # True when the card has no sourced purchase_apr_pct
    carrying_balance: bool = False

    def __repr__(self):  # pragma: no cover
        return f"<{self.card_id}: ${self.value:.2f} ({self.effective_pct:.2f}%)>"


# ---------------------------------------------------------------- helpers

def _iso(d) -> Optional[Date]:
    if d is None or d == "":
        return None
    if isinstance(d, Date):
        return d
    return Date.fromisoformat(str(d))


def is_foreign(txn: "Txn") -> bool:
    return bool(txn.currency) and txn.currency.upper() != HOME_CURRENCY


def fx_fee_pct_of(card: dict) -> tuple[float, bool]:
    """(fee %, assumed?) — the card's sourced fx_fee_pct, else DEFAULT_FX_FEE_PCT."""
    fee = card.get("fx_fee_pct")
    if isinstance(fee, (int, float)) and not isinstance(fee, bool):
        return float(fee), False
    return DEFAULT_FX_FEE_PCT, True


def purchase_apr_of(card: dict) -> tuple[float, bool]:
    """(APR %, assumed?) — the card's sourced purchase_apr_pct, else DEFAULT_PURCHASE_APR_PCT."""
    apr = card.get("purchase_apr_pct")
    if isinstance(apr, (int, float)) and not isinstance(apr, bool):
        return float(apr), False
    return DEFAULT_PURCHASE_APR_PCT, True


def annual_fee_on(card: dict, on: Optional[Date] = None) -> float:
    """Annual fee in force on a date: fee_schedule entries (latest `from` ≤ date)
    override `annual_fee`; monthly-billed cards fall back to 12 × monthly_fee."""
    on = on or Date.today()
    fee = card.get("annual_fee")
    if fee is None and card.get("fee_billing") == "monthly" and card.get("monthly_fee") is not None:
        fee = 12 * float(card["monthly_fee"])
    fee = float(fee or 0.0)
    for entry in sorted(card.get("fee_schedule", []), key=lambda e: _iso(e["from"])):
        if _iso(entry["from"]) <= on:
            fee = float(entry["annual_fee"])
    return fee


def materialize_chooser(card: dict, choices: Optional[Iterable[str]] = None,
                        attributes: Optional[set] = None) -> list[dict]:
    """Expand a chooser card's picked categories into plain earn_rules."""
    ch = card.get("chooser")
    if not ch:
        return []
    attributes = attributes or set()
    count = int(ch.get("count", 1))
    bonus = ch.get("bonus_choice")
    if bonus and set(bonus.get("requires", [])) <= attributes:
        count = int(bonus.get("count", count))
    options = list(ch.get("options", []))
    picked = [c for c in (choices or ch.get("default_choices") or options) if c in options][:count]
    rule_tpl = {k: v for k, v in ch.items()
                if k not in ("count", "options", "bonus_choice", "default_choices")}
    rules = []
    for cat in picked:
        r = dict(rule_tpl)
        r["category"] = cat
        r["chosen"] = True
        rules.append(r)
    return rules


class Wallet:
    """Holds card definitions + mutable cap-usage state."""

    def __init__(self, cards: list[dict], point_value_overrides: Optional[dict] = None,
                 attributes: Optional[Iterable[str]] = None, choices: Optional[dict] = None,
                 balances: Optional[Iterable[str]] = None,
                 balance_days: float = DEFAULT_BALANCE_DAYS):
        self.cards = {}
        # T-027: ids of the cards the user is carrying a balance on.
        self.balances = set(balances or ())
        self.balance_days = float(balance_days)
        self.attributes = set(attributes or ())
        choices = choices or {}
        for c in cards:
            card = dict(c)
            if card.get("chooser"):
                card["earn_rules"] = (
                    [r for r in card.get("earn_rules", []) if not r.get("chosen")]
                    + materialize_chooser(card, choices.get(card["id"]), self.attributes))
            self.cards[card["id"]] = card
        self.point_overrides = point_value_overrides or {}
        # usage[(card_id, pool_key, period_key)] = dollars spent at bonus rate
        # usage[(card_id, TOTAL_POOL, period_key)] = total dollars spent (thresholds)
        self.usage: dict[tuple, float] = {}

    # -- helpers -----------------------------------------------------------

    def _point_value(self, card: dict) -> float:
        """Multiplier turning a rule rate into % back: 1.0 for cashback
        (rate is already a %), cents-per-point for points (pts/$ × ¢/pt = % back)."""
        if card.get("unit", "cashback") == "cashback":
            return 1.0
        return float(self.point_overrides.get(card["id"], card.get("point_value_cents", 1.0)))

    def _effective_pct(self, card: dict, rate: float) -> float:
        """Convert a rule 'rate' into % back."""
        return rate * self._point_value(card)

    @staticmethod
    def _period_key(cap: dict, d: Date) -> str:
        return f"{d.year}" if cap.get("period") == "year" else f"{d.year}-{d.month:02d}"

    @staticmethod
    def _pool_key(rule: dict, rule_idx: int) -> str:
        cap = rule.get("cap") or {}
        return cap.get("shared_pool") or f"rule{rule_idx}"

    def _rule_applies(self, rule: dict, txn: Txn) -> bool:
        cat = rule.get("category")
        if cat != WILDCARD and cat != txn.category:
            return False
        months = rule.get("months")
        if months and txn.date.month not in months:
            return False
        scope = rule.get("merchant_scope")
        if scope and not any(t in scope for t in txn.tags):
            return False
        ef, et = _iso(rule.get("effective_from")), _iso(rule.get("effective_to"))
        if ef and txn.date < ef:
            return False
        if et and txn.date >= et:
            return False
        req = rule.get("requires")
        if req and not set(req) <= self.attributes:
            return False
        return True

    def _rule_rate(self, rule: dict, txn: Txn) -> float:
        """Rule rate in rate-units (pts/$ or %), converting per-unit earns."""
        pu = rule.get("per_unit")
        if not pu:
            return float(rule["rate"])
        units = txn.units
        if units is None:
            price = float(pu.get("assumed_unit_price") or 0.0)
            units = txn.amount / price if price > 0 else 0.0
        if txn.amount <= 0:
            return 0.0
        return float(pu["points"]) * units / txn.amount

    def _threshold_room(self, card: dict, txn: Txn) -> Optional[float]:
        th = card.get("bonus_threshold")
        if not th:
            return None
        key = (card["id"], TOTAL_POOL, self._period_key(th, txn.date))
        return max(0.0, float(th["amount"]) - self.usage.get(key, 0.0))

    def _base_pct(self, card: dict, on: Date) -> float:
        base = float(card.get("base_rate", 0.0))
        for entry in sorted(card.get("base_rate_schedule", []), key=lambda e: _iso(e["from"])):
            if _iso(entry["from"]) <= on:
                base = float(entry["base_rate"])
        return self._effective_pct(card, base)

    # -- core --------------------------------------------------------------

    def _best_rule(self, card: dict, txn: Txn, base_pct: float):
        best_rule, best_idx, best_pct = None, None, base_pct
        for i, rule in enumerate(card.get("earn_rules", [])):
            if not self._rule_applies(rule, txn):
                continue
            pct = self._effective_pct(card, self._rule_rate(rule, txn))
            if pct > best_pct:
                best_rule, best_idx, best_pct = rule, i, pct
        return best_rule, best_idx, best_pct

    def evaluate(self, card_id: str, txn: Txn) -> CardEval:
        ev = self._earn(card_id, txn)
        if is_foreign(txn):
            pct, assumed = fx_fee_pct_of(self.cards[card_id])
            ev.fx_fee = txn.amount * pct / 100.0
            ev.fx_fee_pct, ev.fx_fee_assumed = pct, assumed
            ev.value -= ev.fx_fee
            ev.effective_pct = ev.value / txn.amount * 100.0 if txn.amount else 0.0
        if card_id in self.balances:
            apr, assumed = purchase_apr_of(self.cards[card_id])
            ev.carrying_balance = True
            ev.apr_pct, ev.apr_assumed = apr, assumed
            ev.interest_cost = txn.amount * apr / 100.0 * self.balance_days / 365.0
            ev.value -= ev.interest_cost
            ev.effective_pct = ev.value / txn.amount * 100.0 if txn.amount else 0.0
        return ev

    def _earn(self, card_id: str, txn: Txn) -> CardEval:
        """Rewards earned on the purchase, before any foreign-transaction fee."""
        card = self.cards[card_id]
        base_pct = self._base_pct(card, txn.date)
        best_rule, best_idx, best_pct = self._best_rule(card, txn, base_pct)

        if best_rule is None:
            v = txn.amount * base_pct / 100.0
            return CardEval(card_id, v, base_pct, [(base_pct, txn.amount)])

        room = txn.amount
        cap = best_rule.get("cap")
        if cap:
            key = (card_id, self._pool_key(best_rule, best_idx), self._period_key(cap, txn.date))
            room = min(room, max(0.0, float(cap["amount"]) - self.usage.get(key, 0.0)))
        th_room = self._threshold_room(card, txn)
        # Spend past the cap but still under the card's bonus threshold earns the cap's
        # then_rate when one is set (e.g. 5x -> 2x after the cap); past the threshold, base.
        then_limit = txn.amount if th_room is None else min(txn.amount, th_room)
        if th_room is not None:
            room = min(room, th_room)

        at_bonus = min(txn.amount, room)
        then_pct = None
        at_then = 0.0
        if cap and cap.get("then_rate") is not None:
            then_pct = self._effective_pct(card, float(cap["then_rate"]))
            at_then = max(0.0, then_limit - at_bonus)
        at_base = txn.amount - at_bonus - at_then
        v = (at_bonus * best_pct + at_then * (then_pct or 0.0) + at_base * base_pct) / 100.0
        breakdown = ([(best_pct, at_bonus)] if at_bonus else [])
        if at_then and then_pct is not None:
            breakdown.append((then_pct, at_then))
        if at_base:
            breakdown.append((base_pct, at_base))
        return CardEval(card_id, v, v / txn.amount * 100.0 if txn.amount else 0.0, breakdown)

    def rank(self, txn: Txn) -> list[CardEval]:
        evals = [self.evaluate(cid, txn) for cid in self.cards]
        if evals and all(e.carrying_balance for e in evals):
            # T-027: every card carries a balance — the lowest interest rate wins.
            return sorted(evals, key=lambda e: (e.apr_pct, -e.value,
                                                annual_fee_on(self.cards[e.card_id], txn.date)))
        return sorted(evals, key=lambda e: (-e.value, annual_fee_on(self.cards[e.card_id], txn.date)))

    def apply(self, card_id: str, txn: Txn) -> CardEval:
        """Record the purchase on a card (consumes cap/threshold room). Returns the eval."""
        ev = self.evaluate(card_id, txn)
        card = self.cards[card_id]
        base_pct = self._base_pct(card, txn.date)
        best_rule, best_idx, best_pct = self._best_rule(card, txn, base_pct)
        if best_rule is not None and best_rule.get("cap"):
            bonus_portion = sum(d for p, d in ev.breakdown if abs(p - best_pct) < 1e-9)
            if bonus_portion > 0:
                key = (card_id, self._pool_key(best_rule, best_idx),
                       self._period_key(best_rule["cap"], txn.date))
                self.usage[key] = self.usage.get(key, 0.0) + bonus_portion
        th = card.get("bonus_threshold")
        if th:
            key = (card_id, TOTAL_POOL, self._period_key(th, txn.date))
            self.usage[key] = self.usage.get(key, 0.0) + txn.amount
        return ev

    def best(self, txn: Txn) -> CardEval:
        return self.rank(txn)[0]


# ---------------------------------------------------------------- loading

def load_cards(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    return doc["cards"] if isinstance(doc, dict) else doc
