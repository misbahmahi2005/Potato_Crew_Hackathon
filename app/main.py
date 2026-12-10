"""Night Watch — real-time fraud rule engine for Byte City Bank.

GET  /health  -> {"status":"ok"}
POST /decide  -> one event in, one decision out (Problem Statement §5–§8)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

def _load_dotenv(path=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")):
    """Local development only: read KEY=VALUE lines without overriding real env vars."""
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse, Response

from . import compiler  # noqa: E402
from .keywords import IN_TYPES, OUT_TYPES
from .session import Session
from .validation import ApiError, validate_body, validate_envelope

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)
SESSIONS: dict[str, Session] = {}
SESSION_TTL = float(os.environ.get("NW_SESSION_TTL", str(6 * 3600)))


def _reject_constant(c):
    raise ValueError(f"invalid JSON constant {c}")


def _json(status: int, body: dict) -> Response:
    return Response(content=json.dumps(body, ensure_ascii=False), status_code=status, media_type="application/json")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"service": "night-watch", "status": "ok", "llm": compiler.llm_available(), "model": compiler.MODEL}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return _json(400, {"error": "MALFORMED_JSON"})
    if not isinstance(ev, dict):
        return _json(400, {"error": "MALFORMED_JSON"})
    try:
        validate_envelope(ev)
        sid, etype = ev["session_id"], ev["type"]
        session = SESSIONS.get(sid)
        if etype != "SESSION_START" and session is None:
            # a missing field still wins over the unknown session
            validate_body(ev)
            raise ApiError(400, "UNKNOWN_SESSION")
        validate_body(ev)
        if etype == "SESSION_START":
            if session is None:
                session = Session(sid)
                SESSIONS[sid] = session
        else:
            accounts = session.balance
            if etype in OUT_TYPES or etype in IN_TYPES:
                if ev["account_id"] not in accounts:
                    raise ApiError(400, "UNKNOWN_ACCOUNT")
                if etype == "TRANSFER" and ev["rail"] == "INTERNAL" and ev["counterparty"]["account_id"] not in accounts:
                    raise ApiError(400, "UNKNOWN_ACCOUNT")
        status, body = await session.submit(ev)
        return _json(status, body)
    except ApiError as e:
        return _json(e.status, {"error": e.code})


async def _janitor():
    while True:
        await asyncio.sleep(600)
        now = time.monotonic()
        for sid in [k for k, s in SESSIONS.items() if now - s.last_used > SESSION_TTL and not s.pending]:
            SESSIONS.pop(sid, None)


@app.on_event("startup")
async def _startup():
    asyncio.create_task(_janitor())
    log.info("Night Watch up. LLM compiler: %s (model %s, effort %s, votes %d)",
             compiler.llm_available(), compiler.MODEL, compiler.EFFORT, compiler.VOTES)
