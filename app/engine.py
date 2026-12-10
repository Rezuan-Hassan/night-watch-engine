from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any

from app.features import compute_all_facts_for_event
from app.models import (
    AccountState,
    CompiledRuleset,
    DHAKA_TZ,
    HoldRecord,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    MONEY_TYPES,
    PendingSeq,
    SessionState,
    VALID_DECISIONS,
    VALID_REASONS,
)
from app.rule_compiler import CompilationError, compile_ruleset
from app.rule_evaluator import evaluate_ruleset
from app.validator import ValidationError, validate_event


def _canonical_json(obj: dict[str, Any]) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _ack_response() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _format_fact_val(val: Any) -> str:
    if val is None:
        return "null"
    if type(val) is bool:
        return "true" if val else "false"
    return str(val)


class NightWatchEngine:
    def __init__(self) -> None:
        self.sessions: dict[str, SessionState] = {}
        self._sessions_lock = asyncio.Lock()

    async def handle_event(self, event: Any) -> tuple[int, dict[str, Any]]:
        try:
            session = validate_event(event, self.sessions)
        except ValidationError as err:
            return err.status_code, {"error": err.error_code}

        canonical = _canonical_json(event)
        ev_type = event["type"]
        seq = event["seq"]
        session_id = event["session_id"]

        if ev_type == "SESSION_START":
            return await self._handle_session_start(session_id, seq, event, canonical)

        assert session is not None
        async with session.lock:
            # 1. Duplicate check (already processed)
            if seq in session.processed:
                stored_canonical, status, body = session.processed[seq]
                if canonical == stored_canonical:
                    return status, body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Stale seq check (skipped due to gap timeout)
            if seq < session.next_expected_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Duplicate check (currently buffered OOO)
            if seq in session.pending:
                pend = session.pending[seq]
                if canonical != pend.canonical_payload:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                # Wait for the original buffered request to finish
                wait_event = pend.ready_event
            elif seq > session.next_expected_seq:
                # Buffer out-of-order event
                pend = PendingSeq(seq=seq, canonical_payload=canonical, event=event)
                session.pending[seq] = pend
                self._ensure_gap_timer(session)
                wait_event = pend.ready_event
            else:
                # seq == session.next_expected_seq: process immediately!
                self._cancel_gap_timer(session)
                status, body = self._process_in_order(session, event, canonical)
                self._drain_contiguous(session)
                return status, body

        # Wait outside session.lock for our buffered event to be processed
        await wait_event.wait()
        assert pend.result is not None
        return pend.result

    async def _handle_session_start(
        self,
        session_id: str,
        seq: int,
        event: dict[str, Any],
        canonical: str,
    ) -> tuple[int, dict[str, Any]]:
        async with self._sessions_lock:
            existing = self.sessions.get(session_id)
            if existing is not None:
                async with existing.lock:
                    if seq in existing.processed:
                        stored_canonical, status, body = existing.processed[seq]
                        if canonical == stored_canonical:
                            return status, body
                        return 409, {"error": "PAYLOAD_MISMATCH"}

            cfg = event["config"]
            accounts = {
                acc["account_id"]: AccountState(
                    account_id=acc["account_id"],
                    customer_id=acc["customer_id"],
                    balance=acc["balance"],
                )
                for acc in cfg["accounts"]
            }

            ruleset: CompiledRuleset
            compile_failed = False
            try:
                ruleset = compile_ruleset(cfg["rules"])
            except CompilationError:
                compile_failed = True
                def_obj = cfg["rules"].get("default", {})
                def_dec = def_obj.get("decision", "APPROVE")
                def_rsn = def_obj.get("reason", "NONE")
                if def_dec not in VALID_DECISIONS:
                    def_dec = "APPROVE"
                if def_rsn not in VALID_REASONS:
                    def_rsn = "NONE"
                ruleset = CompiledRuleset(
                    version=str(cfg["rules"].get("version", "")),
                    default_decision=def_dec,
                    default_reason=def_rsn,
                    rules=[],
                )

            session = SessionState(
                session_id=session_id,
                night_start=datetime.fromisoformat(cfg["night_start"]),
                night_end=datetime.fromisoformat(cfg["night_end"]),
                hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                gap_timeout_ms=cfg["gap_timeout_ms"],
                accounts=accounts,
                ruleset=ruleset,
                next_expected_seq=2,
            )

            if compile_failed:
                res = (422, {"error": "COMPILATION_FAILED"})
            else:
                res = (200, _ack_response())

            session.processed[seq] = (canonical, res[0], res[1])
            if not compile_failed:
                event["_parsed_ts"] = datetime.fromisoformat(event["ts"])
                session.history.append(event)
                session.events_by_seq[seq] = event

            self.sessions[session_id] = session
            return res

    def _ensure_gap_timer(self, session: SessionState) -> None:
        if session.gap_timer_seq == session.next_expected_seq and session.gap_timer_task is not None:
            return
        self._cancel_gap_timer(session)
        target_seq = session.next_expected_seq
        session.gap_timer_seq = target_seq
        session.gap_timer_task = asyncio.create_task(
            self._gap_timeout_worker(session, target_seq)
        )

    def _cancel_gap_timer(self, session: SessionState) -> None:
        if session.gap_timer_task is not None:
            session.gap_timer_task.cancel()
            session.gap_timer_task = None
            session.gap_timer_seq = None

    async def _gap_timeout_worker(self, session: SessionState, target_seq: int) -> None:
        try:
            await asyncio.sleep(session.gap_timeout_ms / 1000.0)
        except asyncio.CancelledError:
            return

        async with session.lock:
            if session.next_expected_seq != target_seq or not session.pending:
                return
            # Skip missing seqs up to the smallest buffered seq
            session.next_expected_seq = min(session.pending.keys())
            session.gap_timer_task = None
            session.gap_timer_seq = None
            self._drain_contiguous(session)

    def _drain_contiguous(self, session: SessionState) -> None:
        while session.next_expected_seq in session.pending:
            pend = session.pending.pop(session.next_expected_seq)
            status, body = self._process_in_order(
                session, pend.event, pend.canonical_payload
            )
            pend.result = (status, body)
            pend.ready_event.set()

        if session.pending:
            self._ensure_gap_timer(session)
        else:
            self._cancel_gap_timer(session)

    def _process_in_order(
        self,
        session: SessionState,
        event: dict[str, Any],
        canonical: str,
    ) -> tuple[int, dict[str, Any]]:
        seq = event["seq"]
        ev_type = event["type"]
        event["_parsed_ts"] = datetime.fromisoformat(event["ts"])

        if ev_type == "RULES_UPDATE":
            try:
                new_ruleset = compile_ruleset(event["rules"])
                session.ruleset = new_ruleset
                status, body = 200, _ack_response()
                session.history.append(event)
                session.events_by_seq[seq] = event
            except CompilationError:
                # Previous ruleset stays in force; 422 takes seq's turn
                status, body = 422, {"error": "COMPILATION_FAILED"}

            session.processed[seq] = (canonical, status, body)
            session.next_expected_seq = seq + 1
            return status, body

        if ev_type == "ANALYST_VERDICT":
            self._apply_analyst_verdict(session, event)
            status, body = 200, _ack_response()
        elif ev_type in MONEY_TYPES:
            status, body = 200, self._run_money_pipeline(session, event)
        else:
            # LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, SESSION_END
            status, body = 200, _ack_response()

        session.history.append(event)
        session.events_by_seq[seq] = event
        session.processed[seq] = (canonical, status, body)
        session.next_expected_seq = seq + 1
        return status, body

    def _apply_analyst_verdict(
        self, session: SessionState, event: dict[str, Any]
    ) -> None:
        ref_seq = event["ref_seq"]
        verdict = event["verdict"]

        hold = session.holds.get(ref_seq)
        if hold is not None and not hold.resolved:
            hold.resolved = True
            if verdict == "FRAUD":
                session.accounts[hold.account_id].balance += hold.amount
            elif verdict == "LEGIT":
                if hold.receiving_account_id is not None:
                    session.accounts[hold.receiving_account_id].balance += hold.amount

        ref_event = session.events_by_seq.get(ref_seq)
        if (
            verdict == "FRAUD"
            and ref_event is not None
            and ref_event["type"] == "TRANSFER"
        ):
            session.confirmed_fraud_payees.add(ref_event["counterparty"]["account_id"])

    def _run_money_pipeline(
        self, session: SessionState, event: dict[str, Any]
    ) -> dict[str, Any]:
        ev_type = event["type"]
        seq = event["seq"]
        account_id = event["account_id"]
        amount = event["amount"]
        account = session.accounts[account_id]

        # Step 1: Money coming in
        if ev_type in MONEY_IN_TYPES:
            account.balance += amount
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": account.balance,
                "explanation": f"APPROVE {ev_type} of {amount} Taka; credited to {account_id}.",
            }

        # Money-out events (Steps 2-7)
        # Step 2: Frozen account
        if account.frozen:
            return {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": account.balance,
                "explanation": f"DECLINE {ev_type} because account {account_id} is frozen.",
            }

        # Step 3: Insufficient funds
        if account.balance < amount:
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": account.balance,
                "explanation": f"DECLINE {ev_type} because available balance {account.balance} is less than {amount}.",
            }

        # Step 4: Rule engine
        assert session.ruleset is not None
        referenced_facts: set[str] = set()
        for rule in session.ruleset.rules:
            if rule.enabled:
                referenced_facts |= rule.referenced_facts

        facts_lookup, response_facts = compute_all_facts_for_event(
            event, session, referenced_facts
        )
        decision, reason_codes, matched_rules, freeze = evaluate_ruleset(
            session.ruleset, facts_lookup
        )

        # Step 5: Hold capacity
        if decision == "HOLD":
            hour_key = event["_parsed_ts"].astimezone(DHAKA_TZ).strftime("%Y-%m-%dT%H")
            used = session.holds_per_hour.get(hour_key, 0)
            if used >= session.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                session.holds_per_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            account.frozen = True

        # Step 7: Apply money effect
        if decision == "APPROVE":
            account.balance -= amount
            if ev_type == "TRANSFER" and event["rail"] == "INTERNAL":
                recv_id = event["counterparty"]["account_id"]
                session.accounts[recv_id].balance += amount
        elif decision == "HOLD":
            account.balance -= amount
            recv_id = (
                event["counterparty"]["account_id"]
                if (ev_type == "TRANSFER" and event["rail"] == "INTERNAL")
                else None
            )
            session.holds[seq] = HoldRecord(
                seq=seq,
                event_type=ev_type,
                account_id=account_id,
                amount=amount,
                receiving_account_id=recv_id,
            )

        rule_part = ", ".join(matched_rules) if matched_rules else "default"
        reason_part = ", ".join(reason_codes)
        facts_part = ", ".join(
            f"{k}={_format_fact_val(v)}" for k, v in response_facts.items()
        )
        explanation = (
            f"{decision} by {rule_part} ({reason_part}); facts: {facts_part}."
            if facts_part
            else f"{decision} by {rule_part} ({reason_part})."
        )

        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": account.balance,
            "facts": response_facts,
            "explanation": explanation,
        }
