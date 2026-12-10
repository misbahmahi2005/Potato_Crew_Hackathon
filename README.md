# Night Watch — Byte City Bank real-time rule engine

Team **Potato Crew** · BYTE CITY AI Hackathon (RUET CSE Fest 2K27) · Mission 01

**Team:** Misbahur Rahman Mahi ([@misbahmahi2005](https://github.com/misbahmahi2005)) ·
Md. Mohibul Islam Shuvo ([@m-i-shuvo](https://github.com/m-i-shuvo)) ·
Md. Safuan Islam ([@safuan36](https://github.com/safuan36))

**Live:** https://potato-crew.onrender.com

Night Watch receives every event of a simulated banking night, puts the events back in order, keeps
each account's balance, turns the risk desk's **spoken English rules** into exact rules with an LLM,
and returns the one correct decision for every event.

```
GET  /health   -> 200 {"status":"ok"}
POST /decide   -> one event in, one decision (or error) out
```

## How it works

```
request ─► validation (400 errors) ─► night (per session_id)
                                       ├─ duplicates: same seq → same stored answer (else 409)
                                       ├─ ordering: buffer out-of-order events, process in seq order,
                                       │  give up a missing seq after gap_timeout_ms (late copy → 409)
                                       └─ decision pipeline
                                            money in → frozen? → funds? → rules → hold capacity → freeze → apply
```

* **AI rule compiler** (`app/compiler.py`, `app/prompt.py`) — Google Gemini translates each English
  rule into the rule language, guided by the full keyword table and the desk's wording conventions.
  Its output is validated, and each rule text is compiled once and cached.
* **Offline parser** (`app/parser.py`) — a deterministic English parser used as a backup when the LLM
  is unavailable or slow, and as a cross-check.
* **Facts and features** (`app/keywords.py`, `app/engine.py`) — computed in code from the night's
  history: counts, sums, maxima and "minutes since" over time windows.
* **Ledger and pipeline** (`app/session.py`) — balances, holds, analyst capacity, verdicts and freezes.
  Each night is processed by one sequencer, so simultaneous requests can never double-spend.
* **Validation** (`app/validation.py`) and the HTTP layer (`app/main.py`).

## Setup and run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
echo "GEMINI_API_KEY=your-key" > .env      # optional; without it the offline parser is used
.venv/bin/uvicorn app.main:app --port 8000
```

Deployed on Render as a Docker web service (`Dockerfile`) with one worker, because state is kept in
memory. The only secret is `GEMINI_API_KEY`, set in Render's environment; it is never committed.

## Tests

```bash
.venv/bin/python tests/replay.py http://127.0.0.1:8000   # replays the official Night 0 file
.venv/bin/python tests/test_scenarios.py                 # ordering, duplicates, ledger, holds, errors
.venv/bin/python tests/rule_cases.py parser              # English → rule translation
```

## Tech stack

Python 3.12, FastAPI, Uvicorn, Google GenAI SDK, httpx (tests), Docker, Render.

## AI models and tools used

* **Google Gemini 3.5 Flash** (Gemini API) — at runtime, translates the spoken rules into exact rules.
* **Claude Code** (AI coding assistant, Claude Opus 5.5) — helped write and test this code.
* The code can optionally use Claude (Anthropic API) instead of Gemini; it is not used in the deployment.

## Assumptions (where the problem statement is silent)

* When several rules match, the most severe decision wins (DECLINE > HOLD > APPROVE), and the reason
  codes are the matched rules' reasons in evaluation order, without duplicates.
* A duplicate is detected on everything except `received_at`, which is network metadata.

## Credits

FastAPI, Starlette, Uvicorn, Pydantic, httpx, Google GenAI SDK and Anthropic SDK (open source).
`tests/Night_Watch_Night_0.json` is the practice night published by the organizers.
