from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

NIGHT_0_PATH = Path(__file__).parent / "problem_set" / "Night_Watch_Night_0.json"


def _fmt_ms(seconds: float) -> str:
    return f"{seconds * 1000:.1f} ms"


def _check_body_fields(actual: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        if actual.get(key) != expected.get(key):
            errors.append(f"{key}: got {actual.get(key)!r}, expected {expected.get(key)!r}")
    if "balance_after" in expected:
        if actual.get("balance_after") != expected.get("balance_after"):
            errors.append(
                f"balance_after: got {actual.get('balance_after')!r}, expected {expected.get('balance_after')!r}"
            )
    if "facts" in expected:
        if actual.get("facts") != expected.get("facts"):
            errors.append(f"facts: got {actual.get('facts')!r}, expected {expected.get('facts')!r}")
    return errors


async def run_simulation(base_url: str) -> int:
    passed = 0
    failed = 0

    def report(ok: bool, label: str, elapsed: float, detail: str = "") -> None:
        nonlocal passed, failed
        tag = "[PASS]" if ok else "[FAIL]"
        if ok:
            passed += 1
        else:
            failed += 1
        suffix = f" -- {detail}" if detail else ""
        print(f"  {tag} {label} ({_fmt_ms(elapsed)}){suffix}")

    print(f"=== Night Watch Live Grader Simulation -> {base_url} ===\n")

    async with httpx.AsyncClient(base_url=base_url, timeout=10.0, trust_env=False) as client:
        # 1. GET /health
        print("1. Health Check")
        t0 = time.perf_counter()
        try:
            r = await client.get("/health")
            dt = time.perf_counter() - t0
            ok = r.status_code == 200 and r.json() == {"status": "ok"}
            report(ok, "GET /health", dt, f"status={r.status_code}, body={r.text}")
        except Exception as exc:
            report(False, "GET /health", time.perf_counter() - t0, f"exception={exc}")
            return 1

        # 2. Full replay of Night_Watch_Night_0.json (with [4, 3] OOO wave)
        if NIGHT_0_PATH.exists():
            print("\n2. Night 0 Replay (Night_Watch_Night_0.json, OOO wave [4, 3])")
            night0 = json.loads(NIGHT_0_PATH.read_text(encoding="utf-8"))
            deliveries = night0["deliveries"]
            # Use a unique session_id per simulation run so the script is repeatable against a live server
            run_tag = int(time.time() * 1000)
            night0_sid = f"S-014-{run_tag}"
            seq6_event: dict[str, Any] | None = None
            seq6_expected_body: dict[str, Any] | None = None

            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d["wave"] == "ooo":
                    block_id = d.get("block")
                    ooo_group = []
                    while (
                        i < len(deliveries)
                        and deliveries[i]["wave"] == "ooo"
                        and deliveries[i].get("block") == block_id
                    ):
                        ev = dict(deliveries[i]["event"])
                        ev["session_id"] = night0_sid
                        ooo_group.append((deliveries[i], ev))
                        i += 1

                    by_seq = {ev["seq"]: (item, ev) for item, ev in ooo_group}

                    async def post_ooo(seq_num: int, delay_s: float):
                        item, ev = by_seq[seq_num]
                        if delay_s > 0:
                            await asyncio.sleep(delay_s)
                        ts0 = time.perf_counter()
                        resp = await client.post("/decide", json=ev)
                        return item, ev, resp, time.perf_counter() - ts0

                    # Explicitly send seq 4 before seq 3
                    results = await asyncio.gather(
                        post_ooo(4, 0.0),
                        post_ooo(3, 0.03),
                    )
                    for item, ev, resp, dt in results:
                        errs = []
                        if resp.status_code != item["status"]:
                            errs.append(f"status {resp.status_code} != {item['status']}")
                        else:
                            errs.extend(_check_body_fields(resp.json(), item["body"]))
                        report(
                            len(errs) == 0,
                            f"seq={ev['seq']} ({ev['type']}, OOO)",
                            dt,
                            "; ".join(errs) if errs else f"decision={resp.json()['decision']}",
                        )
                else:
                    ev = dict(d["event"])
                    ev["session_id"] = night0_sid
                    if ev["seq"] == 6:
                        seq6_event = ev
                        seq6_expected_body = d["body"]
                    ts0 = time.perf_counter()
                    resp = await client.post("/decide", json=ev)
                    dt = time.perf_counter() - ts0
                    errs = []
                    if resp.status_code != d["status"]:
                        errs.append(f"status {resp.status_code} != {d['status']}")
                    else:
                        errs.extend(_check_body_fields(resp.json(), d["body"]))
                    report(
                        len(errs) == 0,
                        f"seq={ev['seq']} ({ev['type']})",
                        dt,
                        "; ".join(errs) if errs else f"decision={resp.json()['decision']}",
                    )
                    i += 1

            # 3. Duplicate replay test (seq 6)
            print("\n3. Duplicate Replay / Idempotency Test (re-sending seq=6)")
            assert seq6_event is not None and seq6_expected_body is not None
            t0 = time.perf_counter()
            dup_resp = await client.post("/decide", json=seq6_event)
            dt = time.perf_counter() - t0
            errs = []
            if dup_resp.status_code != 200:
                errs.append(f"status {dup_resp.status_code} != 200")
            else:
                errs.extend(_check_body_fields(dup_resp.json(), seq6_expected_body))
            report(
                len(errs) == 0,
                "Duplicate seq=6 (TRANSFER)",
                dt,
                "; ".join(errs) if errs else f"cached decision={dup_resp.json()['decision']}, balance_after={dup_resp.json()['balance_after']}",
            )
        else:
            run_tag = int(time.time() * 1000)
            print("\n2-3. [SKIPPED] Night_Watch_Night_0.json not found")

        # 4. Gap timeout test (>1.5s wait, then 409 STALE_SEQ)
        print("\n4. Gap Timeout & STALE_SEQ Test (gap_timeout_ms=1500)")
        gap_sid = f"S-SIM-GAP-{run_tag}"
        t0 = time.perf_counter()
        r_gs = await client.post(
            "/decide",
            json={
                "session_id": gap_sid,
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
        report(r_gs.status_code == 200, "Gap session SESSION_START (seq=1)", time.perf_counter() - t0)

        # Skip seq 2, send seq 3
        t0 = time.perf_counter()
        r_g3 = await client.post(
            "/decide",
            json={
                "session_id": gap_sid,
                "seq": 3,
                "ts": "2026-12-10T22:05:00+06:00",
                "received_at": "2026-12-10T22:05:00+06:00",
                "type": "SESSION_END",
            },
        )
        dt_gap = time.perf_counter() - t0
        ok_gap = r_g3.status_code == 200 and r_g3.json().get("decision") == "ACK" and dt_gap >= 1.45
        report(ok_gap, "Skipped seq=2 -> seq=3 (SESSION_END) after gap timeout", dt_gap, f"status={r_g3.status_code}")

        # Late arrival of seq 2 -> 409 STALE_SEQ
        t0 = time.perf_counter()
        r_g2 = await client.post(
            "/decide",
            json={
                "session_id": gap_sid,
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
        dt_stale = time.perf_counter() - t0
        ok_stale = r_g2.status_code == 409 and r_g2.json() == {"error": "STALE_SEQ"}
        report(ok_stale, "Late seq=2 rejected as STALE_SEQ", dt_stale, f"status={r_g2.status_code}, body={r_g2.text}")

        # 5. Concurrent burst test (10 simultaneous transfers)
        print("\n5. Concurrent Burst Test (10 simultaneous TRANSFERs of 1000 Taka, balance=5000)")
        burst_sid = f"S-SIM-BURST-{run_tag}"
        t0 = time.perf_counter()
        r_bs = await client.post(
            "/decide",
            json={
                "session_id": burst_sid,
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
        report(r_bs.status_code == 200, "Burst session SESSION_START (seq=1)", time.perf_counter() - t0)

        cust = {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 5000,
            "home_geo": "Dhaka",
        }

        async def send_transfer(seq_num: int):
            return await client.post(
                "/decide",
                json={
                    "session_id": burst_sid,
                    "seq": seq_num,
                    "ts": f"2026-12-10T22:00:{seq_num:02d}+06:00",
                    "received_at": f"2026-12-10T22:00:{seq_num:02d}+06:00",
                    "type": "TRANSFER",
                    "customer": cust,
                    "account_id": "A-1",
                    "amount": 1000,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {
                        "account_id": "X-1",
                        "bank": "Bank",
                        "name": "Payee",
                        "first_seen": "2026-01-01",
                    },
                },
            )

        t0 = time.perf_counter()
        burst_resps = await asyncio.gather(*(send_transfer(s) for s in range(2, 12)))
        dt_burst = time.perf_counter() - t0

        decisions = [r.json().get("decision") for r in burst_resps]
        balances = [r.json().get("balance_after") for r in burst_resps]
        ok_burst = (
            all(r.status_code == 200 for r in burst_resps)
            and decisions.count("APPROVE") == 5
            and decisions.count("DECLINE") == 5
            and all(b is not None and b >= 0 for b in balances)
            and balances[-1] == 0
        )
        report(
            ok_burst,
            "10 simultaneous TRANSFERs",
            dt_burst,
            f"APPROVE={decisions.count('APPROVE')}, DECLINE={decisions.count('DECLINE')}, final_balance={balances[-1]}",
        )

    print(f"\n=== Summary: {passed} passed, {failed} failed ===")
    return 0 if failed == 0 else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Night Watch live grader simulator")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="Base URL of the running Night Watch server (default: http://127.0.0.1:8000)",
    )
    args = parser.parse_args()
    sys.exit(asyncio.run(run_simulation(args.url)))


if __name__ == "__main__":
    main()
