from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from app.models import DHAKA_TZ, MONEY_OUT_TYPES, SessionState

OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def get_event_field(event: dict[str, Any], dotted_path: str) -> Any:
    """Resolve event.<path> from event dict; returns None if missing/null."""
    cur: Any = event
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    if isinstance(cur, list):
        return None
    return cur


def _event_ts(event: dict[str, Any]) -> datetime:
    cached = event.get("_parsed_ts")
    if cached is not None:
        return cached
    dt = datetime.fromisoformat(event["ts"])
    event["_parsed_ts"] = dt
    return dt


def compute_builtin_fact(
    name: str, event: dict[str, Any], session: SessionState
) -> Any:
    ev_type = event["type"]
    if ev_type not in MONEY_OUT_TYPES:
        return None

    if name == "account.balance":
        acc = session.accounts.get(event["account_id"])
        return acc.balance if acc is not None else None

    if name == "txn.hour":
        return _event_ts(event).astimezone(DHAKA_TZ).hour

    if name == "txn.geo_is_home":
        geo = event.get("geo")
        home_geo = get_event_field(event, "customer.home_geo")
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        amt = event.get("amount")
        avg = get_event_field(event, "customer.avg_monthly_out")
        if type(amt) is not int or type(avg) is not int:
            return None
        return math.floor(amt * 100 / max(1, avg))

    # Transfer-only built-in facts
    if ev_type != "TRANSFER":
        return None

    if name == "counterparty.is_new":
        cp = event.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        first_seen = get_event_field(event, "counterparty.first_seen")
        if not isinstance(first_seen, str):
            return None
        ev_date = _event_ts(event).astimezone(DHAKA_TZ).date()
        fs_date = date.fromisoformat(first_seen)
        return (ev_date - fs_date).days

    if name == "counterparty.confirmed_fraud":
        cp_acc = get_event_field(event, "counterparty.account_id")
        if cp_acc is None:
            return None
        return cp_acc in session.confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        cust_id = get_event_field(event, "customer.id")
        cp_acc = get_event_field(event, "counterparty.account_id")
        if cust_id is None or cp_acc is None:
            return None
        cur_ts = _event_ts(event)
        for past in reversed(session.history):
            if past["type"] == "BENEFICIARY_ADD":
                if (
                    get_event_field(past, "customer.id") == cust_id
                    and get_event_field(past, "beneficiary.account_id") == cp_acc
                ):
                    delta = (cur_ts - _event_ts(past)).total_seconds()
                    return int(delta // 60)
        return None

    return None


def _same_key(a: Any, b: Any) -> bool:
    return a is not None and b is not None and type(a) is type(b) and a == b


def _window_events(
    event: dict[str, Any],
    session: SessionState,
    allowed_types: frozenset[str],
    key_path: str,
    window_mins: int,
    include_current: bool,
    predicate: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> Optional[list[dict[str, Any]]]:
    cur_key = get_event_field(event, key_path)
    if cur_key is None:
        return None

    cur_ts = _event_ts(event)
    start_ts = cur_ts - timedelta(minutes=window_mins)
    matched: list[dict[str, Any]] = []

    for past in session.history:
        if past["type"] not in allowed_types:
            continue
        pts = _event_ts(past)
        if pts < start_ts or pts > cur_ts:
            continue
        if not _same_key(cur_key, get_event_field(past, key_path)):
            continue
        if predicate is not None and not predicate(past):
            continue
        matched.append(past)

    if include_current and event["type"] in allowed_types:
        if predicate is None or predicate(event):
            matched.append(event)

    return matched


def _latest_event(
    event: dict[str, Any],
    session: SessionState,
    allowed_types: frozenset[str],
    key_path: str,
    predicate: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> Optional[dict[str, Any]]:
    cur_key = get_event_field(event, key_path)
    if cur_key is None:
        return None
    for past in reversed(session.history):
        if past["type"] not in allowed_types:
            continue
        if not _same_key(cur_key, get_event_field(past, key_path)):
            continue
        if predicate is not None and not predicate(past):
            continue
        return past
    return None


def _distinct_count(events: Optional[list[dict[str, Any]]], field_path: str) -> Optional[int]:
    if events is None:
        return None
    seen: set[tuple[type, Any]] = set()
    for ev in events:
        val = get_event_field(ev, field_path)
        if val is not None:
            seen.add((type(val), val))
    return len(seen)


def _sum_amount(events: Optional[list[dict[str, Any]]]) -> Optional[int]:
    if events is None:
        return None
    total = 0
    for ev in events:
        amt = ev.get("amount")
        if type(amt) is int:
            total += amt
    return total


def _max_amount(events: Optional[list[dict[str, Any]]]) -> Optional[int]:
    if events is None or not events:
        return None
    amounts = [ev["amount"] for ev in events if type(ev.get("amount")) is int]
    return max(amounts) if amounts else None


def _mins_since(
    event: dict[str, Any],
    session: SessionState,
    allowed_types: frozenset[str],
    key_path: str,
    predicate: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> Optional[int]:
    past = _latest_event(event, session, allowed_types, key_path, predicate)
    if past is None:
        return None
    delta = (_event_ts(event) - _event_ts(past)).total_seconds()
    return int(delta // 60)


def compute_feature(name: str, event: dict[str, Any], session: SessionState) -> Any:
    if name == "f.agents_90m":
        evs = _window_events(event, session, frozenset({"MFS_CASHOUT"}), "account_id", 90, True)
        return _distinct_count(evs, "agent_id")

    if name == "f.bills_20m":
        evs = _window_events(event, session, frozenset({"BILL_PAY"}), "account_id", 20, False)
        return len(evs) if evs is not None else None

    if name in ("f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m", "f.card_30m"):
        win = {"f.card_cnt_5m": 5, "f.card_count_10m": 10, "f.card_txn_15m": 15, "f.card_30m": 30}[name]
        evs = _window_events(event, session, frozenset({"CARD_TXN"}), "card_id", win, False)
        return len(evs) if evs is not None else None

    if name == "f.card_max_120m":
        evs = _window_events(event, session, frozenset({"CARD_TXN"}), "card_id", 120, True)
        return _max_amount(evs)

    if name == "f.card_max_30m":
        evs = _window_events(event, session, frozenset({"CARD_TXN"}), "card_id", 30, False)
        return _max_amount(evs)

    if name == "f.cash_count_60m":
        evs = _window_events(event, session, frozenset({"MFS_CASHOUT"}), "customer.id", 60, False)
        return len(evs) if evs is not None else None

    if name == "f.cash_max_45m":
        evs = _window_events(event, session, frozenset({"MFS_CASHOUT"}), "account_id", 45, False)
        return _max_amount(evs)

    if name == "f.cashouts_10m":
        evs = _window_events(event, session, frozenset({"MFS_CASHOUT"}), "account_id", 10, False)
        return len(evs) if evs is not None else None

    if name == "f.cp_senders_30m":
        evs = _window_events(event, session, frozenset({"TRANSFER"}), "counterparty.account_id", 30, True)
        return _distinct_count(evs, "account_id")

    if name == "f.cust_amt_60m":
        evs = _window_events(event, session, frozenset({"TRANSFER", "LOGIN"}), "customer.id", 60, False)
        return _sum_amount(evs)

    if name == "f.dev_big_60m":
        evs = _window_events(
            event,
            session,
            frozenset({"TRANSFER", "MFS_CASHOUT"}),
            "device_id",
            60,
            False,
            lambda e: type(e.get("amount")) is int and e["amount"] >= 10000,
        )
        return len(evs) if evs is not None else None

    if name == "f.dev_fail_30m":
        evs = _window_events(
            event,
            session,
            frozenset({"LOGIN"}),
            "device_id",
            30,
            False,
            lambda e: e.get("success") is False,
        )
        return len(evs) if evs is not None else None

    if name == "f.dev_people_60m":
        evs = _window_events(event, session, frozenset({"LOGIN", "TRANSFER"}), "device_id", 60, False)
        return _distinct_count(evs, "customer.id")

    if name == "f.devices_60m":
        evs = _window_events(event, session, frozenset({"LOGIN"}), "customer.id", 60, False)
        return _distinct_count(evs, "device_id")

    if name in ("f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m", "f.failed_logins_45m", "f.failed_logins_60m"):
        win = {
            "f.failed_25m": 25,
            "f.failed_logins_20m": 20,
            "f.failed_logins_30m": 30,
            "f.failed_logins_45m": 45,
            "f.failed_logins_60m": 60,
        }[name]
        evs = _window_events(
            event,
            session,
            frozenset({"LOGIN"}),
            "customer.id",
            win,
            False,
            lambda e: e.get("success") is False,
        )
        return len(evs) if evs is not None else None

    if name == "f.last_memo":
        past = _latest_event(event, session, frozenset({"TRANSFER"}), "account_id")
        return past.get("memo") if past is not None else None

    if name == "f.last_out_memo":
        past = _latest_event(event, session, frozenset({"TRANSFER", "MFS_CASHOUT"}), "account_id")
        return past.get("memo") if past is not None else None

    if name == "f.last_reset_method":
        past = _latest_event(event, session, frozenset({"PASSWORD_RESET"}), "customer.id")
        return past.get("method") if past is not None else None

    if name == "f.mins_since_device_change":
        return _mins_since(event, session, frozenset({"DEVICE_CHANGE"}), "customer.id")

    if name == "f.mins_since_fail":
        return _mins_since(event, session, frozenset({"LOGIN"}), "customer.id", lambda e: e.get("success") is False)

    if name == "f.mins_since_login":
        return _mins_since(event, session, frozenset({"LOGIN"}), "customer.id", lambda e: e.get("success") is True)

    if name == "f.mins_since_out":
        return _mins_since(event, session, OUTGOING_TYPES, "account_id")

    if name == "f.mins_since_reset":
        return _mins_since(event, session, frozenset({"PASSWORD_RESET"}), "customer.id")

    if name == "f.mins_since_sim_swap":
        return _mins_since(event, session, frozenset({"SIM_SWAP"}), "customer.id")

    if name == "f.new_device":
        past = _latest_event(event, session, frozenset({"DEVICE_CHANGE"}), "customer.id")
        return past.get("new_device_id") if past is not None else None

    if name in ("f.out_cnt_60m", "f.out_count_10m", "f.out_count_15m", "f.out_count_20m", "f.out_count_25m", "f.out_count_30m"):
        win = {
            "f.out_cnt_60m": 60,
            "f.out_count_10m": 10,
            "f.out_count_15m": 15,
            "f.out_count_20m": 20,
            "f.out_count_25m": 25,
            "f.out_count_30m": 30,
        }[name]
        evs = _window_events(event, session, OUTGOING_TYPES, "account_id", win, False)
        return len(evs) if evs is not None else None

    if name == "f.out_new_sum_90m":
        evs = _window_events(
            event,
            session,
            frozenset({"TRANSFER"}),
            "account_id",
            90,
            False,
            lambda e: isinstance(e.get("counterparty"), dict) and e["counterparty"].get("first_seen") is None,
        )
        return _sum_amount(evs)

    if name == "f.out_sum_30m_inc":
        evs = _window_events(event, session, OUTGOING_TYPES, "account_id", 30, True)
        return _sum_amount(evs)

    if name in ("f.out_sum_15m", "f.out_sum_30m", "f.out_sum_60m", "f.out_sum_90m"):
        win = {"f.out_sum_15m": 15, "f.out_sum_30m": 30, "f.out_sum_60m": 60, "f.out_sum_90m": 90}[name]
        evs = _window_events(event, session, OUTGOING_TYPES, "account_id", win, False)
        return _sum_amount(evs)

    if name == "f.payers_60m":
        evs = _window_events(event, session, frozenset({"TRANSFER"}), "counterparty.account_id", 60, False)
        return _distinct_count(evs, "account_id")

    if name == "f.senders_15m":
        evs = _window_events(event, session, frozenset({"TRANSFER"}), "counterparty.account_id", 15, True)
        return _distinct_count(evs, "account_id")

    if name == "f.senders_to_cp_60m":
        evs = _window_events(event, session, frozenset({"TRANSFER"}), "counterparty.account_id", 60, True)
        return _distinct_count(evs, "account_id")

    if name == "f.small_card_10m":
        evs = _window_events(
            event,
            session,
            frozenset({"CARD_TXN"}),
            "card_id",
            10,
            False,
            lambda e: type(e.get("amount")) is int and e["amount"] <= 100,
        )
        return len(evs) if evs is not None else None

    if name == "f.tr_max_60m":
        evs = _window_events(event, session, frozenset({"TRANSFER"}), "account_id", 60, False)
        return _max_amount(evs)

    return None


def compute_all_facts_for_event(
    event: dict[str, Any],
    session: SessionState,
    referenced_facts: set[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compute facts_lookup (for evaluation, includes event.* and unknown.*)
    and response_facts (only built-in facts and f.* features read by enabled rules).
    """
    facts_lookup: dict[str, Any] = {}
    response_facts: dict[str, Any] = {}

    for kw in referenced_facts:
        if kw.startswith("event."):
            facts_lookup[kw] = get_event_field(event, kw[len("event.") :])
        elif kw.startswith("f."):
            val = compute_feature(kw, event, session)
            facts_lookup[kw] = val
            response_facts[kw] = val
        elif kw.startswith("unknown."):
            facts_lookup[kw] = None
        else:
            val = compute_builtin_fact(kw, event, session)
            facts_lookup[kw] = val
            response_facts[kw] = val

    return facts_lookup, response_facts
