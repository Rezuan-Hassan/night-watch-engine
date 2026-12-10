from __future__ import annotations

import unicodedata
from pathlib import Path

import httpx
import pytest

from app.features import compute_builtin_fact, compute_feature
from app.main import app
from app.models import AccountState, SessionState
from app.rule_compiler import compile_ruleset
from app.rule_evaluator import eval_condition, evaluate_ruleset
from datetime import datetime


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _cust(cust_id: str = "C-1", avg_out: int = 10000, home_geo: str = "Dhaka") -> dict:
    return {
        "id": cust_id,
        "segment": "ELDERLY",
        "age_band": "60+",
        "account_age_days": 500,
        "last_active_days": 10,
        "avg_monthly_out": avg_out,
        "home_geo": home_geo,
    }


def test_rule_language_strict_types_nfc_and_grouping() -> None:
    # 1. Strict types: true != 1, neq/not_in false on missing, outer not flips to true
    assert eval_condition({"fact": "x", "op": "eq", "value": 1}, {"x": True}) is False
    assert eval_condition({"fact": "x", "op": "neq", "value": 1}, {"x": None}) is False
    assert eval_condition({"fact": "x", "op": "not_in", "value": [1, 2]}, {"x": None}) is False
    assert eval_condition({"not": {"fact": "x", "op": "neq", "value": 1}}, {"x": None}) is True

    # 2. Unicode NFC + case-insensitive contains_any
    nfd_str = unicodedata.normalize("NFD", "Café Prize")
    assert eval_condition({"fact": "m", "op": "contains_any", "value": ["CAFÉ"]}, {"m": nfd_str}) is True
    assert eval_condition({"fact": "m", "op": "contains_any", "value": [""]}, {"m": "abc"}) is True
    assert eval_condition({"fact": "m", "op": "contains_any", "value": []}, {"m": "abc"}) is False

    # 3. Compiler: outcome-first, nested either...or + top-level and, priority+id tie-break
    rs = compile_ruleset({
        "version": "R-AUDIT",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "text": "Hold it for the analysts as card testing when either the amount is 100 or less or the merchant's category is \"GAMBLING\", and the entry mode is \"ONLINE\". Once that matches, keep checking the rest.",
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "text": "If it is not the case that the memo is missing or null, then decline it as mule activity, and don't check any further rules.",
            },
        ],
    })
    # Tie-break: R-A comes before R-B at priority 10
    assert [r.id for r in rs.rules] == ["R-A", "R-B"]
    assert rs.rules[1].when == {
        "all": [
            {
                "any": [
                    {"fact": "event.amount", "op": "lte", "value": 100},
                    {"fact": "event.merchant.category", "op": "eq", "value": "GAMBLING"},
                ]
            },
            {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"},
        ]
    }


def test_keyword_table_windows_inclusive_and_current_event() -> None:
    session = SessionState(
        session_id="S-FEAT",
        night_start=datetime.fromisoformat("2026-12-10T22:00:00+06:00"),
        night_end=datetime.fromisoformat("2026-12-11T04:00:00+06:00"),
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts={"A-1": AccountState("A-1", "C-1", 50000)},
        ruleset=None,
    )

    # Past events:
    # 1) CARD_TXN at 22:00:00 (exactly 5 mins before 22:05:00 -> included in 5m window)
    # 2) CARD_TXN at 21:59:59 (5m01s before 22:05:00 -> excluded from 5m, included in 10m)
    # 3) MFS_CASHOUT at 22:02:00 with agent AG-1
    # 4) TRANSFER at 22:03:00 from A-2 to X-1
    session.history = [
        {
            "seq": 2,
            "type": "CARD_TXN",
            "ts": "2026-12-10T22:00:00+06:00",
            "_parsed_ts": datetime.fromisoformat("2026-12-10T22:00:00+06:00"),
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 500,
            "card_id": "CARD-1",
        },
        {
            "seq": 3,
            "type": "CARD_TXN",
            "ts": "2026-12-10T21:59:59+06:00",
            "_parsed_ts": datetime.fromisoformat("2026-12-10T21:59:59+06:00"),
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 900,
            "card_id": "CARD-1",
        },
        {
            "seq": 4,
            "type": "MFS_CASHOUT",
            "ts": "2026-12-10T22:02:00+06:00",
            "_parsed_ts": datetime.fromisoformat("2026-12-10T22:02:00+06:00"),
            "customer": _cust("C-1"),
            "account_id": "A-1",
            "amount": 1000,
            "agent_id": "AG-1",
            "geo": "Dhaka",
        },
        {
            "seq": 5,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:03:00+06:00",
            "_parsed_ts": datetime.fromisoformat("2026-12-10T22:03:00+06:00"),
            "customer": _cust("C-2"),
            "account_id": "A-2",
            "amount": 2000,
            "counterparty": {"account_id": "X-1", "first_seen": None},
        },
    ]

    cur_card = {
        "seq": 6,
        "type": "CARD_TXN",
        "ts": "2026-12-10T22:05:00+06:00",
        "_parsed_ts": datetime.fromisoformat("2026-12-10T22:05:00+06:00"),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 1500,
        "card_id": "CARD-1",
    }
    assert compute_feature("f.card_cnt_5m", cur_card, session) == 1
    assert compute_feature("f.card_count_10m", cur_card, session) == 2
    assert compute_feature("f.card_max_30m", cur_card, session) == 900
    assert compute_feature("f.card_max_120m", cur_card, session) == 1500  # includes current!
    assert compute_feature("f.out_cnt_60m", cur_card, session) == 3
    assert compute_feature("f.out_count_10m", cur_card, session) == 3
    assert compute_feature("f.out_sum_30m", cur_card, session) == 2400
    assert compute_feature("f.out_sum_30m_inc", cur_card, session) == 3900  # includes current!

    cur_mfs = {
        "seq": 7,
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T22:05:00+06:00",
        "_parsed_ts": datetime.fromisoformat("2026-12-10T22:05:00+06:00"),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 500,
        "agent_id": "AG-2",
        "geo": "Rajshahi",
    }
    assert compute_feature("f.agents_90m", cur_mfs, session) == 2  # AG-1 + AG-2 (current included)
    assert compute_builtin_fact("txn.geo_is_home", cur_mfs, session) is False
    assert compute_builtin_fact("txn.hour", cur_mfs, session) == 22

    cur_tr = {
        "seq": 8,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:05:00+06:00",
        "_parsed_ts": datetime.fromisoformat("2026-12-10T22:05:00+06:00"),
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": 300,
        "counterparty": {"account_id": "X-1", "first_seen": "2026-12-01"},
    }
    assert compute_feature("f.payers_60m", cur_tr, session) == 1  # A-2 only
    assert compute_feature("f.cp_senders_30m", cur_tr, session) == 2  # A-2 + A-1 (current included)
    assert compute_feature("f.senders_15m", cur_tr, session) == 2
    assert compute_feature("f.senders_to_cp_60m", cur_tr, session) == 2
    assert compute_builtin_fact("counterparty.first_seen_days", cur_tr, session) == 9


@pytest.mark.anyio
async def test_bank_pipeline_internal_hold_frozen_credit_and_cors() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # CORS check
        r_cors = await client.options(
            "/decide",
            headers={"Origin": "https://example.com", "Access-Control-Request-Method": "POST"},
        )
        assert r_cors.status_code == 200
        assert r_cors.headers.get("access-control-allow-origin") in ("*", "https://example.com")

        sid = "S-AUDIT-PIPE"
        await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 1,
                "ts": "2026-12-10T22:00:00+06:00",
                "received_at": "2026-12-10T22:00:00+06:00",
                "type": "SESSION_START",
                "config": {
                    "night_start": "2026-12-10T22:00:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 5,
                    "gap_timeout_ms": 1500,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                        {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-CF",
                                "priority": 5,
                                "enabled": True,
                                "text": "If confirmed fraud on the payee is true, then decline it as mule activity, freeze the account, and don't check any further rules.",
                            },
                            {
                                "id": "R-HOLD-INT",
                                "priority": 10,
                                "enabled": True,
                                "text": "If the amount is 2000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
                            },
                        ],
                    },
                },
            },
        )

        # seq 2: INTERNAL transfer A-1 -> A-2 for 2000 (HOLD: A-1=8000, A-2 still 1000!)
        r2 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "TRANSFER",
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 2000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-2", "bank": "Byte City", "name": "C2", "first_seen": None},
            },
        )
        b2 = r2.json()
        assert b2["decision"] == "HOLD"
        assert b2["balance_after"] == 8000
        assert "event.amount" not in b2["facts"]
        assert "counterparty.confirmed_fraud" in b2["facts"]
        assert isinstance(b2["explanation"], str) and len(b2["explanation"]) > 0

        # seq 3: ANALYST_VERDICT LEGIT on seq 2 -> credits A-2 to 3000!
        await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 3,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "LEGIT",
            },
        )
        # Verify A-2 balance is now 3000 via a 500 bill pay -> balance_after = 2500
        r4 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 4,
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "type": "BILL_PAY",
                "customer": _cust("C-2"),
                "account_id": "A-2",
                "amount": 500,
                "biller_category": "GAS",
            },
        )
        assert r4.json()["balance_after"] == 2500

        # seq 5: TRANSFER A-1 -> X-FRAUD (2000 -> HOLD), then seq 6 FRAUD verdict -> releases 2000 & sets confirmed_fraud
        await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 5,
                "ts": "2026-12-10T22:04:00+06:00",
                "received_at": "2026-12-10T22:04:00+06:00",
                "type": "TRANSFER",
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 2000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-FRAUD", "bank": "Other", "name": "Bad", "first_seen": None},
            },
        )
        await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 6,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 5,
                "verdict": "FRAUD",
            },
        )

        # seq 7: Another transfer to X-FRAUD -> counterparty.confirmed_fraud is true -> DECLINE + FREEZE!
        r7 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 7,
                "ts": "2026-12-10T22:06:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "type": "TRANSFER",
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-FRAUD", "bank": "Other", "name": "Bad", "first_seen": None},
            },
        )
        b7 = r7.json()
        assert b7["decision"] == "DECLINE"
        assert b7["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert b7["balance_after"] == 8000
        assert b7["facts"]["counterparty.confirmed_fraud"] is True

        # seq 8: SALARY_CREDIT into frozen A-1 -> APPROVE and credits 5000 (balance_after = 13000)
        r8 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 8,
                "ts": "2026-12-10T22:07:00+06:00",
                "received_at": "2026-12-10T22:07:00+06:00",
                "type": "SALARY_CREDIT",
                "customer": _cust("C-1"),
                "account_id": "A-1",
                "amount": 5000,
                "source": "Employer",
            },
        )
        b8 = r8.json()
        assert b8["decision"] == "APPROVE"
        assert b8["reason_codes"] == ["NONE"]
        assert b8["balance_after"] == 13000
        assert isinstance(b8["explanation"], str) and len(b8["explanation"]) > 0


def test_dockerfile_single_worker() -> None:
    dockerfile_text = (Path(__file__).parent / "Dockerfile").read_text(encoding="utf-8")
    assert "--workers 1" in dockerfile_text
