"""End-to-end scenarios (in-process). Run: python tests/test_scenarios.py"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["NW_USE_LLM"] = "0"
import httpx  # noqa: E402

from app import compiler  # noqa: E402
from app.main import app  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        FAILS.append(name)


CUST = {"id": "C-1", "segment": "ELDERLY", "age_band": "60+", "account_age_days": 900,
        "last_active_days": 2, "avg_monthly_out": 10000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2", segment="STUDENT", age_band="18-25")

compiler._cache["T-HOLD"] = {"when": {"all": [{"fact": "event.amount", "op": "gte", "value": 5000},
                                              {"fact": "f.out_count_10m", "op": "gte", "value": 0}]},
                             "then": {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, "stop": False}
compiler._cache["T-FRAUDPAYEE"] = {"when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                                   "then": {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": True}, "stop": True}
compiler._cache["T-APPROVE-REASON"] = {"when": {"fact": "event.amount", "op": "gte", "value": 5000},
                                       "then": {"decision": "APPROVE", "reason": "DORMANT_REACTIVATION", "freeze": False}, "stop": False}
compiler._cache["T-DISABLED"] = {"when": {"fact": "f.card_30m", "op": "gte", "value": 0},
                                 "then": {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": False}, "stop": False}


def ev(sid, seq, typ, minute, **kw):
    ts = f"2026-12-10T23:{minute:02d}:00+06:00"
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts, "received_at": ts}
    e.update(kw)
    return e


def transfer(sid, seq, minute, amount, cp="X-9", rail="NPSB", acct="A-1", cust=CUST, first_seen=None):
    return ev(sid, seq, "TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}, memo=None)


async def main():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20) as c:
        async def post(e):
            r = await c.post("/decide", json=e)
            return r.status_code, r.json()

        sid = f"S-{time.time_ns()}"
        start = ev(sid, 1, "SESSION_START", 0, config={
            "night_start": "2026-12-10T23:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 1, "gap_timeout_ms": 300,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000},
                         {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}],
            "rules": {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
                      "rules": [{"id": "R2", "priority": 5, "enabled": True, "text": "T-FRAUDPAYEE"},
                                {"id": "R1", "priority": 10, "enabled": True, "text": "T-HOLD"},
                                {"id": "R3", "priority": 3, "enabled": True, "text": "T-APPROVE-REASON"},
                                {"id": "R0", "priority": 1, "enabled": False, "text": "T-DISABLED"}]}})

        # validation before session exists
        s, b = await post(ev("nope", 2, "SIM_SWAP", 1, customer=CUST))
        check("unknown session", (s, b) == (400, {"error": "UNKNOWN_SESSION"}), (s, b))
        r = await c.post("/decide", content=b"{bad json")
        check("malformed json", (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"}), r.text)
        r = await c.post("/decide", content=b"[1,2]")
        check("non-object json", r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}, r.text)

        s, b = await post(start)
        check("start ack", s == 200 and b["decision"] == "ACK", (s, b))
        s2, b2 = await post(start)
        check("start duplicate", (s2, b2) == (s, b), b2)

        s, b = await post(ev(sid, 2, "BOGUS", 1))
        check("unknown type", (s, b) == (400, {"error": "UNKNOWN_TYPE"}), (s, b))
        bad = transfer(sid, 2, 1, 100)
        del bad["rail"]
        s, b = await post(bad)
        check("missing field", (s, b) == (400, {"error": "MISSING_FIELD"}), (s, b))
        s, b = await post(transfer(sid, 2, 1, 0))
        check("non-positive amount", (s, b) == (400, {"error": "INVALID_FIELD"}), (s, b))
        s, b = await post(transfer(sid, 2, 1, 1.5))
        check("float amount", (s, b) == (400, {"error": "INVALID_FIELD"}), (s, b))
        s, b = await post(transfer(sid, 2, 1, 100, rail="SWIFT"))
        check("unknown rail", (s, b) == (400, {"error": "INVALID_FIELD"}), (s, b))
        bad = transfer(sid, 2, 1, 100)
        bad["ts"] = "2026-12-10 23:01:00"
        s, b = await post(bad)
        check("bad timestamp", (s, b) == (400, {"error": "INVALID_FIELD"}), (s, b))
        s, b = await post(transfer(sid, 2, 1, 100, acct="A-404"))
        check("unknown account", (s, b) == (400, {"error": "UNKNOWN_ACCOUNT"}), (s, b))
        s, b = await post(transfer(sid, 2, 1, 100, rail="INTERNAL", cp="A-404"))
        check("unknown internal cp", (s, b) == (400, {"error": "UNKNOWN_ACCOUNT"}), (s, b))

        # seq 2: approved internal transfer 1000 -> A-2 credited ; seq 3 arrives first (ooo)
        t3 = transfer(sid, 3, 3, 6000)            # HOLD (capacity 1 in hour 23)
        t2 = transfer(sid, 2, 2, 1000, rail="INTERNAL", cp="A-2")
        r3 = asyncio.create_task(post(t3))
        await asyncio.sleep(0.05)
        s2_, b2_ = await post(t2)
        s3_, b3_ = await r3
        check("ooo seq2 approve", b2_["decision"] == "APPROVE" and b2_["balance_after"] == 19000, b2_)
        check("ooo seq3 hold", b3_["decision"] == "HOLD" and b3_["balance_after"] == 13000
              and b3_["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"] and b3_["matched_rules"] == ["R3", "R1"], b3_)
        check("facts: disabled rule facts absent", "f.card_30m" not in b3_["facts"] and b3_["facts"].get("f.out_count_10m") == 1
              and b3_["facts"].get("counterparty.confirmed_fraud") is False, b3_["facts"])
        # duplicate of seq 3 returns the same, mismatch -> 409
        s, b = await post(t3)
        check("duplicate same answer", b == b3_, b)
        s, b = await post(transfer(sid, 3, 3, 6001))
        check("payload mismatch", (s, b) == (409, {"error": "PAYLOAD_MISMATCH"}), (s, b))

        # seq 4: second HOLD in same hour -> capacity exceeded -> APPROVE
        s, b = await post(transfer(sid, 4, 4, 5000))
        check("hold capacity exceeded", b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
              and b["matched_rules"] == ["R3", "R1"] and b["balance_after"] == 8000, b)
        # A-2 got the internal credit: 1000 + 1000
        s, b = await post(ev(sid, 5, "SALARY_CREDIT", 5, customer=CUST2, account_id="A-2", amount=500, source="X"))
        check("salary credit + internal credit", b["decision"] == "APPROVE" and b["balance_after"] == 2500, b)
        # seq 6: FRAUD verdict on held seq 3 -> release 6000, payee X-9 confirmed
        s, b = await post(ev(sid, 6, "ANALYST_VERDICT", 6, ref_seq=3, verdict="FRAUD"))
        check("verdict ack", b == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}, b)
        # seq 7 lost; seq 8 waits gap timeout then proceeds: transfer to X-9 -> decline + freeze
        t0 = time.monotonic()
        s, b = await post(transfer(sid, 8, 8, 100))
        waited = time.monotonic() - t0
        check("gap timeout waited", 0.25 < waited < 1.5, waited)
        check("confirmed fraud decline+freeze", b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
              and b["balance_after"] == 14000 and b["matched_rules"] == ["R2"], b)
        s, b = await post(transfer(sid, 7, 7, 100))
        check("late copy is stale", (s, b) == (409, {"error": "STALE_SEQ"}), (s, b))
        s, b = await post(transfer(sid, 9, 9, 100, cp="X-1"))
        check("frozen account", b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [], b)
        s, b = await post(ev(sid, 10, "REMITTANCE_IN", 10, customer=CUST, account_id="A-1", amount=1000, source_country="MY"))
        check("credit into frozen account", b["decision"] == "APPROVE" and b["balance_after"] == 15000, b)
        s, b = await post(transfer(sid, 11, 11, 99999, acct="A-2", cust=CUST2))
        check("insufficient funds", b["decision"] == "DECLINE" and b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 2500, b)
        # rush: 25 concurrent card txns out of order on A-2 (balance 2500, 100 each)
        tasks = []
        for k in reversed(range(25)):
            seq = 12 + k
            e = ev(sid, seq, "CARD_TXN", 12, customer=CUST2, account_id="A-2", amount=100 if k < 24 else 1000,
                   card_id="K-1", merchant={"id": "M", "category": "GROCERY", "country": "BD"}, entry_mode="POS")
            e["ts"] = f"2026-12-10T23:{12 + k // 10:02d}:{k:02d}+06:00"
            e["received_at"] = e["ts"]
            tasks.append(post(e))
        res = await asyncio.gather(*tasks)
        bals = sorted(b["balance_after"] for s, b in res)
        check("rush ledger", bals[0] == 100 and len(set(bals)) == 24, bals)
        s, b = await post(ev(sid, 37, "SESSION_END", 59))
        check("end ack", b["decision"] == "ACK", b)

    print(f"\n{len(FAILS)} failures", FAILS)
    sys.exit(1 if FAILS else 0)


asyncio.run(main())
