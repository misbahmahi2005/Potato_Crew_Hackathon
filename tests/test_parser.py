import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.parser import parse_rule
night = json.load(open("tests/Night_Watch_Night_0.json"))
texts = [night["deliveries"][0]["event"]["config"]["rules"]["rules"][0]["text"]]
texts += [r["text"] for d in night["deliveries"] if d["event"]["type"] == "RULES_UPDATE" for r in d["event"]["rules"]["rules"]]
ATO02 = {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": True}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
ATO03 = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}
expected = [ATO02, ATO02, ATO03]
extra = [
 ('Hold it for the analysts as mule activity, and keep checking the rest, when the number of different sending accounts among transfers to the same payee account in the 30 minutes before this event, including this one, is 3 or more.',
  {"when":{"fact":"f.cp_senders_30m","op":"gte","value":3},"then":{"decision":"HOLD","reason":"MULE_ACTIVITY","freeze":False},"stop":False}),
 ('If the memo contains any of these, ignoring case: "gift", "lottery" and the customer is one of the elderly customers, decline it as a social engineering scam and don\'t check any further rules.',
  None),
 ('If it is not the case that the merchant\'s country is one of these: "BD", then hold it as card testing, and keep checking the rest.',
  {"when":{"not":{"fact":"event.merchant.country","op":"in","value":["BD"]}},"then":{"decision":"HOLD","reason":"CARD_TESTING","freeze":False},"stop":False}),
 ('Decline it as a dormant reactivation when both the customer was last active 365 days ago or more and the amount is more than 20000 Taka. Don\'t check any further rules.',
  {"when":{"all":[{"fact":"event.customer.last_active_days","op":"gte","value":365},{"fact":"event.amount","op":"gt","value":20000}]},"then":{"decision":"DECLINE","reason":"DORMANT_REACTIVATION","freeze":False},"stop":True}),
]
bad = 0
for t, e in list(zip(texts, expected)) + extra:
    try:
        got = parse_rule(t)
    except Exception as ex:
        got = repr(ex)
    ok = e is None or got == e
    bad += not ok
    print("OK " if ok else "BAD", json.dumps(got))
print("bad", bad)
