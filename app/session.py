"""One simulated night: ordering, idempotency, ledger and the decision pipeline."""
from __future__ import annotations

import asyncio
import json
import logging
import time

from .compiler import CompileError, CompiledRuleset, compile_ruleset, empty_ruleset
from .engine import FactContext, eval_cond, parse_ts, to_json
from .keywords import IN_TYPES, OUT_TYPES
from .validation import ApiError

log = logging.getLogger("nightwatch.session")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def canonical(ev: dict) -> str:
    """Payload identity of an event. received_at is network metadata, not payload."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True, ensure_ascii=False)


class Session:
    def __init__(self, sid: str):
        self.id = sid
        self.config: dict = {}
        self.balance: dict[str, int] = {}      # available balance per A- account
        self.customer_of: dict[str, str] = {}
        self.frozen: set[str] = set()
        self.holds: dict[int, dict] = {}       # seq -> open hold
        self.fraud_payees: set[str] = set()
        self.holds_used: dict[str, int] = {}   # Dhaka hour -> final HOLDs
        self.ruleset: CompiledRuleset | None = None
        self.history: list = []                # (event, epoch) processed, in seq order
        self.events: dict[int, dict] = {}      # processed events by seq
        self.decisions: dict[int, str] = {}
        self.results: dict[int, tuple[int, dict]] = {}
        self.payloads: dict[int, str] = {}
        self.pending: dict[int, tuple[dict, str, asyncio.Future]] = {}
        self.given_up: set[int] = set()
        self.next_seq = 1
        self.gap_s = 1.5
        self.blocked_on: int | None = None
        self.blocked_since = 0.0
        self.wake = asyncio.Event()
        self.pump_task: asyncio.Task | None = None
        self.last_used = time.monotonic()

    # ------------------------------------------------------------ ledger
    def available(self, acct: str) -> int:
        return self.balance.get(acct, 0)

    # ------------------------------------------------------------ delivery
    async def submit(self, ev: dict) -> tuple[int, dict]:
        self.last_used = time.monotonic()
        seq = ev["seq"]
        canon = canonical(ev)
        if seq in self.results:
            if self.payloads[seq] != canon:
                raise ApiError(409, "PAYLOAD_MISMATCH")
            return self.results[seq]
        if seq in self.pending:
            if self.pending[seq][1] != canon:
                raise ApiError(409, "PAYLOAD_MISMATCH")
            return await asyncio.shield(self.pending[seq][2])
        if seq < self.next_seq:
            raise ApiError(409, "STALE_SEQ")
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (ev, canon, fut)
        self.wake.set()
        if self.pump_task is None or self.pump_task.done():
            self.pump_task = asyncio.create_task(self._pump())
        return await asyncio.shield(fut)

    async def _pump(self):
        loop = asyncio.get_running_loop()
        while True:
            if self.next_seq in self.pending:
                seq = self.next_seq
                ev, canon, fut = self.pending.pop(seq)
                try:
                    result = await self.process(ev)
                except Exception:
                    log.exception("processing failed for %s/%s", self.id, seq)
                    result = (500, {"error": "INTERNAL"})
                self.results[seq] = result
                self.payloads[seq] = canon
                self.next_seq = seq + 1
                if not fut.done():
                    fut.set_result(result)
                continue
            if not self.pending:
                self.blocked_on = None
                return
            now = loop.time()
            if self.blocked_on != self.next_seq:
                self.blocked_on = self.next_seq
                self.blocked_since = now
            remaining = self.blocked_since + self.gap_s - now
            if remaining <= 0:
                lowest = min(self.pending)
                for s in range(self.next_seq, lowest):
                    self.given_up.add(s)
                log.info("session %s: gave up seq %d..%d", self.id, self.next_seq, lowest - 1)
                self.next_seq = lowest
                continue
            self.wake.clear()
            try:
                await asyncio.wait_for(self.wake.wait(), remaining)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------ processing
    async def start(self, ev: dict) -> tuple[int, dict]:
        cfg = ev["config"]
        self.config = cfg
        self.gap_s = max(0, cfg["gap_timeout_ms"]) / 1000.0
        for a in cfg["accounts"]:
            self.balance[a["account_id"]] = a["balance"]
            self.customer_of[a["account_id"]] = a["customer_id"]
        try:
            self.ruleset = await compile_ruleset(cfg["rules"])
            status, body = 200, dict(ACK)
        except CompileError as e:
            log.error("SESSION_START compile failed: %s", e)
            self.ruleset = empty_ruleset(cfg["rules"])
            status, body = 422, {"error": "COMPILATION_FAILED"}
        self._record(ev)
        return status, body

    def _record(self, ev):
        self.history.append((ev, parse_ts(ev["ts"]).timestamp()))
        self.events[ev["seq"]] = ev

    async def process(self, ev: dict) -> tuple[int, dict]:
        t = ev["type"]
        if t == "SESSION_START":
            return await self.start(ev)
        if t == "RULES_UPDATE":
            try:
                new = await compile_ruleset(ev["rules"])
                self.ruleset = new
                res = (200, dict(ACK))
            except CompileError as e:
                log.error("RULES_UPDATE compile failed: %s", e)
                res = (422, {"error": "COMPILATION_FAILED"})
            self._record(ev)
            return res
        if t in OUT_TYPES or t in IN_TYPES:
            body = self._money(ev)
            self._record(ev)
            return 200, body
        if t == "ANALYST_VERDICT":
            self._verdict(ev)
        self._record(ev)
        return 200, dict(ACK)

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        hold = self.holds.get(ref)
        if hold is not None and hold["open"]:
            hold["open"] = False
            if ev["verdict"] == "FRAUD":
                self.balance[hold["account"]] += hold["amount"]
            else:
                if hold.get("internal_to"):
                    self.balance[hold["internal_to"]] = self.balance.get(hold["internal_to"], 0) + hold["amount"]
        target = self.events.get(ref)
        if ev["verdict"] == "FRAUD" and target is not None and target.get("type") == "TRANSFER":
            self.fraud_payees.add(target["counterparty"]["account_id"])

    def _money(self, ev) -> dict:
        acct, amount, t = ev["account_id"], ev["amount"], ev["type"]
        seq = ev["seq"]
        if t in IN_TYPES:
            self.balance[acct] += amount
            self.decisions[seq] = "APPROVE"
            return self._resp("APPROVE", ["NONE"], [], [], acct, {}, f"APPROVE: incoming {t} of {amount} credited.")
        if acct in self.frozen:
            self.decisions[seq] = "DECLINE"
            return self._resp("DECLINE", ["ACCOUNT_FROZEN"], [], [], acct, {}, "DECLINE: the source account is frozen.")
        if self.available(acct) < amount:
            self.decisions[seq] = "DECLINE"
            return self._resp("DECLINE", ["INSUFFICIENT_FUNDS"], [], [], acct, {},
                              f"DECLINE: available balance {self.available(acct)} is lower than the amount {amount}.")

        # step 4: rule engine
        rs = self.ruleset
        ctx = FactContext(ev, parse_ts(ev["ts"]).timestamp(), self.history, self)
        matched = []
        for rule in (rs.rules if rs else []):
            if eval_cond(rule["when"], ctx):
                matched.append(rule)
                if rule["stop"]:
                    break
        facts = {name: to_json(ctx.get(name)) for name in (rs.fact_names if rs else [])}
        default = rs.default if rs else {"decision": "APPROVE", "reason": "NONE"}
        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
            reasons = []
            # organizers' clarification: only rules whose decision is the winning decision give reasons
            for r in matched:
                if r["then"]["decision"] != decision:
                    continue
                rc = r["then"]["reason"]
                if rc != "NONE" and rc not in reasons:
                    reasons.append(rc)
            reasons = reasons or ["NONE"]
        else:
            decision, reasons = default["decision"], [default["reason"]]
        matched_ids = [r["id"] for r in matched]

        # step 5: hold capacity
        if decision == "HOLD":
            hour = ev["ts"][:13]
            cap = self.config.get("hold_capacity_per_hour", 0)
            if self.holds_used.get(hour, 0) >= cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_used[hour] = self.holds_used.get(hour, 0) + 1

        # step 6: freeze
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"]["freeze"] for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # step 7: apply
        internal_to = ev["counterparty"]["account_id"] if t == "TRANSFER" and ev.get("rail") == "INTERNAL" else None
        if decision == "APPROVE":
            self.balance[acct] -= amount
            if internal_to:
                self.balance[internal_to] = self.balance.get(internal_to, 0) + amount
        elif decision == "HOLD":
            self.balance[acct] -= amount
            self.holds[seq] = {"account": acct, "amount": amount, "internal_to": internal_to, "open": True}
        self.decisions[seq] = decision

        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        if matched_ids:
            expl = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
        else:
            expl = f"{decision} by default ruleset outcome ({', '.join(reasons)})"
        if reasons == ["HOLD_CAPACITY_EXCEEDED"]:
            expl = f"APPROVE: rules {', '.join(matched_ids) or 'default'} said HOLD but this hour's analyst capacity is used up"
        if actions:
            expl += f"; account {acct} frozen"
        expl += f"; facts: {fact_txt}." if fact_txt else "."
        return self._resp(decision, reasons, matched_ids, actions, acct, facts, expl)

    def _resp(self, decision, reasons, matched, actions, acct, facts, expl) -> dict:
        return {
            "decision": decision,
            "reason_codes": reasons,
            "matched_rules": matched,
            "actions": actions,
            "balance_after": self.available(acct),
            "facts": facts,
            "explanation": expl,
        }
