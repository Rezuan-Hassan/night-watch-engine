# Night Watch — Real-Time Fraud Detection Rule Engine

A high-concurrency, deterministic backend service built with **Python (FastAPI + Uvicorn)** for real-time banking fraud detection.

## Features

- **API Endpoints:**
  - `GET /health` — Health check returning `{"status": "ok"}`.
  - `POST /decide` — Synchronous event evaluation returning decisions (`APPROVE`, `HOLD`, `DECLINE`, `ACK`), reason codes, matched rules, actions, post-event balance, computed facts, and explanations.
- **Session Isolation & Concurrency:**
  - Full per-session state isolation (`SessionState`) with per-session `asyncio.Lock` to prevent race conditions during concurrent bursts.
- **Out-of-Order Buffering & Idempotency:**
  - Buffers out-of-order `seq` events up to `gap_timeout_ms` (1500 ms) before skipping missing sequence numbers and rejecting late arrivals with `409 STALE_SEQ`.
  - Strict payload-verified idempotency (`409 PAYLOAD_MISMATCH` on conflicting payloads).
- **Natural-English Rule Compiler & Evaluator:**
  - Compiles natural-English fraud rules from `SESSION_START` and `RULES_UPDATE` (`422 COMPILATION_FAILED` on invalid rules).
  - Supports nested `all`, `any`, `not`, strict JSON type checking, `(priority, id)` evaluation order, `stop` flags, Unicode NFC + case-insensitive `contains_any`, and `is_missing`.
- **Bank Decision Pipeline:**
  - 7-step pipeline: money-in auto-approve (`SALARY_CREDIT` / `REMITTANCE_IN`), `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, rule engine evaluation, `hold_capacity_per_hour` enforcement (`HOLD_CAPACITY_EXCEEDED`), `FREEZE` actions, and ledger updates.
  - `ANALYST_VERDICT` (`FRAUD` / `LEGIT`) handling for hold release/capture, internal transfer crediting, and `counterparty.confirmed_fraud` tracking.

## Project Structure

```text
├── app/
│   ├── main.py             # FastAPI app, CORS, /health & /decide routes
│   ├── models.py           # Session, account, hold, and compiled rule models
│   ├── validator.py        # Request schema & 400 error validation
│   ├── rule_compiler.py    # Natural-English rule compiler
│   ├── rule_evaluator.py   # Strict JSON-typed rule evaluator
│   ├── features.py         # Built-in facts & windowed feature computation
│   └── engine.py           # Session manager, OOO buffer, locks & 7-step pipeline
├── test_night0.py          # Night 0 & core mechanics test suite
├── test_final_audit.py     # Compliance audit test suite
├── simulate_live.py        # Live grader simulator CLI
├── requirements.txt
└── Dockerfile
```

## Quick Start

### Run Locally
```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

### Run with Docker
```bash
docker build -t night-watch .
docker run -p 8000:8000 night-watch
```

### Run Tests & Live Simulation
```bash
python -m pytest test_night0.py test_final_audit.py -v
python simulate_live.py --url http://127.0.0.1:8000
```

## License

Copyright (c) 2026 **Rezuan**. All rights reserved.
