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

# Provider: Anthropic if ANTHROPIC_API_KEY is set, else Google Gemini if GEMINI_API_KEY is set.
PROVIDER = os.environ.get("NW_PROVIDER") or ("anthropic" if os.environ.get("ANTHROPIC_API_KEY") else
                                             "gemini" if (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")) else "none")
if PROVIDER == "gemini":
    # tried in order; later models are used when an earlier one is overloaded / unavailable
    GEMINI_MODELS = os.environ.get("NW_GEMINI_MODELS", "gemini-3.5-flash,gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.7-flash,gemini-3.1-flash-lite").split(",")
    MODEL = GEMINI_MODELS[0]
else:
    GEMINI_MODELS = []
    MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
VOTES = int(os.environ.get("NW_VOTES", "1" if PROVIDER == "gemini" else "3"))
FALLBACK_TTL = 45.0  # parser-only results are retried with the LLM after this many seconds
LLM_TIMEOUT = float(os.environ.get("NW_LLM_TIMEOUT", "5.0"))
USE_LLM = os.environ.get("NW_USE_LLM", "1") != "0"

_client = None
_cache: dict[str, dict] = {}
_fallback_until: dict[str, float] = {}  # text -> monotonic time until a parser-only result is reused
_refining: set[str] = set()
_model_blocked_until: dict[str, float] = {}  # gemini model -> monotonic time it may be used again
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
    return USE_LLM and PROVIDER in ("anthropic", "gemini")


_gclient = None


def _get_gemini():
    global _gclient
    if _gclient is None:
        from google import genai
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        _gclient = genai.Client(api_key=key)
    return _gclient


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

async def _gemini_once(text: str) -> dict:
    from google.genai import types
    client = _get_gemini()
    import time as _t
    last = None
    for model in GEMINI_MODELS:
        if _t.monotonic() < _model_blocked_until.get(model, 0):
            continue  # rate-limited recently: don't waste the request budget on it
        try:
            resp = await asyncio.wait_for(client.aio.models.generate_content(
                model=model.strip(),
                contents=f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:",
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0,
                    response_mime_type="application/json",
                    thinking_config=types.ThinkingConfig(thinking_level=EFFORT) if "lite" not in model else None,
                ),
            ), timeout=3.0)
            return validate_compiled(_extract_json(resp.text or ""))
        except CompileError:
            raise
        except Exception as e:  # overloaded / unavailable model -> try the next one
            last = e
            msg = str(e)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                m = re.search(r"retry in ([0-9.]+)s", msg)
                _model_blocked_until[model] = _t.monotonic() + (float(m.group(1)) if m else 30.0)
            elif "404" in msg or "NOT_FOUND" in msg:
                _model_blocked_until[model] = _t.monotonic() + 3600.0
            log.warning("gemini %s failed: %s", model, msg[:160])
    raise CompileError(f"all gemini models failed: {last}")


async def _llm_once(text: str) -> dict:
    if PROVIDER == "gemini":
        return await _gemini_once(text)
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


async def _refine_later(text: str, parsed):
    """The LLM was unavailable (e.g. free-tier rate limit): retry in the background so that
    later nights get the LLM translation. Decisions already made are never changed."""
    if text in _refining:
        return
    _refining.add(text)
    try:
        for delay in (60, 180):  # few retries: keep the free quota for live compiles
            await asyncio.sleep(delay)
            try:
                res = await _llm_compile(text, parsed)
            except Exception:
                res = None
            if res is not None:
                _cache[text] = res
                _fallback_until.pop(text, None)
                log.info("background LLM compile succeeded for: %s", text[:80])
                return
    finally:
        _refining.discard(text)


async def compile_text(text: str) -> dict:
    import time as _t
    if text in _cache and _t.monotonic() < _fallback_until.get(text, float("inf")):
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
        fallback = False
        if result is None:
            if text in _cache:  # an earlier (parser) result: keep using it, stay consistent
                result = _cache[text]
                fallback = True
            else:
                result = parsed
                fallback = llm_available()
        if result is None:
            raise CompileError("could not compile: " + text)
        _cache[text] = result
        if fallback:
            _fallback_until[text] = _t.monotonic() + FALLBACK_TTL
            asyncio.get_running_loop().create_task(_refine_later(text, parsed))
        else:
            _fallback_until.pop(text, None)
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
