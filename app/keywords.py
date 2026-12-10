"""The keyword table of the Night Watch rule language (Rule Language §2).

Everything a rule may read is listed here. Anything else is a *missing* fact.
"""

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_TYPES = OUT_TYPES + IN_TYPES

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = (
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
)
OPERATORS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")

EVENT_FIELDS = (
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out",
    "event.customer.home_geo", "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method",
    "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
    "event.ref_seq", "event.verdict",
)

BUILTIN_FACTS = (
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)

_LOGIN_FAIL = ("success", "eq", False)
_LOGIN_OK = ("success", "eq", True)

# Feature specs.
#   kind: count | distinct | sum | max | last | mins_since
#   types: event types that qualify; key: path shared with the current event
#   window: minutes (None = any earlier event); inc: current event also counts
#   field: value read (distinct/sum/max/last); filt: (path, op, value) filter
FEATURES = {
    "f.agents_90m": dict(kind="distinct", types=("MFS_CASHOUT",), key="account_id", window=90, inc=True, field="agent_id"),
    "f.bills_20m": dict(kind="count", types=("BILL_PAY",), key="account_id", window=20, inc=False),
    "f.card_30m": dict(kind="count", types=("CARD_TXN",), key="card_id", window=30, inc=False),
    "f.card_cnt_5m": dict(kind="count", types=("CARD_TXN",), key="card_id", window=5, inc=False),
    "f.card_count_10m": dict(kind="count", types=("CARD_TXN",), key="card_id", window=10, inc=False),
    "f.card_max_120m": dict(kind="max", types=("CARD_TXN",), key="card_id", window=120, inc=True, field="amount"),
    "f.card_max_30m": dict(kind="max", types=("CARD_TXN",), key="card_id", window=30, inc=False, field="amount"),
    "f.card_txn_15m": dict(kind="count", types=("CARD_TXN",), key="card_id", window=15, inc=False),
    "f.cash_count_60m": dict(kind="count", types=("MFS_CASHOUT",), key="customer.id", window=60, inc=False),
    "f.cash_max_45m": dict(kind="max", types=("MFS_CASHOUT",), key="account_id", window=45, inc=False, field="amount"),
    "f.cashouts_10m": dict(kind="count", types=("MFS_CASHOUT",), key="account_id", window=10, inc=False),
    "f.cp_senders_30m": dict(kind="distinct", types=("TRANSFER",), key="counterparty.account_id", window=30, inc=True, field="account_id"),
    "f.cust_amt_60m": dict(kind="sum", types=("TRANSFER", "LOGIN"), key="customer.id", window=60, inc=False, field="amount"),
    "f.dev_big_60m": dict(kind="count", types=("TRANSFER", "MFS_CASHOUT"), key="device_id", window=60, inc=False, filt=("amount", "gte", 10000)),
    "f.dev_fail_30m": dict(kind="count", types=("LOGIN",), key="device_id", window=30, inc=False, filt=_LOGIN_FAIL),
    "f.dev_people_60m": dict(kind="distinct", types=("LOGIN", "TRANSFER"), key="device_id", window=60, inc=False, field="customer.id"),
    "f.devices_60m": dict(kind="distinct", types=("LOGIN",), key="customer.id", window=60, inc=False, field="device_id"),
    "f.failed_25m": dict(kind="count", types=("LOGIN",), key="customer.id", window=25, inc=False, filt=_LOGIN_FAIL),
    "f.last_memo": dict(kind="last", types=("TRANSFER",), key="account_id", window=None, inc=False, field="memo"),
    "f.last_out_memo": dict(kind="last", types=("TRANSFER", "MFS_CASHOUT"), key="account_id", window=None, inc=False, field="memo"),
    "f.last_reset_method": dict(kind="last", types=("PASSWORD_RESET",), key="customer.id", window=None, inc=False, field="method"),
    "f.mins_since_device_change": dict(kind="mins_since", types=("DEVICE_CHANGE",), key="customer.id", window=None, inc=False),
    "f.mins_since_fail": dict(kind="mins_since", types=("LOGIN",), key="customer.id", window=None, inc=False, filt=_LOGIN_FAIL),
    "f.mins_since_login": dict(kind="mins_since", types=("LOGIN",), key="customer.id", window=None, inc=False, filt=_LOGIN_OK),
    "f.mins_since_out": dict(kind="mins_since", types=OUT_TYPES, key="account_id", window=None, inc=False),
    "f.mins_since_reset": dict(kind="mins_since", types=("PASSWORD_RESET",), key="customer.id", window=None, inc=False),
    "f.mins_since_sim_swap": dict(kind="mins_since", types=("SIM_SWAP",), key="customer.id", window=None, inc=False),
    "f.new_device": dict(kind="last", types=("DEVICE_CHANGE",), key="customer.id", window=None, inc=False, field="new_device_id"),
    "f.out_cnt_60m": dict(kind="count", types=OUT_TYPES, key="account_id", window=60, inc=False),
    "f.out_new_sum_90m": dict(kind="sum", types=("TRANSFER",), key="account_id", window=90, inc=False, field="amount", filt=("counterparty.first_seen", "is_missing", None)),
    "f.out_sum_30m_inc": dict(kind="sum", types=OUT_TYPES, key="account_id", window=30, inc=True, field="amount"),
    "f.payers_60m": dict(kind="distinct", types=("TRANSFER",), key="counterparty.account_id", window=60, inc=False, field="account_id"),
    "f.senders_15m": dict(kind="distinct", types=("TRANSFER",), key="counterparty.account_id", window=15, inc=True, field="account_id"),
    "f.senders_to_cp_60m": dict(kind="distinct", types=("TRANSFER",), key="counterparty.account_id", window=60, inc=True, field="account_id"),
    "f.small_card_10m": dict(kind="count", types=("CARD_TXN",), key="card_id", window=10, inc=False, filt=("amount", "lte", 100)),
    "f.tr_max_60m": dict(kind="max", types=("TRANSFER",), key="account_id", window=60, inc=False, field="amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = dict(kind="count", types=("LOGIN",), key="customer.id", window=_n, inc=False, filt=_LOGIN_FAIL)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = dict(kind="count", types=OUT_TYPES, key="account_id", window=_n, inc=False)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = dict(kind="sum", types=OUT_TYPES, key="account_id", window=_n, inc=False, field="amount")

KNOWN_FACTS = frozenset(EVENT_FIELDS) | frozenset(BUILTIN_FACTS) | frozenset(FEATURES)


def is_reported_fact(name: str) -> bool:
    """Facts echoed in responses: built-in facts and features (never event.* fields)."""
    return name in BUILTIN_FACTS or name in FEATURES
