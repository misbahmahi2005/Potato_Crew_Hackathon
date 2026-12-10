"""Facts, features and rule evaluation (Rule Language §1.3–1.6)."""
from __future__ import annotations

import unicodedata
from datetime import date, datetime

from .keywords import BUILTIN_FACTS, EVENT_FIELDS, FEATURES, OUT_TYPES

MISSING = object()  # sentinel: fact absent / null / undefined


def get_path(obj, path: str):
    """Dotted-path lookup. Absent or null -> MISSING."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def typed_key(v):
    """'Values of different types differ' — key that keeps JSON type distinct."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("o", repr(v))


def same_value(a, b) -> bool:
    return typed_key(a) == typed_key(b)


def _passes_filter(ev, filt) -> bool:
    if not filt:
        return True
    path, op, val = filt
    v = get_path(ev, path)
    if op == "is_missing":
        return v is MISSING
    if v is MISSING:
        return False
    if op == "eq":
        return same_value(v, val)
    if op == "gte":
        return is_int(v) and v >= val
    if op == "lte":
        return is_int(v) and v <= val
    raise ValueError(op)


def compute_feature(name: str, event: dict, t: float, history: list):
    """history: list of (event, epoch_seconds) for every processed event, in seq order."""
    spec = FEATURES[name]
    key_val = get_path(event, spec["key"])
    if key_val is MISSING:
        return MISSING
    types = spec["types"]
    window = spec["window"]
    filt = spec.get("filt")
    field = spec.get("field")

    def qualifies(ev):
        if ev.get("type") not in types:
            return False
        kv = get_path(ev, spec["key"])
        if kv is MISSING or not same_value(kv, key_val):
            return False
        return _passes_filter(ev, filt)

    kind = spec["kind"]
    if kind in ("last", "mins_since"):
        for ev, et in reversed(history):
            if qualifies(ev):
                if kind == "mins_since":
                    return int((t - et) // 60)
                v = get_path(ev, field)
                return v
        return MISSING

    selected = []
    lo = t - window * 60
    for ev, et in history:
        if lo <= et <= t and qualifies(ev):
            selected.append(ev)
    if spec["inc"] and qualifies(event):
        selected.append(event)

    if kind == "count":
        return len(selected)
    if kind == "distinct":
        vals = set()
        for ev in selected:
            v = get_path(ev, field)
            if v is not MISSING:
                vals.add(typed_key(v))
        return len(vals)
    if kind == "sum":
        total = 0
        for ev in selected:
            v = get_path(ev, field)
            if is_int(v):
                total += v
        return total
    if kind == "max":
        best = MISSING
        for ev in selected:
            v = get_path(ev, field)
            if is_int(v) and (best is MISSING or v > best):
                best = v
        return best
    raise ValueError(kind)


class FactContext:
    """Lazily computes and caches the facts of one money-out event."""

    def __init__(self, event: dict, t: float, history: list, session):
        self.event = event
        self.t = t
        self.history = history
        self.session = session
        self.cache: dict = {}

    def get(self, name: str):
        if name not in self.cache:
            self.cache[name] = self._compute(name)
        return self.cache[name]

    def _compute(self, name: str):
        ev = self.event
        if name in EVENT_FIELDS:
            return get_path(ev, name[len("event."):])
        if name in FEATURES:
            return compute_feature(name, ev, self.t, self.history)
        if name not in BUILTIN_FACTS:
            return MISSING  # not in the keyword table
        etype = ev.get("type")
        is_out = etype in OUT_TYPES
        if name == "account.balance":
            return self.session.available(ev["account_id"]) if is_out else MISSING
        if name == "txn.hour":
            return parse_ts(ev["ts"]).hour if is_out else MISSING
        if name == "txn.geo_is_home":
            geo = get_path(ev, "geo")
            if not is_out or geo is MISSING:
                return MISSING
            home = get_path(ev, "customer.home_geo")
            return isinstance(geo, str) and isinstance(home, str) and geo == home
        if name == "txn.amount_pct_of_monthly_avg":
            if not is_out:
                return MISSING
            avg = ev["customer"]["avg_monthly_out"]
            return (ev["amount"] * 100) // max(1, avg)
        if etype != "TRANSFER":
            return MISSING
        cp = ev["counterparty"]
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if fs is None:
                return MISSING
            return (parse_ts(ev["ts"]).date() - date.fromisoformat(fs)).days
        if name == "counterparty.confirmed_fraud":
            return cp["account_id"] in self.session.fraud_payees
        if name == "counterparty.mins_since_beneficiary_add":
            cust = ev["customer"]["id"]
            for hev, ht in reversed(self.history):
                if (hev.get("type") == "BENEFICIARY_ADD"
                        and get_path(hev, "customer.id") == cust
                        and get_path(hev, "beneficiary.account_id") == cp["account_id"]):
                    return int((self.t - ht) // 60)
            return MISSING
        return MISSING


# ---------------------------------------------------------------- operators

def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact, op: str, value) -> bool:
    if op == "is_missing":
        return fact is MISSING
    if fact is MISSING:
        return False
    if op in ("eq", "neq"):
        if typed_key(fact)[0] != typed_key(value)[0] or isinstance(value, (list, dict)) or isinstance(fact, (list, dict)):
            return False
        return (fact == value) if op == "eq" else (fact != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_int(fact) or (isinstance(fact, float))) or not (is_int(value) or isinstance(value, float)):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        found = any(same_value(fact, el) for el in value if not isinstance(el, (list, dict)))
        return found if op == "in" else not found
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(el, str) and _norm(el) in f for el in value)
    return False


def eval_cond(cond, ctx: FactContext) -> bool:
    if "all" in cond:
        return all(eval_cond(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], ctx)
    return eval_leaf(ctx.get(cond["fact"]), cond["op"], cond.get("value"))


def cond_facts(cond, out: list):
    if "all" in cond:
        for c in cond["all"]:
            cond_facts(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            cond_facts(c, out)
    elif "not" in cond:
        cond_facts(cond["not"], out)
    elif cond.get("fact") not in out:
        out.append(cond["fact"])
    return out


def to_json(v):
    return None if v is MISSING else v
