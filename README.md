# Night Watch — Byte City Bank real-time rule engine

Team **Potato Crew** · BYTE CITY AI Hackathon (RUET CSE Fest 2K27) · Mission 01

An HTTPS service that receives every event of many simulated banking nights, puts each night back in
order, keeps the bank's ledger, turns the risk desk's **spoken English rules** into exact rules with an
LLM, and returns the one correct decision for every event.

```
GET  /health   -> 200 {"status":"ok"}
POST /decide   -> one event in, one decision (or error) out
```

## How it works

```
HTTP ─► validation (400s) ─► session (per session_id)
                              ├─ idempotency: stored answer per seq (duplicates / 409 PAYLOAD_MISMATCH)
                              ├─ sequencer: buffer out-of-order events, process strictly in seq order,
                              │  give up a missing seq after config.gap_timeout_ms (late copy → 409 STALE_SEQ)
                              └─ pipeline (Problem Statement §10.2)
                                   1 money in → credit, APPROVE
                                   2 frozen   → DECLINE ACCOUNT_FROZEN
                                   3 funds    → DECLINE INSUFFICIENT_FUNDS
                                   4 rule engine (compiled ruleset + facts/features from the night's history)
                                   5 hold capacity per Dhaka hour → APPROVE HOLD_CAPACITY_EXCEEDED
                                   6 freeze
                                   7 apply money effect, store response
```

* **Rule compiler (AI core)** — `app/compiler.py`, `app/prompt.py`. Each enabled rule text is sent to an
  LLM with the full keyword table and the desk's speaking conventions: **Google Gemini** (`gemini-3.5-flash`,
  falling back through `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.7-flash`, `gemini-3.1-flash-lite` when a model is overloaded or rate-limited; rate-limited models are skipped until their quota resets)
  when `GEMINI_API_KEY` is set, or **Claude** (`claude-opus-5-5`, 3 majority-voted samples) when
  `ANTHROPIC_API_KEY` is set. The deterministic parser casts a tie-breaking vote.
  Output is validated against the rule grammar (operators, decisions, reasons). Compiled rules are cached
  by text, so each text is compiled once. Anything the keyword table does not define becomes an
  `undefined.*` fact, which always reads as *missing* (Rule Language §1.6 item 5).
* **Offline parser** — `app/parser.py`. A deterministic English parser built on the published
  conventions (outcome words, boundary words, grouping words, quoted values). Used as a fallback when the
  LLM is unreachable or slow, so the night never gets a needless `422`.
* **Facts & features** — `app/keywords.py` (the keyword table as data) and `app/engine.py` (generic
  count / distinct / sum / max / last / minutes-since over the night's history with windows `[t−W, t]`,
  shared keys, strict JSON typing, "values of different types differ").
* **Ledger** — available balance = opening − approved debits − open holds + credits; INTERNAL transfers
  credit the receiver on APPROVE or on a LEGIT verdict; FRAUD verdicts release holds and mark the payee as
  `counterparty.confirmed_fraud`.
* **Concurrency** — one asyncio event loop, one worker; each night is processed by a single sequencer
  task, so concurrent requests for the same account can never double-spend.

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
echo "GEMINI_API_KEY=..." > .env                 # git-ignored; optional (parser fallback without it)
.venv/bin/uvicorn app.main:app --port 8000
python tests/replay.py http://127.0.0.1:8000 tests/Night_Watch_Night_0.json
```

Tests:

```bash
.venv/bin/python tests/test_scenarios.py     # ordering, gaps, duplicates, ledger, holds, verdicts, validation
.venv/bin/python tests/seed_night0.py        # Night 0 with the official compiled rules
.venv/bin/python tests/rule_cases.py parser  # English → rule translation (parser)
.venv/bin/python tests/rule_cases.py llm     # English → rule translation (LLM)
.venv/bin/python tests/rule_cases2.py        # more desk wordings (parser)
```

## Deploy (Render)

Docker web service from this repo (`render.yaml`, `Dockerfile`), **one instance, one worker** (state is
in memory). Environment: `GEMINI_API_KEY` or `ANTHROPIC_API_KEY` (secret), optional `NW_GEMINI_MODELS`,
`NW_MODEL` (Claude model), `NW_EFFORT` (default `low`), `NW_VOTES` (default 1 for Gemini, 3 for Claude),
`NW_LLM_TIMEOUT` (seconds, default `5`).

If the LLM is unreachable or rate-limited (Gemini free tier: a few requests per minute), the rule is compiled
by the offline parser at once and the LLM translation is retried in the background for later nights.

## Tech stack

Python 3.12, FastAPI, Uvicorn, Google GenAI SDK, Anthropic Python SDK, httpx (tests). Docker on Render.

## AI models and tools used

* **Google Gemini 3.5 Flash** (Gemini API) — at runtime, translates the spoken rules into the rule language.
* **Claude Opus 5.5** (Anthropic API) — supported alternative runtime translator.
* **Claude Code** (AI coding assistant) — used to help write and test this code.

## Assumptions (where the statement is silent)

* Several matched rules: final decision is the most severe (DECLINE > HOLD > APPROVE); `reason_codes`
  are the matched rules' reasons in evaluation order, de-duplicated, `NONE` dropped unless nothing else.
* Duplicate detection ignores `received_at` (network metadata); every other field must match.
* The gap timer for a missing seq starts when the night becomes blocked on it; on timeout every missing
  seq below the lowest buffered one is given up.

## Credits

FastAPI, Starlette, Uvicorn, Pydantic, httpx, Google GenAI SDK, Anthropic SDK — all open source under their licenses.
