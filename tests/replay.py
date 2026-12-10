"""Replay a Night file (Night_Watch_Night_0.json format) against a running service.

usage: python tests/replay.py [BASE_URL] [NIGHT_FILE ...]
Deliveries are sent in file order; consecutive deliveries of one "ooo" wave block are sent
concurrently (staggered by 20 ms), like the grader does. Each response is compared with the
expected status and body (explanation is not graded and is ignored).
"""
import asyncio
import json
import sys
import time
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "error")


def compare(exp_status, exp_body, status, body):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    for k in GRADED:
        if k not in exp_body:
            continue
        if k == "facts":
            got = body.get("facts") or {}
            for fk, fv in exp_body["facts"].items():
                if got.get(fk, None) != fv:
                    errs.append(f"facts.{fk}: {got.get(fk)!r} != {fv!r}")
        elif body.get(k) != exp_body[k]:
            errs.append(f"{k}: {body.get(k)!r} != {exp_body[k]!r}")
    return errs


async def run_night(client, base, path):
    night = json.load(open(path))
    sid_map = {}
    deliveries = night["deliveries"]
    # group consecutive deliveries of the same ooo block
    groups, i = [], 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave", "seq") != "seq" and "block" in d:
            j = i
            while j < len(deliveries) and deliveries[j].get("wave") == d["wave"] and deliveries[j].get("block") == d["block"]:
                j += 1
            groups.append(deliveries[i:j])
            i = j
        else:
            groups.append([d])
            i += 1
    ok = bad = 0

    async def send(d, delay):
        await asyncio.sleep(delay)
        ev = dict(d["event"])
        if isinstance(ev.get("session_id"), str):
            ev["session_id"] = sid_map.setdefault(ev["session_id"], ev["session_id"] + "-" + uuid.uuid4().hex[:6])
        t0 = time.monotonic()
        r = await client.post(base + "/decide", json=ev, timeout=10)
        dt = time.monotonic() - t0
        try:
            body = r.json()
        except Exception:
            body = {"_raw": r.text}
        return d, r.status_code, body, dt

    for g in groups:
        results = await asyncio.gather(*(send(d, k * 0.02) for k, d in enumerate(g)))
        for d, status, body, dt in results:
            errs = compare(d["status"], d["body"], status, body)
            seq = d["event"].get("seq")
            if errs:
                bad += 1
                print(f"  FAIL seq={seq} type={d['event'].get('type')} ({dt:.2f}s): " + "; ".join(errs))
            else:
                ok += 1
                print(f"  ok   seq={seq} type={d['event'].get('type')} ({dt:.2f}s)")
    print(f"{path}: {ok} ok, {bad} failed")
    return bad


async def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    files = sys.argv[2:] or ["tests/Night_Watch_Night_0.json"]
    async with httpx.AsyncClient() as client:
        r = await client.get(base + "/health")
        print("health:", r.status_code, r.text)
        bad = 0
        for f in files:
            bad += await run_night(client, base, f)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    asyncio.run(main())
