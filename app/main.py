from __future__ import annotations

import json
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.engine import NightWatchEngine

app = FastAPI(title="Night Watch Fraud Detection Engine", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
engine = NightWatchEngine()


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    try:
        raw_body = await request.body()
        payload = json.loads(raw_body)
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    if not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    status_code, body = await engine.handle_event(payload)
    return JSONResponse(status_code=status_code, content=body)
