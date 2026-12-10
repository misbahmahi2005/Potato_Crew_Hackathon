"""Compile a spoken ruleset into exact rules.

Strategy (most robust first):
  1. Claude translates each enabled rule text (several samples in parallel, majority vote),
     guided by the full keyword table and the desk's conventions.
  2. If the model is unavailable / times out / disagrees with itself completely, the
     deterministic English parser (parser.py) is used.
  3. Results are cached by text, so a text is compiled once per process.
Only enabled rules are compiled: disabled rules are skipped completely by the engine.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections import Counter

from .engine import cond_facts
from .keywords import DECISIONS, OPERATORS, REASONS, is_reported_fact
from .prompt import SYSTEM_PROMPT
from . import parser as en_parser

log = logging.getLogger("nightwatch.compiler")

MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
VOTES = int(os.environ.get("NW_VOTES", "3"))
LLM_TIMEOUT = float(os.environ.get("NW_LLM_TIMEOUT", "5.0"))
USE_LLM = os.environ.get("NW_USE_LLM", "1") != "0"

_client = None
_cache: dict[str, dict] = {}
_inflight: dict[str, asyncio.Future] = {}


class CompileError(Exception):
    pass


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(max_retries=0, timeout=LLM_TIMEOUT)
    return _client


def llm_available() -> bool:
    return USE_LLM and bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# ------------------------------------------------------------ validation

def _valid_cond(c, depth=0) -> bool:
    if not isinstance(c, dict) or depth > 12:
        return False
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return len(c) == 1 and isinstance(c[k], list) and all(_valid_cond(x, depth + 1) for x in c[k])
    if "not" in c:
        return len(c) == 1 and _valid_cond(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPERATORS:
        return False
    if c["op"] != "is_missing" and "value" not in c:
        return False
    v = c.get("value")
    if c["op"] in ("in", "not_in", "contains_any") and not isinstance(v, list):
        return False
    return True


def validate_compiled(obj) -> dict:
    if not isinstance(obj, dict):
        raise CompileError("not an object")
    when, then, stop = obj.get("when"), obj.get("then"), obj.get("stop")
    if not _valid_cond(when) or not isinstance(then, dict) or not isinstance(stop, bool):
        raise CompileError("bad shape")
    dec, reason, freeze = then.get("decision"), then.get("reason"), then.get("freeze", False)
    if dec not in DECISIONS or reason not in REASONS or not isinstance(freeze, bool):
        raise CompileError("bad outcome")
    return {"when": when, "then": {"decision": dec, "reason": reason, "freeze": bool(freeze and dec == "DECLINE")}, "stop": stop}


def _extract_json(text: str):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0:
        raise CompileError("no json")
    return json.loads(text[start:end + 1])


# ------------------------------------------------------------ LLM

async def _llm_once(text: str) -> dict:
    client = _get_client()
    resp = await client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        output_config={"effort": EFFORT},
        messages=[{"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"}],
    )
    if resp.stop_reason == "refusal":
        raise CompileError("refusal")
    out = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    return validate_compiled(_extract_json(out))


def _canon(rule: dict) -> str:
    return json.dumps(rule, sort_keys=True, ensure_ascii=False)


async def _llm_compile(text: str, parsed: dict | None = None) -> dict | None:
    tasks = [asyncio.create_task(_llm_once(text)) for _ in range(max(1, VOTES))]
    results = []
    try:
        done, pending = await asyncio.wait(tasks, timeout=LLM_TIMEOUT)
    except Exception:  # pragma: no cover
        done, pending = set(), set(tasks)
    for t in pending:
        t.cancel()
    for t in tasks:
        if t in done and not t.cancelled() and t.exception() is None:
            results.append(t.result())
        elif t in done and not t.cancelled():
            log.warning("llm sample failed: %r", t.exception())
    if not results:
        return None
    counts = Counter(_canon(r) for r in results)
    if parsed is not None and _canon(parsed) in counts:
        counts[_canon(parsed)] += 1  # the deterministic parser breaks ties
    best, n = counts.most_common(1)[0]
    if len(counts) > 1:
        log.warning("llm samples disagree (%d variants) for: %s", len(counts), text)
    return json.loads(best)


async def compile_text(text: str) -> dict:
    if text in _cache:
        return _cache[text]
    if text in _inflight:
        return await asyncio.shield(_inflight[text])
    fut = asyncio.get_running_loop().create_future()
    _inflight[text] = fut
    try:
        result = None
        parsed = None
        try:
            parsed = en_parser.parse_rule(text)
        except Exception as e:  # parser failure is fine when the LLM works
            log.info("parser could not read rule (%s): %s", e, text)
        if llm_available():
            try:
                result = await _llm_compile(text, parsed)
            except Exception as e:
                log.warning("llm compile failed: %r", e)
        if result is not None and parsed is not None and _canon(result) != _canon(parsed):
            log.warning("parser and llm differ for %s\n llm=%s\n parser=%s", text, _canon(result), _canon(parsed))
        if result is None:
            result = parsed
        if result is None:
            raise CompileError("could not compile: " + text)
        _cache[text] = result
        fut.set_result(result)
        return result
    except BaseException as e:
        if not fut.done():
            fut.set_exception(e)
            fut.exception()  # mark retrieved
        raise
    finally:
        _inflight.pop(text, None)


class CompiledRuleset:
    def __init__(self, version, default, rules):
        self.version = version
        self.default = default
        self.rules = rules  # enabled rules, evaluation order
        names: list = []
        for r in rules:
            cond_facts(r["when"], names)
        self.fact_names = [n for n in names if is_reported_fact(n)]


def _default_of(raw) -> dict:
    d = raw.get("default") if isinstance(raw, dict) else None
    if isinstance(d, dict) and d.get("decision") in DECISIONS and d.get("reason") in REASONS:
        return {"decision": d["decision"], "reason": d["reason"]}
    return {"decision": "APPROVE", "reason": "NONE"}


def empty_ruleset(raw) -> CompiledRuleset:
    """After a failed SESSION_START: no rules, only the default."""
    return CompiledRuleset(raw.get("version") if isinstance(raw, dict) else None, _default_of(raw), [])


async def compile_ruleset(raw: dict) -> CompiledRuleset:
    rules_in = raw.get("rules") or []
    enabled = [r for r in rules_in if isinstance(r, dict) and r.get("enabled") is True]
    enabled.sort(key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
    compiled = await asyncio.gather(*(compile_text(r.get("text", "")) for r in enabled))
    rules = []
    for r, c in zip(enabled, compiled):
        rules.append({"id": r.get("id"), "priority": r.get("priority"), **c})
    return CompiledRuleset(raw.get("version"), _default_of(raw), rules)
