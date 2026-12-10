"""Second batch of desk-style wordings (different phrasing, outcome first/last, nesting)."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.rule_cases import D, L, canon
CASES2 = [
 ("For card payments made online where the card has been used 3 or more times in the 5 minutes before this one, decline it as card testing and keep checking the rest.",
  {"when":{"all":[L("event.entry_mode","eq","ONLINE"),L("f.card_cnt_5m","gte",3)]},"then":D("DECLINE","CARD_TESTING"),"stop":False}),
 ("Hold it for the analysts as an account takeover, and don't check any further rules, when the customer logged in from 3 or more different devices in the 60 minutes before this event.",
  {"when":L("f.devices_60m","gte",3),"then":D("HOLD","ACCOUNT_TAKEOVER"),"stop":True}),
 ("If either the customer's device was changed 30 minutes ago or less or the password was reset 30 minutes ago or less, and the amount is more than 40000 Taka, hold it as an account takeover and keep checking the rest.",
  {"when":{"all":[{"any":[L("f.mins_since_device_change","lte",30),L("f.mins_since_reset","lte",30)]},L("event.amount","gt",40000)]},"then":D("HOLD","ACCOUNT_TAKEOVER"),"stop":False}),
 ("Decline it as mule activity and freeze the account, and don't check any further rules, if this account has made 2 or more MFS cash-outs in the 10 minutes before this one.",
  {"when":L("f.cashouts_10m","gte",2),"then":D("DECLINE","MULE_ACTIVITY",True),"stop":True}),
 ("If the customer is aged 60 or more and the payee is new to them and the transfer memo contains any of these, ignoring case: \"urgent\", \"police\", hold it for the analysts as a social engineering scam and don't check any further rules.",
  {"when":{"all":[L("event.customer.age_band","eq","60+"),L("counterparty.is_new","eq",True),L("event.memo","contains_any",["urgent","police"])]},"then":D("HOLD","SOCIAL_ENGINEERING_SCAM"),"stop":True}),
 ("Approve it with no fraud reason and keep checking the rest when the bill payment's category is one of these: \"ELECTRICITY\", \"GAS\", \"WATER\".",
  {"when":L("event.biller_category","in",["ELECTRICITY","GAS","WATER"]),"then":D("APPROVE","NONE"),"stop":False}),
 ("If the sum of this account's outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 30 minutes before this one, including this one, is at least 80000 Taka, decline it as an account takeover and keep checking the rest.",
  {"when":L("f.out_sum_30m_inc","gte",80000),"then":D("DECLINE","ACCOUNT_TAKEOVER"),"stop":False}),
 ("Hold it for the analysts as a dormant reactivation and keep checking the rest if the customer had been inactive for 365 days or more and the account has spent no more than 0 Taka in the 90 minutes before this one... said properly: the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 90 minutes before this one is no more than 0.",
  None),
 ("Decline it as a social engineering scam and keep checking the rest when the transfer is sent by RTGS and the payee's bank is something other than \"Byte City Bank\".",
  {"when":{"all":[L("event.rail","eq","RTGS"),L("event.counterparty.bank","neq","Byte City Bank")]},"then":D("DECLINE","SOCIAL_ENGINEERING_SCAM"),"stop":False}),
 ("If the merchant's country is none of these: \"BD\", and the largest card payment on this card in the 120 minutes before this one, counting this one, is 50000 or more, hold it as card testing and keep checking the rest.",
  {"when":{"all":[L("event.merchant.country","not_in",["BD"]),L("f.card_max_120m","gte",50000)]},"then":D("HOLD","CARD_TESTING"),"stop":False}),
 ("When the event happened at an hour of 2 or less on a Dhaka clock, and the place it was made is not the customer's usual city or district, hold it for the analysts as an account takeover, and keep checking the rest.",
  {"when":{"all":[L("txn.hour","lte",2),L("txn.geo_is_home","eq",False)]},"then":D("HOLD","ACCOUNT_TAKEOVER"),"stop":False}),
 ("Decline it as mule activity and keep checking the rest when the number of different sending accounts among transfers to this payee account in the 60 minutes before this one, not counting this one, is 4 or more.",
  {"when":L("f.payers_60m","gte",4),"then":D("DECLINE","MULE_ACTIVITY"),"stop":False}),
]
from app.parser import parse_rule
bad=0
for t,e in CASES2:
    try: g=parse_rule(t)
    except Exception as ex: g=repr(ex)
    ok = e is None or (isinstance(g,dict) and canon(g)==canon(e))
    bad += not ok
    print("ok " if ok else "BAD", t[:80])
    if not ok: print("   got", canon(g) if isinstance(g,dict) else g, "\n   exp", canon(e))
print("parser2:", len(CASES2)-bad, "/", len(CASES2))
