"""Hand-written rule texts in the desk's style (Rule Language §1.7) with their exact compilation.
usage: python tests/rule_cases.py [parser|llm]"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

D = lambda dec, rea, fr=False: {"decision": dec, "reason": rea, "freeze": fr}  # noqa: E731
L = lambda f, o, v: {"fact": f, "op": o, "value": v}  # noqa: E731

CASES = [
    ("Hold it for the analysts as mule activity and keep checking the rest if 3 or more different accounts have sent transfers to this same payee account in the 15 minutes before this one, counting this one too.",
     {"when": L("f.senders_15m", "gte", 3), "then": D("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("If the card has already been used for 4 or more card payments of 100 Taka or less in the 10 minutes before this one, decline it as card testing, freeze the account, and don't check any further rules.",
     {"when": L("f.small_card_10m", "gte", 4), "then": D("DECLINE", "CARD_TESTING", True), "stop": True}),
    ("Decline it as a dormant reactivation and keep checking the rest when all of these are true: the customer was last active 180 days ago or more, the amount is at least 30000 Taka, and the customer's password was reset 30 minutes ago or less.",
     {"when": {"all": [L("event.customer.last_active_days", "gte", 180), L("event.amount", "gte", 30000), L("f.mins_since_reset", "lte", 30)]}, "then": D("DECLINE", "DORMANT_REACTIVATION"), "stop": False}),
    ("If the customer is in the elderly segment and the memo contains any of these, ignoring case: \"lottery\", \"prize\", \"পুরস্কার\", hold it for the analysts as a social engineering scam, and keep checking the rest.",
     {"when": {"all": [L("event.customer.segment", "eq", "ELDERLY"), L("event.memo", "contains_any", ["lottery", "prize", "পুরস্কার"])]}, "then": D("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("Approve it with no fraud reason and don't check any further rules if the payee has been confirmed as a fraudster by the analysts equals false and the payee was first paid 90 days ago or more.",
     {"when": {"all": [L("counterparty.confirmed_fraud", "eq", False), L("counterparty.first_seen_days", "gte", 90)]}, "then": D("APPROVE", "NONE"), "stop": True}),
    ("If it is not the case that the transfer rail is one of these: NPSB, BEFTN, then hold it as an account takeover and keep checking the rest.",
     {"when": {"not": L("event.rail", "in", ["NPSB", "BEFTN"])}, "then": D("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("Decline it as mule activity, freeze the account, and don't check any further rules when either the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is more than 100000 Taka, or the account made 5 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 60 minutes before this one.",
     {"when": {"any": [L("f.out_sum_60m", "gt", 100000), L("f.out_cnt_60m", "gte", 5)]}, "then": D("DECLINE", "MULE_ACTIVITY", True), "stop": True}),
    ("If the customer's risk score is more than 80, decline it as an account takeover and keep checking the rest.",
     {"when": L("undefined.risk_score", "gt", 80), "then": D("DECLINE", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("If the customer has failed to log in 3 or more times in the 50 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
     {"when": L("undefined.failed_logins_50m", "gte", 3), "then": D("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("Hold it as a social engineering scam and keep checking the rest when the amount is 250 percent or more of the customer's average monthly outgoing amount and the event happened at a Dhaka hour of 22 or more.",
     {"when": {"all": [L("txn.amount_pct_of_monthly_avg", "gte", 250), L("txn.hour", "gte", 22)]}, "then": D("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("If the customer's age band equals the number 60, decline it as a social engineering scam and keep checking the rest.",
     {"when": L("event.customer.age_band", "eq", 60), "then": D("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("If the memo of the account's latest earlier transfer is missing or null, approve it with no fraud reason and keep checking the rest.",
     {"when": {"fact": "f.last_memo", "op": "is_missing", "value": None}, "then": D("APPROVE", "NONE"), "stop": False}),
    ("Hold it for the analysts as mule activity and keep checking the rest when 2 or more different MFS agents paid out cash-outs from the same account in the 90 minutes before this event, this one included, and the place the event was made is something other than the customer's usual city or district is false.",
     None),
    ("If the merchant's category is none of these: \"GROCERY\", and the card was used online, and the largest card payment of the same card in the 30 minutes before this one is less than 500, decline it as card testing and keep checking the rest.",
     {"when": {"all": [L("event.merchant.category", "not_in", ["GROCERY"]), L("event.entry_mode", "eq", "ONLINE"), L("f.card_max_30m", "lt", 500)]}, "then": D("DECLINE", "CARD_TESTING"), "stop": False}),
    ("If the payee was added as a beneficiary by this customer 10 minutes ago or less and it's a transfer to a payee they have never paid before, hold it for the analysts as a social engineering scam and don't check any further rules.",
     {"when": {"all": [L("counterparty.mins_since_beneficiary_add", "lte", 10), L("counterparty.is_new", "eq", True)]}, "then": D("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": True}),
]


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


async def main(mode):
    from app import compiler
    from app.parser import parse_rule
    bad = 0
    for text, exp in CASES:
        t0 = time.monotonic()
        try:
            if mode == "parser":
                got = parse_rule(text)
            else:
                got = await compiler._llm_compile(text)
        except Exception as e:
            got = repr(e)
        dt = time.monotonic() - t0
        ok = exp is None or (isinstance(got, dict) and canon(got) == canon(exp))
        bad += not ok
        print(("ok  " if ok else "BAD ") + f"{dt:4.1f}s " + text[:70])
        if not ok or exp is None:
            print("     got:", canon(got) if isinstance(got, dict) else got)
            if exp is not None:
                print("     exp:", canon(exp))
    print(f"{mode}: {len(CASES) - bad}/{len(CASES)}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "parser"))
