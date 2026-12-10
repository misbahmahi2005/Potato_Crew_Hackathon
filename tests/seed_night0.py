"""Seed the compiler cache with the official compiled rules of Night 0 (Rule Language §1.7),
then run the replay in-process. Tests the engine independently of the rule translator."""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["NW_USE_LLM"] = "0"
from app import compiler
from app.main import app
import httpx
import tests.replay as replay

night = json.load(open("tests/Night_Watch_Night_0.json"))
r1 = night["deliveries"][0]["event"]["config"]["rules"]["rules"][0]["text"]
r2 = [d for d in night["deliveries"] if d["event"]["type"] == "RULES_UPDATE"][0]["event"]["rules"]["rules"]
ATO02 = {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                          {"fact": "counterparty.is_new", "op": "eq", "value": True},
                          {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                                   {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
         "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
ATO03 = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                          {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
         "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}
compiler._cache[r1] = ATO02
compiler._cache[r2[0]["text"]] = ATO02
compiler._cache[r2[1]["text"]] = ATO03

async def main():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        bad = await replay.run_night(c, "http://t", "tests/Night_Watch_Night_0.json")
    sys.exit(1 if bad else 0)
asyncio.run(main())
