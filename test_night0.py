from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.main import app


NIGHT_0_PATH = Path(__file__).parent / "problem_set" / "Night_Watch_Night_0.json"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _assert_response_matches(actual: dict, expected: dict) -> None:
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        assert actual[key] == expected[key], f"Mismatch on {key}: {actual[key]} != {expected[key]}"

    if "balance_after" in expected:
        assert actual.get("balance_after") == expected["balance_after"], (
            f"Mismatch on balance_after: {actual.get('balance_after')} != {expected['balance_after']}"
        )
        assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0
    else:
        assert actual.get("balance_after") is None

    if "facts" in expected:
        assert actual.get("facts") == expected["facts"], (
            f"Mismatch on facts: {actual.get('facts')} != {expected['facts']}"
        )


@pytest.mark.anyio
async def test_health() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


@pytest.mark.anyio
@pytest.mark.skipif(not NIGHT_0_PATH.exists(), reason="Night_Watch_Night_0.json not present")
async def test_night_0_replay_with_ooo_wave() -> None:
    data = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "ooo":
                # Collect contiguous ooo block
                block_id = d.get("block")
                ooo_group = []
                while (
                    i < len(deliveries)
                    and deliveries[i]["wave"] == "ooo"
                    and deliveries[i].get("block") == block_id
                ):
                    ooo_group.append(deliveries[i])
                    i += 1

                # Night 0 waves[0].order is [4, 3]: send seq 4 first, then seq 3 30ms later
                by_seq = {item["event"]["seq"]: item for item in ooo_group}
                order = [4, 3]

                async def send_delayed(item: dict, delay_s: float):
                    if delay_s > 0:
                        await asyncio.sleep(delay_s)
                    r = await client.post("/decide", json=item["event"])
                    return item, r

                results = await asyncio.gather(
                    send_delayed(by_seq[order[0]], 0.0),
                    send_delayed(by_seq[order[1]], 0.03),
                )
                for item, resp in results:
                    assert resp.status_code == item["status"]
                    _assert_response_matches(resp.json(), item["body"])
            else:
                resp = await client.post("/decide", json=d["event"])
                assert resp.status_code == d["status"]
                _assert_response_matches(resp.json(), d["body"])
                i += 1


@pytest.mark.anyio
async def test_idempotency_and_payload_mismatch() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-IDEMP-01"
        r1 = await client.post(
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
                    "hold_capacity_per_hour": 2,
                    "gap_timeout_ms": 200,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 10000}
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    },
                },
            },
        )
        assert r1.status_code == 200

        ev2 = {
            "session_id": sid,
            "seq": 2,
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:01+06:00",
            "type": "BILL_PAY",
            "customer": {
                "id": "C-1",
                "segment": "SALARIED",
                "age_band": "26-35",
                "account_age_days": 100,
                "last_active_days": 1,
                "avg_monthly_out": 5000,
                "home_geo": "Dhaka",
            },
            "account_id": "A-1",
            "amount": 1000,
            "biller_category": "ELECTRICITY",
        }
        res2 = await client.post("/decide", json=ev2)
        assert res2.status_code == 200
        assert res2.json()["balance_after"] == 9000

        # Duplicate seq 2 with identical payload -> exact cached response (balance still 9000)
        res2_dup = await client.post("/decide", json=ev2)
        assert res2_dup.status_code == 200
        assert res2_dup.json() == res2.json()

        # Duplicate seq 2 with different payload -> 409 PAYLOAD_MISMATCH
        ev2_bad = dict(ev2, amount=2000)
        res2_bad = await client.post("/decide", json=ev2_bad)
        assert res2_bad.status_code == 409
        assert res2_bad.json() == {"error": "PAYLOAD_MISMATCH"}


@pytest.mark.anyio
async def test_gap_timeout_and_stale_seq() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-GAP-01"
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
                    "hold_capacity_per_hour": 2,
                    "gap_timeout_ms": 150,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 10000}
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    },
                },
            },
        )

        # Send seq 3 while seq 2 is dropped -> waits 150ms, skips seq 2, processes seq 3
        r3 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 3,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r3.status_code == 200
        assert r3.json()["decision"] == "ACK"

        # Late arrival of seq 2 -> 409 STALE_SEQ
        r2_late = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:06:00+06:00",
                "type": "SIM_SWAP",
                "customer": {
                    "id": "C-1",
                    "segment": "SALARIED",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 5000,
                    "home_geo": "Dhaka",
                },
            },
        )
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}


@pytest.mark.anyio
async def test_validation_errors_do_not_consume_seq() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Malformed JSON
        r_mal = await client.post("/decide", content="{bad", headers={"content-type": "application/json"})
        assert r_mal.status_code == 400
        assert r_mal.json() == {"error": "MALFORMED_JSON"}

        # Unknown session
        r_us = await client.post(
            "/decide",
            json={
                "session_id": "S-NOPE",
                "seq": 2,
                "ts": "2026-12-10T22:00:00+06:00",
                "received_at": "2026-12-10T22:00:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r_us.status_code == 400
        assert r_us.json() == {"error": "UNKNOWN_SESSION"}

        sid = "S-VAL-01"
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
                    "hold_capacity_per_hour": 2,
                    "gap_timeout_ms": 200,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 5000}
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    },
                },
            },
        )

        # UNKNOWN_TYPE
        r_ut = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "MAGIC_EVENT",
            },
        )
        assert r_ut.status_code == 400
        assert r_ut.json() == {"error": "UNKNOWN_TYPE"}

        # INVALID_FIELD (boolean amount)
        r_inv = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": {
                    "id": "C-1",
                    "segment": "SALARIED",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 5000,
                    "home_geo": "Dhaka",
                },
                "account_id": "A-1",
                "amount": True,
                "biller_category": "GAS",
            },
        )
        assert r_inv.status_code == 400
        assert r_inv.json() == {"error": "INVALID_FIELD"}

        # UNKNOWN_ACCOUNT
        r_ua = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "BILL_PAY",
                "customer": {
                    "id": "C-1",
                    "segment": "SALARIED",
                    "age_band": "26-35",
                    "account_age_days": 100,
                    "last_active_days": 1,
                    "avg_monthly_out": 5000,
                    "home_geo": "Dhaka",
                },
                "account_id": "A-999",
                "amount": 100,
                "biller_category": "GAS",
            },
        )
        assert r_ua.status_code == 400
        assert r_ua.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Valid seq 2 still works because 400s did not consume seq 2!
        r_ok = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "SESSION_END",
            },
        )
        assert r_ok.status_code == 200


@pytest.mark.anyio
async def test_concurrency_burst_and_bank_mechanics() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-BURST-01"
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
                    "hold_capacity_per_hour": 1,
                    "gap_timeout_ms": 1500,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 5000},
                        {"account_id": "A-2", "customer_id": "C-2", "balance": 1000},
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-HOLD-1",
                                "priority": 10,
                                "enabled": True,
                                "text": 'If the memo contains any of these, ignoring case: "scam", then hold it for the analysts as a social engineering scam, and keep checking the rest.',
                            }
                        ],
                    },
                },
            },
        )

        cust = {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 5000,
            "home_geo": "Dhaka",
        }

        # Burst of 10 concurrent BILL_PAY events of 1000 Taka each (balance is 5000)
        async def send_bill(seq_num: int):
            return await client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": seq_num,
                    "ts": f"2026-12-10T22:00:{seq_num:02d}+06:00",
                    "received_at": f"2026-12-10T22:00:{seq_num:02d}+06:00",
                    "type": "BILL_PAY",
                    "customer": cust,
                    "account_id": "A-1",
                    "amount": 1000,
                    "biller_category": "ELECTRICITY",
                },
            )

        responses = await asyncio.gather(*(send_bill(s) for s in range(2, 12)))
        decisions = [r.json()["decision"] for r in responses]
        assert decisions.count("APPROVE") == 5
        assert decisions.count("DECLINE") == 5
        assert all(
            r.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            for r in responses
            if r.json()["decision"] == "DECLINE"
        )
        assert responses[-1].json()["balance_after"] == 0

        # Salary credit restores 2000 Taka
        r_sal = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 12,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "SALARY_CREDIT",
                "customer": cust,
                "account_id": "A-1",
                "amount": 2000,
                "source": "ACME Corp",
            },
        )
        assert r_sal.status_code == 200
        assert r_sal.json()["balance_after"] == 2000

        # Hold capacity test: seq 13 triggers HOLD (capacity 1 used), seq 14 -> HOLD_CAPACITY_EXCEEDED
        r_hold = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 13,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "TRANSFER",
                "customer": cust,
                "account_id": "A-1",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-99",
                    "bank": "Bank",
                    "name": "Bob",
                    "first_seen": None,
                },
                "memo": "SCAM prize",
            },
        )
        assert r_hold.json()["decision"] == "HOLD"
        assert r_hold.json()["balance_after"] == 1500

        r_over = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 14,
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "type": "TRANSFER",
                "customer": cust,
                "account_id": "A-1",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-99",
                    "bank": "Bank",
                    "name": "Bob",
                    "first_seen": None,
                },
                "memo": "scam 2",
            },
        )
        assert r_over.json()["decision"] == "APPROVE"
        assert r_over.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r_over.json()["matched_rules"] == ["R-HOLD-1"]
        assert r_over.json()["balance_after"] == 1000

        # Analyst verdict FRAUD on seq 13 releases 500 Taka
        r_ver = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 15,
                "ts": "2026-12-10T22:04:00+06:00",
                "received_at": "2026-12-10T22:04:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 13,
                "verdict": "FRAUD",
            },
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["decision"] == "ACK"


@pytest.mark.anyio
async def test_rule_engine_edge_cases_and_freeze() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        sid = "S-RULE-EDGE-01"
        cust = {
            "id": "C-1",
            "segment": "ELDERLY",
            "age_band": "60+",
            "account_age_days": 500,
            "last_active_days": 2,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        }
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
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 50000}
                    ],
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {
                                "id": "R-TYPE",
                                "priority": 10,
                                "enabled": True,
                                "text": "If whether the payee is new is equal to the number 1, then decline it as an account takeover, and don't check any further rules.",
                            },
                            {
                                "id": "R-DISABLED",
                                "priority": 5,
                                "enabled": False,
                                "text": "If the account balance is 100 or more, then decline it as mule activity, and don't check any further rules.",
                            },
                            {
                                "id": "R-FREEZE",
                                "priority": 20,
                                "enabled": True,
                                "text": "If it is not the case that the memo is missing or null and the amount is 20000 Taka or more, then decline it as a social engineering scam, freeze the account, and don't check any further rules.",
                            },
                        ],
                    },
                },
            },
        )

        # Bad RULES_UPDATE -> 422 COMPILATION_FAILED, takes seq 2, keeps R-1
        r_bad = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-BAD-1",
                            "priority": 1,
                            "enabled": True,
                            "text": "gibberish rule without outcome",
                        }
                    ],
                },
            },
        )
        assert r_bad.status_code == 422
        assert r_bad.json() == {"error": "COMPILATION_FAILED"}

        # Duplicate of failed RULES_UPDATE returns same 422
        r_bad_dup = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 2,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-BAD-1",
                            "priority": 1,
                            "enabled": True,
                            "text": "gibberish rule without outcome",
                        }
                    ],
                },
            },
        )
        assert r_bad_dup.status_code == 422

        # seq 3: R-TYPE does not match (boolean != int 1); R-DISABLED excluded from facts; R-FREEZE matches & freezes
        r3 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 3,
                "ts": "2026-12-10T22:02:00+06:00",
                "received_at": "2026-12-10T22:02:00+06:00",
                "type": "TRANSFER",
                "customer": cust,
                "account_id": "A-1",
                "amount": 25000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-1",
                    "bank": "Bank",
                    "name": "Alice",
                    "first_seen": None,
                },
                "memo": "help",
            },
        )
        assert r3.status_code == 200
        body3 = r3.json()
        assert body3["decision"] == "DECLINE"
        assert body3["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM"]
        assert body3["matched_rules"] == ["R-FREEZE"]
        assert body3["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert body3["balance_after"] == 50000
        assert "account.balance" not in body3["facts"]
        assert body3["facts"] == {"counterparty.is_new": True}

        # seq 4: subsequent money-out on frozen account -> ACCOUNT_FROZEN
        r4 = await client.post(
            "/decide",
            json={
                "session_id": sid,
                "seq": 4,
                "ts": "2026-12-10T22:03:00+06:00",
                "received_at": "2026-12-10T22:03:00+06:00",
                "type": "BILL_PAY",
                "customer": cust,
                "account_id": "A-1",
                "amount": 500,
                "biller_category": "GAS",
            },
        )
        assert r4.status_code == 200
        assert r4.json()["decision"] == "DECLINE"
        assert r4.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r4.json()["balance_after"] == 50000

