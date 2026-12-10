from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

DHAKA_TZ = timezone(timedelta(hours=6))

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

ALL_EVENT_TYPES = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
})

VALID_RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
VALID_ENTRY_MODES = frozenset({"ONLINE", "POS"})
VALID_VERDICTS = frozenset({"FRAUD", "LEGIT"})
VALID_SEGMENTS = frozenset({
    "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"
})
VALID_AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
VALID_DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
VALID_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    decision: str
    reason: str
    freeze: bool
    stop: bool
    referenced_facts: set[str] = field(default_factory=set)


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]  # Already sorted by (priority, id)


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int
    frozen: bool = False


@dataclass
class HoldRecord:
    seq: int
    event_type: str
    account_id: str
    amount: int
    receiving_account_id: Optional[str] = None
    resolved: bool = False


@dataclass
class PendingSeq:
    seq: int
    canonical_payload: str
    event: dict[str, Any]
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)
    result: Optional[tuple[int, dict[str, Any]]] = None


@dataclass
class SessionState:
    session_id: str
    night_start: datetime
    night_end: datetime
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    accounts: dict[str, AccountState]
    ruleset: Optional[CompiledRuleset]
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    next_expected_seq: int = 2
    # Maps seq -> (canonical_payload, status_code, response_body)
    processed: dict[int, tuple[str, int, dict[str, Any]]] = field(default_factory=dict)
    # Out-of-order buffer: seq -> PendingSeq
    pending: dict[int, PendingSeq] = field(default_factory=dict)
    # Gap timer task for current next_expected_seq
    gap_timer_task: Optional[asyncio.Task] = None
    gap_timer_seq: Optional[int] = None
    # Valid, non-duplicate, non-422 events processed in seq order
    history: list[dict[str, Any]] = field(default_factory=list)
    # Parsed timestamps aligned with history or cached on event['_parsed_ts']
    # Open or resolved holds indexed by seq
    holds: dict[int, HoldRecord] = field(default_factory=dict)
    # Holds count per Dhaka hour bucket (e.g., "2026-12-10T23" -> count)
    holds_per_hour: dict[str, int] = field(default_factory=dict)
    # Confirmed fraudster counterparty account_ids
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    # History of processed events by seq (for ANALYST_VERDICT lookup)
    events_by_seq: dict[int, dict[str, Any]] = field(default_factory=dict)
