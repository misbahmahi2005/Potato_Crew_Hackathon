"""Deterministic English -> rule parser.

A fallback for when the LLM compiler is unavailable, and a cross-check when it is.
It relies on the desk's published conventions (Rule Language §1.7): fixed outcome words,
fixed boundary words, quoted open values, explicit grouping words.
"""
from __future__ import annotations

import re

from .keywords import FEATURES


class ParseError(Exception):
    pass


REASON_PHRASES = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

NUM = r"(-?\d+)"
WORDNUM = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

# --------------------------------------------------------------------------- outcome

_OUTCOME_PIECES = [
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?(?:we\s+(?:should|must)\s+|you\s+should\s+)?(?:approve|hold|decline)\s+(?:it|the\s+\w+|this(?:\s+\w+)?)(?:\s+for\s+(?:the\s+)?analysts?(?:'s?)?(?:\s+review)?)?(?:\s+(?:as\s+(?:an?\s+)?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)|with\s+no\s+fraud\s+reason))?",
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?(?:it\s+(?:should|must)\s+be\s+|it\s+is\s+)(?:approved|held|declined)(?:\s+for\s+(?:the\s+)?analysts?)?(?:\s+(?:as\s+(?:an?\s+)?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)|with\s+no\s+fraud\s+reason))?",
    r"(?:,\s*)?(?:and\s+)?(?:also\s+)?freeze\s+the\s+account",
    r"(?:,\s*)?(?:and\s+)?(?:once\s+(?:that|this|it)\s+matches,?\s*)?(?:do\s*n[o']t|do\s+not)\s+check\s+any\s+further\s+rules",
    r"(?:,\s*)?(?:and\s+)?(?:then\s+)?keep\s+checking\s+the\s+rest",
    r"(?:,\s*)?(?:and\s+)?(?:as\s+(?:an?\s+)?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)|with\s+no\s+fraud\s+reason)",
]


def _outcome(text: str):
    low = text.lower()
    m = re.search(r"\b(approv|hold|held|declin)", low)
    if not m:
        raise ParseError("no decision")
    stem = m.group(1)
    decision = {"approv": "APPROVE", "hold": "HOLD", "held": "HOLD", "declin": "DECLINE"}[stem]
    reason = None
    for p, code in REASON_PHRASES:
        if p in low:
            reason = code
            break
    if reason is None:
        raise ParseError("no reason")
    freeze = "freeze the account" in low or "freezes the account" in low
    if re.search(r"(do\s*n[o']t|do\s+not)\s+check\s+any\s+further", low):
        stop = True
    elif "keep checking the rest" in low:
        stop = False
    else:
        raise ParseError("no stop flag")
    return decision, reason, freeze and decision == "DECLINE", stop


def _strip_outcome(text: str) -> str:
    s = text
    for p in _OUTCOME_PIECES:
        s = re.sub(p, " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# --------------------------------------------------------------------------- tokens

def _protect(text: str):
    quotes = []

    def q(m):
        quotes.append(m.group(1))
        return f" QQ{len(quotes) - 1}QQ "
    text = text.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    text = re.sub(r'"([^"]*)"', q, text)
    # parentheticals (e.g. the four kinds of outgoing payments) never carry grouping
    text = re.sub(r"\(([^()]*)\)", lambda m: " " + re.sub(r"[,;]|\b(or|and)\b", " ", m.group(1)) + " ", text)
    # boundary phrases contain "or" / "and": glue them so they never split groups
    text = re.sub(r"\bor\s+more\b", "ORMORE", text, flags=re.I)
    text = re.sub(r"\bor\s+less\b", "ORLESS", text, flags=re.I)
    text = re.sub(r"\bmissing\s+or\s+null\b", "MISSINGORNULL", text, flags=re.I)
    text = re.sub(r"\bboth\s+ends\b", "BOTHENDS", text, flags=re.I)
    text = re.sub(r"\bcity\s+or\s+district\b", "city_or_district", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip(), quotes


def _clean(s: str) -> str:
    s = s.strip().strip(",;.:").strip()
    s = re.sub(r"^(?:and|then|also|if|when|whenever|where|that|on top of (?:both|all) of (?:those|these|that),?|on top of that,?)\s+", "", s, flags=re.I)
    s = re.sub(r"\s+(?:and|then)$", "", s, flags=re.I)
    return s.strip().strip(",;.:").strip()


def _split_top(s: str, word: str, commas: bool = False):
    """Split on top-level ' and ' / ' or ' (respecting either/both nesting)."""
    tokens = re.split(r"(\s+|,|;|:)", s)
    parts, cur, depth_either, depth_both = [], [], 0, 0
    pending = []  # stack of 'or'/'and' expected by either/both
    for tok in tokens:
        lw = tok.lower()
        if lw == "either":
            pending.append("or")
        elif lw == "both":
            pending.append("and")
        if commas and tok in (",", ";") and not pending:
            parts.append("".join(cur))
            cur = []
            continue
        if lw in ("and", "or") and pending and pending[-1] == lw:
            pending.pop()  # the "or" of an "either", the "and" of a "both"
            cur.append(tok)
            continue
        if lw == word and not pending:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(tok)
    parts.append("".join(cur))
    return [p for p in (_clean(x) for x in parts) if p]


def _list_items(s: str):
    items = re.split(r";|,\s*(?:and|or)\s+|,\s+|\s+and\s+(?=[a-z])", s)
    return [c for c in (_clean(i) for i in items) if c]


# --------------------------------------------------------------------------- conditions

def _cond(s: str, quotes):
    s = _clean(s)
    if not s:
        raise ParseError("empty condition")
    low = s.lower()

    if re.match(r"^(?:all|any(?: one)?) of an empty list of conditions", low):
        return {"all": []} if low.startswith("all") else {"any": []}

    m = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.*)$", s, flags=re.I)
    if m:
        return {"not": _cond(m.group(1), quotes)}

    m = re.match(r"^(?:(all|any(?:\s+one)?)\s+of\s+(?:these|the\s+following)(?:\s+\w+){0,3}|(\w+)\s+things(?:\s+(?:come\s+together|are\s+true|hold|all\s+hold))?)\s*:\s*(.*)$", s, flags=re.I)
    if m:
        kind = "any" if (m.group(1) or "").lower().startswith("any") else "all"
        body = m.group(3)
        items = [x for x in re.split(r";\s*", body) if x.strip()] if ";" in body else None
        if not items:
            items = _split_top(body, "and" if kind == "all" else "or", commas=True)
            if len(items) == 1:
                items = _list_items(body)
        return {kind: [_cond(i, quotes) for i in items]}

    parts = _split_top(s, "and")
    if len(parts) > 1:
        return {"all": [_cond(p, quotes) for p in parts]}
    parts = _split_top(s, "or")
    if len(parts) > 1:
        return {"any": [_cond(p, quotes) for p in parts]}

    m = re.match(r"^both\s+(.*)$", s, flags=re.I)
    if m:
        inner = _split_inner(m.group(1), "and")
        return {"all": [_cond(p, quotes) for p in inner]}
    m = re.match(r"^either\s+(.*)$", s, flags=re.I)
    if m:
        inner = _split_inner(m.group(1), "or")
        return {"any": [_cond(p, quotes) for p in inner]}
    return _leaf(s, quotes)


def _split_inner(s, word):
    tokens = re.split(r"(\s+|,)", s)
    pending, cur, parts = [], [], []
    for tok in tokens:
        lw = tok.lower()
        if lw == "either":
            pending.append("or")
        elif lw == "both":
            pending.append("and")
        if lw == word and not pending:
            parts.append("".join(cur))
            cur = []
            continue
        if lw == word and pending and pending[-1] == word:
            pending.pop()
        cur.append(tok)
    parts.append("".join(cur))
    parts = [p for p in (_clean(x) for x in parts) if p]
    if len(parts) < 2:
        raise ParseError("bad either/both")
    return parts


# --------------------------------------------------------------------------- leaves

SEGMENT_WORDS = [("expat famil", "EXPAT_FAMILY"), ("elderly", "ELDERLY"), ("student", "STUDENT"),
                 ("salaried", "SALARIED"), ("business", "BUSINESS"), ("general", "GENERAL")]
EVENT_TYPE_WORDS = [("mfs cash-out", "MFS_CASHOUT"), ("mfs cash out", "MFS_CASHOUT"), ("cash-out", "MFS_CASHOUT"),
                    ("card payment", "CARD_TXN"), ("bill payment", "BILL_PAY"), ("transfer", "TRANSFER"),
                    ("salary credit", "SALARY_CREDIT"), ("incoming remittance", "REMITTANCE_IN"),
                    ("password reset", "PASSWORD_RESET"), ("sim swap", "SIM_SWAP"), ("device change", "DEVICE_CHANGE"),
                    ("beneficiary add", "BENEFICIARY_ADD"), ("analyst verdict", "ANALYST_VERDICT"), ("login", "LOGIN")]


def _window(low):
    m = re.search(r"(?:in|within|during|over)\s+the\s+(?:last\s+|past\s+)?(\d+)\s+minutes?", low) or re.search(r"(\d+)\s+minutes?\s+before", low)
    return int(m.group(1)) if m else None


def _feature(low: str):
    """Return feature keyword (or undefined.*) for a history phrase, else None."""
    w = _window(low)
    excl = bool(re.search(r"(not|without)\s+(counting|including)\s+(this|the current)|excluding\s+(this|the current)|this one (does not|doesn't) count|not this one", low))
    inc = not excl and bool(re.search(r"(including|counting|plus)\s+(this|the current)|this one (also |too )?counts?|as well as this one|this one included|this one too", low))
    same_device = "same device" in low or "this device" in low or "that device" in low
    outgoing = "outgoing payment" in low or ("transfers, mfs cash-outs, card payments" in low)

    def feat(name):
        return name if name in FEATURES else "undefined." + name.split(".", 1)[-1]

    # minutes since ...
    if re.search(r"minutes?\s+ago|minutes?\s+since|minutes?\s+have\s+passed|minutes?\s+passed|how\s+long\s+ago", low) and w is None:
        if "sim" in low:
            return "f.mins_since_sim_swap"
        if "password" in low or "reset" in low:
            return "f.mins_since_reset"
        if "device" in low and "chang" in low:
            return "f.mins_since_device_change"
        if "beneficiar" in low or "saved" in low:
            return "counterparty.mins_since_beneficiary_add"
        if "log" in low and ("fail" in low):
            return "f.mins_since_fail"
        if "log" in low:
            return "f.mins_since_login"
        if outgoing:
            return "f.mins_since_out"
    if w is None:
        if "memo" in low and re.search(r"(latest|last|previous|most recent|earlier)", low):
            return "f.last_out_memo" if ("cash-out" in low or "cash out" in low) else "f.last_memo"
        if re.search(r"(latest|last|previous|most recent)", low) and "reset" in low and "method" in low or ("way" in low and "reset" in low and re.search(r"(latest|last|previous)", low)):
            return "f.last_reset_method"
        if re.search(r"(latest|last|previous|most recent)", low) and "device change" in low and "new device" in low:
            return "f.new_device"
        return None

    largest = re.search(r"largest|biggest|highest|maximum|max\b", low)
    total = re.search(r"\b(sum|total|add up|added up|combined)\b", low)
    if "log" in low and "fail" in low:
        if same_device:
            return feat(f"f.dev_fail_{w}m")
        return "f.failed_25m" if w == 25 else feat(f"f.failed_logins_{w}m")
    if "different device" in low:
        return feat(f"f.devices_{w}m")
    if "different customer" in low or "different people" in low:
        return feat(f"f.dev_people_{w}m")
    if same_device and ("10000" in low):
        return feat(f"f.dev_big_{w}m")
    if "agent" in low:
        return feat(f"f.agents_{w}m")
    if "card payment" in low and not outgoing:
        if largest:
            return feat(f"f.card_max_{w}m")
        if re.search(r"100 or less|at most 100|no more than 100|100 taka or less", low.replace("ORLESS".lower(), "or less")):
            return feat(f"f.small_card_{w}m")
        return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(w, f"undefined.card_count_{w}m")
    if ("cash-out" in low or "cash out" in low) and not outgoing:
        if largest:
            return feat(f"f.cash_max_{w}m")
        if "customer" in low and "account" not in low:
            return feat(f"f.cash_count_{w}m")
        return feat(f"f.cashouts_{w}m")
    if "bill payment" in low and not outgoing:
        return feat(f"f.bills_{w}m")
    if ("sending account" in low or "different account" in low or "different sender" in low or "different payer" in low):
        if w == 30:
            return "f.cp_senders_30m" if inc else "undefined.cp_senders_30m_excl"
        if w == 15:
            return "f.senders_15m" if inc else "undefined.senders_15m_excl"
        if w == 60:
            return "f.senders_to_cp_60m" if inc else "f.payers_60m"
        return f"undefined.senders_{w}m"
    if "login" in low and total:
        return feat(f"f.cust_amt_{w}m")
    if outgoing:
        if total:
            if "never paid" in low or "new payee" in low:
                return feat(f"f.out_new_sum_{w}m")
            if inc:
                return feat(f"f.out_sum_{w}m_inc")
            return feat(f"f.out_sum_{w}m")
        return "f.out_cnt_60m" if w == 60 else feat(f"f.out_count_{w}m")
    if "transfer" in low:
        if largest:
            return feat(f"f.tr_max_{w}m")
        if total and ("never paid" in low or "new payee" in low or "not paid" in low):
            return feat(f"f.out_new_sum_{w}m")
    return f"undefined.window_{w}m"


def _fact(low: str):
    f = _feature(low)
    if f:
        return f
    if "confirmed" in low and "fraud" in low:
        return "counterparty.confirmed_fraud"
    if "first paid" in low and "days" in low:
        return "counterparty.first_seen_days"
    if "never paid" in low or "new payee" in low or "not paid before" in low or re.search(r"payee\b.*\b(is|was)\s+new\b|\bnew to (them|the customer|this customer)", low):
        return "counterparty.is_new"
    if "percent" in low or "%" in low or "percentage" in low:
        return "txn.amount_pct_of_monthly_avg"
    if "average monthly" in low or "monthly average" in low:
        return "event.customer.avg_monthly_out"
    if "balance" in low or "still spend" in low or "available" in low:
        return "account.balance"
    if "hour" in low:
        return "txn.hour"
    if ("usual" in low or "home" in low) and re.search(r"\b(made|happened|place|where)\b", low) and not re.search(r"qq\d+qq", low):
        return "txn.geo_is_home"
    if "age band" in low or re.search(r"\baged\b", low):
        return "event.customer.age_band"
    if "account was opened" in low or "account age" in low or "opened" in low:
        return "event.customer.account_age_days"
    if "last active" in low or "inactive" in low or "last activity" in low:
        return "event.customer.last_active_days"
    if "segment" in low or any(w in low for w, _ in SEGMENT_WORDS) and "customer" in low:
        return "event.customer.segment"
    if "memo" in low:
        return "event.memo"
    if "merchant" in low:
        if "countr" in low:
            return "event.merchant.country"
        if "categor" in low or "sells" in low or "kind" in low:
            return "event.merchant.category"
        return "event.merchant.id"
    if "online" in low or "point of sale" in low or "entry mode" in low or "how the card was used" in low:
        return "event.entry_mode"
    if "bill" in low:
        return "event.biller_category"
    if "remittance" in low and ("from" in low or "countr" in low):
        return "event.source_country"
    if "salary" in low and ("paid" in low or "source" in low or "employer" in low):
        return "event.source"
    if "payee" in low or "counterparty" in low or "recipient" in low:
        if "bank" in low:
            return "event.counterparty.bank"
        if "name" in low:
            return "event.counterparty.name"
        if "first" in low:
            return "event.counterparty.first_seen"
        return "event.counterparty.account_id"
    if "beneficiary" in low:
        if "bank" in low:
            return "event.beneficiary.bank"
        if "name" in low:
            return "event.beneficiary.name"
        return "event.beneficiary.account_id"
    if "rail" in low or re.search(r"\b(sent|made|goes|going)\s+(by|over|via|through)\b", low) or re.search(r"\b(npsb|beftn|rtgs|internal)\b", low):
        return "event.rail"
    if "agent" in low:
        return "event.agent_id"
    if "card" in low and ("id" in low or "which card" in low):
        return "event.card_id"
    if "reset" in low and ("method" in low or "how" in low):
        return "event.method"
    if "new device" in low:
        return "event.new_device_id"
    if "old device" in low:
        return "event.old_device_id"
    if "device" in low:
        return "event.device_id"
    if "verdict" in low:
        return "event.verdict"
    if "log" in low and ("succe" in low or "worked" in low):
        return "event.success"
    if "usual city" in low or "home city" in low or "home district" in low:
        return "event.customer.home_geo"
    if re.search(r"\b(city|district|place|geo|where)\b", low):
        return "event.geo"
    if "customer id" in low or "customer is" in low and "QQ" in low:
        return "event.customer.id"
    if "amount" in low or "taka" in low:
        return "event.amount"
    if "type" in low or "kind of event" in low or re.search(r"\bit'?s\s+an?\s+|\bis\s+an?\s+", low):
        return "event.type"
    return "undefined." + re.sub(r"[^a-z0-9]+", "_", low).strip("_")[:60]


BOOL_FACTS = {"counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home", "event.success"}


def _enum_value(fact, low):
    if fact == "event.customer.segment":
        vals = [code for w, code in SEGMENT_WORDS if w in low]
        return vals
    if fact == "event.customer.age_band":
        m = re.search(r"aged\s+60\s+(?:ORMORE|or\s+(?:more|older|over))", low, flags=re.I)
        if m:
            return ["60+"]
        return [b for b in re.findall(r"\b(18-25|26-35|36-45|46-59|60\+)", low)]
    if fact == "event.rail":
        return [r.upper() for r in re.findall(r"\b(npsb|beftn|rtgs|internal)\b", low)]
    if fact == "event.entry_mode":
        out = []
        for m in re.finditer(r"online|point of sale|\bpos\b", low):
            out.append("ONLINE" if m.group(0) == "online" else "POS")
        return out
    if fact == "event.type":
        out = []
        for w, code in EVENT_TYPE_WORDS:
            if w in low and code not in out:
                out.append(code)
        return out
    if fact == "event.verdict":
        return [v.upper() for v in re.findall(r"\b(fraud|legit)\b", low)]
    return []


def _leaf(s: str, quotes):
    low = s.lower()
    qs = [int(m) for m in re.findall(r"QQ(\d+)QQ", s)]
    qvals = [quotes[i] for i in qs]

    # explicitly typed values
    typed = None
    m = re.search(r"the\s+number\s+" + NUM, low)
    if m:
        typed = int(m.group(1))
    m2 = re.search(r"the\s+(?:string|text)\s+qq(\d+)qq", low)
    if m2:
        typed = quotes[int(m2.group(1))]

    # remove quoted placeholders before fact detection
    fact_text = re.sub(r"qq\d+qq", " ", low)
    fact = _fact(fact_text)

    if "missingornull" in low:
        return {"fact": fact, "op": "is_missing", "value": None}
    if "contains any of" in low or "contains one of" in low:
        return {"fact": fact, "op": "contains_any", "value": qvals}

    m = re.search(r"\bis\s+(?:not\s+)?(one|none)\s+of\b(.*)$", low)
    if m:
        op = "in" if m.group(1) == "one" else "not_in"
        rest = m.group(2)
        if "empty list" in rest:
            vals = []
        elif qvals:
            vals = qvals
        else:
            nums = re.findall(NUM + r"(?!\d)", re.sub(r"\d+\s+minutes?", "", rest))
            vals = [int(n) for n in nums] if nums and fact not in ("event.customer.age_band",) else _enum_value(fact, rest)
        return {"fact": fact, "op": op, "value": vals}

    neg = bool(re.search(r"is\s+not\s+equal\s+to|is\s+something\s+other\s+than|does\s+not\s+equal|isn't|is\s+not\b", low))

    # numeric comparisons
    tl = re.sub(r"(?:in|within|during|over)\s+the\s+(?:last\s+|past\s+)?\d+\s+minutes?", " ", low)
    tl = re.sub(r"\d+\s+minutes?\s+before", " ", tl)
    tl = tl.replace("10000 or more", "TENK") if fact == "f.dev_big_60m" else tl
    if fact == "f.small_card_10m":
        tl = re.sub(r"(at most|no more than)\s+100|100\s+(?:taka\s+)?orless", " ", tl)
    pats = [
        (r"(?:at\s+least|no\s+less\s+than)\s+" + NUM, "gte"),
        (NUM + r"\s+(?:\w+\s+){0,3}?ormore", "gte"),
        (r"no\s+more\s+than\s+" + NUM, "lte"),
        (NUM + r"\s+(?:\w+\s+){0,3}?orless", "lte"),
        (r"more\s+than\s+" + NUM, "gt"),
        (r"less\s+than\s+" + NUM, "lt"),
        (r"fewer\s+than\s+" + NUM, "lt"),
    ]
    if typed is None and fact == "event.customer.age_band":
        ev = _enum_value(fact, low)
        if ev:
            return {"fact": fact, "op": "neq" if neg else "eq", "value": ev[0]}
    if typed is None:
        for p, op in pats:
            m = re.search(p, tl, flags=re.I)
            if m:
                return {"fact": fact, "op": op, "value": int(m.group(1))}

    op = "neq" if neg else "eq"
    if typed is not None:
        return {"fact": fact, "op": op, "value": typed}
    if re.search(r"\btrue\b", low):
        return {"fact": fact, "op": op, "value": True}
    if re.search(r"\bfalse\b", low):
        return {"fact": fact, "op": op, "value": False}
    if re.search(r"\bnull\b", low):
        return {"fact": fact, "op": op, "value": None}
    if qvals:
        return {"fact": fact, "op": op, "value": qvals[0]}
    ev = _enum_value(fact, low)
    if ev:
        return {"fact": fact, "op": op, "value": ev[0]}
    if fact in BOOL_FACTS:
        negb = bool(re.search(r"\bnot\b|\bnever\b(?! paid)", low)) and fact != "counterparty.is_new"
        if fact == "event.success":
            negb = bool(re.search(r"fail|did\s+not|didn't|unsuccess", low))
        if fact == "txn.geo_is_home":
            negb = bool(re.search(r"\bnot\b|outside|away|other than|differ", low))
        return {"fact": fact, "op": "eq", "value": not negb}
    nums = re.findall(NUM, tl)
    if nums:
        return {"fact": fact, "op": op, "value": int(nums[-1])}
    raise ParseError("no value: " + s)


def parse_rule(text: str) -> dict:
    decision, reason, freeze, stop = _outcome(text)
    prot, quotes = _protect(text)
    cond_text = _strip_outcome(prot)
    cond_text = re.sub(r"^(?:if|when|whenever)\s+", "", cond_text, flags=re.I)
    cond_text = re.sub(r"\s+(?:when|if|whenever)\s+", " ", cond_text, flags=re.I)
    cond_text = re.sub(r"^\s*[,.;]\s*", "", cond_text)
    cond_text = re.sub(r"\s*\.\s*$", "", cond_text)
    cond_text = re.sub(r"\s*\.\s+", ", and ", cond_text)
    when = _cond(cond_text, quotes)
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}
