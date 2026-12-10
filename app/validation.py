"""Request validation (Problem Statement §7, §8.4)."""
from __future__ import annotations

import re
from datetime import date, datetime

from .engine import is_int
from .keywords import EVENT_TYPES

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _missing():
    return ApiError(400, "MISSING_FIELD")


def _invalid():
    return ApiError(400, "INVALID_FIELD")


def valid_ts(v) -> bool:
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def _req(obj: dict, key: str):
    if key not in obj or obj[key] is None:
        raise _missing()
    return obj[key]


def _str(obj, key):
    v = _req(obj, key)
    if not isinstance(v, str):
        raise _invalid()
    return v


def _int(obj, key, minimum=None):
    v = _req(obj, key)
    if not is_int(v):
        raise _invalid()
    if minimum is not None and v < minimum:
        raise _invalid()
    return v


def _bool(obj, key):
    v = _req(obj, key)
    if not isinstance(v, bool):
        raise _invalid()
    return v


def _enum(obj, key, allowed):
    v = _req(obj, key)
    if not isinstance(v, str) or v not in allowed:
        raise _invalid()
    return v


def _obj(obj, key):
    v = _req(obj, key)
    if not isinstance(v, dict):
        raise _invalid()
    return v


def _ts(obj, key):
    v = _req(obj, key)
    if not valid_ts(v):
        raise _invalid()
    return v


def _customer(ev):
    c = _obj(ev, "customer")
    _str(c, "id")
    _enum(c, "segment", SEGMENTS)
    _enum(c, "age_band", AGE_BANDS)
    _int(c, "account_age_days", 0)
    _int(c, "last_active_days", 0)
    _int(c, "avg_monthly_out", 0)
    _str(c, "home_geo")


def _memo(ev):
    if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
        raise _invalid()


def _money(ev):
    _customer(ev)
    _str(ev, "account_id")
    _int(ev, "amount", 1)


def _rules(v):
    if not isinstance(v, dict):
        raise _invalid()
    rules = v.get("rules")
    if rules is not None and not isinstance(rules, list):
        raise _invalid()


def validate_envelope(ev) -> None:
    """Checks common to every event. Raises ApiError."""
    if not isinstance(ev, dict):
        raise ApiError(400, "MALFORMED_JSON")
    # presence first
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        if k not in ev or ev[k] is None:
            raise _missing()
    t = ev["type"]
    if not isinstance(t, str) or t not in EVENT_TYPES:
        raise ApiError(400, "UNKNOWN_TYPE")
    if not isinstance(ev["session_id"], str) or ev["session_id"] == "":
        raise _invalid()
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        raise _invalid()
    if not valid_ts(ev["ts"]) or not valid_ts(ev["received_at"]):
        raise _invalid()
    if datetime.fromisoformat(ev["received_at"]) < datetime.fromisoformat(ev["ts"]):
        raise _invalid()


def validate_body(ev) -> None:
    """Type-specific required fields. Raises ApiError."""
    t = ev["type"]
    if t == "SESSION_START":
        cfg = _obj(ev, "config")
        _ts(cfg, "night_start")
        _ts(cfg, "night_end")
        _int(cfg, "hold_capacity_per_hour", 0)
        _int(cfg, "gap_timeout_ms", 0)
        accts = _req(cfg, "accounts")
        if not isinstance(accts, list):
            raise _invalid()
        for a in accts:
            if not isinstance(a, dict):
                raise _invalid()
            _str(a, "account_id")
            _str(a, "customer_id")
            _int(a, "balance")
        _rules(_req(cfg, "rules"))
        if ev["seq"] != 1:
            raise _invalid()
    elif t == "RULES_UPDATE":
        _rules(_req(ev, "rules"))
    elif t == "SESSION_END":
        pass
    elif t == "ANALYST_VERDICT":
        _int(ev, "ref_seq", 1)
        _enum(ev, "verdict", VERDICTS)
    elif t == "SIM_SWAP":
        _customer(ev)
    elif t == "BENEFICIARY_ADD":
        _customer(ev)
        b = _obj(ev, "beneficiary")
        _str(b, "account_id")
        _str(b, "bank")
        _str(b, "name")
    elif t == "DEVICE_CHANGE":
        _customer(ev)
        _str(ev, "old_device_id")
        _str(ev, "new_device_id")
    elif t == "LOGIN":
        _customer(ev)
        _str(ev, "device_id")
        _str(ev, "geo")
        _bool(ev, "success")
    elif t == "PASSWORD_RESET":
        _customer(ev)
        _str(ev, "device_id")
        _str(ev, "method")
    elif t == "BILL_PAY":
        _money(ev)
        _str(ev, "biller_category")
    elif t == "CARD_TXN":
        _money(ev)
        _str(ev, "card_id")
        m = _obj(ev, "merchant")
        _str(m, "id")
        _str(m, "category")
        _str(m, "country")
        _enum(ev, "entry_mode", ENTRY_MODES)
    elif t == "MFS_CASHOUT":
        _money(ev)
        _str(ev, "agent_id")
        _str(ev, "geo")
        _memo(ev)
    elif t == "REMITTANCE_IN":
        _money(ev)
        _str(ev, "source_country")
    elif t == "SALARY_CREDIT":
        _money(ev)
        _str(ev, "source")
    elif t == "TRANSFER":
        _money(ev)
        _enum(ev, "rail", RAILS)
        _str(ev, "device_id")
        _str(ev, "geo")
        cp = _obj(ev, "counterparty")
        _str(cp, "account_id")
        _str(cp, "bank")
        _str(cp, "name")
        if "first_seen" not in cp:
            raise _missing()
        fs = cp["first_seen"]
        if fs is not None:
            if not isinstance(fs, str) or not DATE_RE.match(fs):
                raise _invalid()
            try:
                date.fromisoformat(fs)
            except ValueError:
                raise _invalid()
        _memo(ev)
