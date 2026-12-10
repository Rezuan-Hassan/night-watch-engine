from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from app.models import (
    ALL_EVENT_TYPES,
    MONEY_TYPES,
    SessionState,
    VALID_AGE_BANDS,
    VALID_ENTRY_MODES,
    VALID_RAILS,
    VALID_SEGMENTS,
    VALID_VERDICTS,
)

TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    def __init__(self, status_code: int, error_code: str):
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(error_code)


def _is_int(val: Any) -> bool:
    return type(val) is int


def _is_pos_int(val: Any) -> bool:
    return type(val) is int and val > 0


def _is_nonneg_int(val: Any) -> bool:
    return type(val) is int and val >= 0


def _is_str(val: Any) -> bool:
    return isinstance(val, str)


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def parse_timestamp(val: Any) -> datetime:
    if not isinstance(val, str) or not TIMESTAMP_RE.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        return datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc


def parse_date(val: Any) -> datetime:
    if not isinstance(val, str) or not DATE_RE.match(val):
        raise ValidationError(400, "INVALID_FIELD")
    try:
        return datetime.strptime(val, "%Y-%m-%d")
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD") from exc


def _require_fields(obj: dict[str, Any], fields: list[str]) -> None:
    for f in fields:
        if f not in obj or obj[f] is None:
            raise ValidationError(400, "MISSING_FIELD")


def _validate_customer(customer: Any) -> None:
    if not isinstance(customer, dict):
        raise ValidationError(400, "INVALID_FIELD")
    _require_fields(
        customer,
        [
            "id",
            "segment",
            "age_band",
            "account_age_days",
            "last_active_days",
            "avg_monthly_out",
            "home_geo",
        ],
    )
    if (
        not _is_nonempty_str(customer["id"])
        or customer["segment"] not in VALID_SEGMENTS
        or customer["age_band"] not in VALID_AGE_BANDS
        or not _is_nonneg_int(customer["account_age_days"])
        or not _is_nonneg_int(customer["last_active_days"])
        or not _is_nonneg_int(customer["avg_monthly_out"])
        or not _is_str(customer["home_geo"])
    ):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_counterparty(cp: Any) -> None:
    if not isinstance(cp, dict):
        raise ValidationError(400, "INVALID_FIELD")
    _require_fields(cp, ["account_id", "bank", "name"])
    # first_seen key itself is required, value may be null or YYYY-MM-DD
    if "first_seen" not in cp:
        raise ValidationError(400, "MISSING_FIELD")
    if (
        not _is_nonempty_str(cp["account_id"])
        or not _is_str(cp["bank"])
        or not _is_str(cp["name"])
    ):
        raise ValidationError(400, "INVALID_FIELD")
    if cp["first_seen"] is not None:
        parse_date(cp["first_seen"])


def _validate_beneficiary(ben: Any) -> None:
    if not isinstance(ben, dict):
        raise ValidationError(400, "INVALID_FIELD")
    _require_fields(ben, ["account_id", "bank", "name"])
    if (
        not _is_nonempty_str(ben["account_id"])
        or not _is_str(ben["bank"])
        or not _is_str(ben["name"])
    ):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_merchant(merch: Any) -> None:
    if not isinstance(merch, dict):
        raise ValidationError(400, "INVALID_FIELD")
    _require_fields(merch, ["id", "category", "country"])
    if (
        not _is_nonempty_str(merch["id"])
        or not _is_str(merch["category"])
        or not _is_str(merch["country"])
    ):
        raise ValidationError(400, "INVALID_FIELD")


def _validate_config(config: Any) -> None:
    if not isinstance(config, dict):
        raise ValidationError(400, "INVALID_FIELD")
    _require_fields(
        config,
        [
            "night_start",
            "night_end",
            "hold_capacity_per_hour",
            "gap_timeout_ms",
            "accounts",
            "rules",
        ],
    )
    parse_timestamp(config["night_start"])
    parse_timestamp(config["night_end"])
    if not _is_nonneg_int(config["hold_capacity_per_hour"]):
        raise ValidationError(400, "INVALID_FIELD")
    if not _is_nonneg_int(config["gap_timeout_ms"]):
        raise ValidationError(400, "INVALID_FIELD")
    accounts = config["accounts"]
    if not isinstance(accounts, list):
        raise ValidationError(400, "INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD")
        _require_fields(acc, ["account_id", "customer_id", "balance"])
        if (
            not _is_nonempty_str(acc["account_id"])
            or not _is_nonempty_str(acc["customer_id"])
            or not _is_nonneg_int(acc["balance"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
    if not isinstance(config["rules"], dict):
        raise ValidationError(400, "INVALID_FIELD")


def validate_event(
    event: Any, sessions: dict[str, SessionState]
) -> Optional[SessionState]:
    """Validate an incoming event dict.

    Raises ValidationError(400, code) on any validation failure without
    mutating state. Returns the existing SessionState for non-SESSION_START
    events, or None for SESSION_START.
    """
    if not isinstance(event, dict):
        raise ValidationError(400, "MALFORMED_JSON")

    # 1. Envelope required fields
    _require_fields(event, ["session_id", "seq", "type", "ts", "received_at"])

    # 2. Envelope types
    if not _is_nonempty_str(event["session_id"]):
        raise ValidationError(400, "INVALID_FIELD")
    if not _is_pos_int(event["seq"]):
        raise ValidationError(400, "INVALID_FIELD")
    if not _is_str(event["type"]):
        raise ValidationError(400, "INVALID_FIELD")
    ev_type = event["type"]
    if ev_type not in ALL_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE")

    parse_timestamp(event["ts"])
    parse_timestamp(event["received_at"])

    # 3. Event-type specific required fields & types
    if ev_type == "SESSION_START":
        if event["seq"] != 1:
            raise ValidationError(400, "INVALID_FIELD")
        _require_fields(event, ["config"])
        _validate_config(event["config"])
        return sessions.get(event["session_id"])

    # Non-SESSION_START: validate type-specific fields
    if ev_type == "SESSION_END":
        pass
    elif ev_type == "RULES_UPDATE":
        _require_fields(event, ["rules"])
        if not isinstance(event["rules"], dict):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "ANALYST_VERDICT":
        _require_fields(event, ["ref_seq", "verdict"])
        if not _is_pos_int(event["ref_seq"]) or event["verdict"] not in VALID_VERDICTS:
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "SIM_SWAP":
        _require_fields(event, ["customer"])
        _validate_customer(event["customer"])
    elif ev_type == "LOGIN":
        _require_fields(event, ["customer", "device_id", "geo", "success"])
        _validate_customer(event["customer"])
        if (
            not _is_str(event["device_id"])
            or not _is_str(event["geo"])
            or type(event["success"]) is not bool
        ):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "DEVICE_CHANGE":
        _require_fields(event, ["customer", "old_device_id", "new_device_id"])
        _validate_customer(event["customer"])
        if not _is_str(event["old_device_id"]) or not _is_str(event["new_device_id"]):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "PASSWORD_RESET":
        _require_fields(event, ["customer", "device_id", "method"])
        _validate_customer(event["customer"])
        if not _is_str(event["device_id"]) or not _is_str(event["method"]):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "BENEFICIARY_ADD":
        _require_fields(event, ["customer", "beneficiary"])
        _validate_customer(event["customer"])
        _validate_beneficiary(event["beneficiary"])
    elif ev_type == "SALARY_CREDIT":
        _require_fields(event, ["customer", "account_id", "amount", "source"])
        _validate_customer(event["customer"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or not _is_str(event["source"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "REMITTANCE_IN":
        _require_fields(event, ["customer", "account_id", "amount", "source_country"])
        _validate_customer(event["customer"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or not _is_str(event["source_country"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "BILL_PAY":
        _require_fields(event, ["customer", "account_id", "amount", "biller_category"])
        _validate_customer(event["customer"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or not _is_str(event["biller_category"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "CARD_TXN":
        _require_fields(
            event, ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"]
        )
        _validate_customer(event["customer"])
        _validate_merchant(event["merchant"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or not _is_str(event["card_id"])
            or event["entry_mode"] not in VALID_ENTRY_MODES
        ):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "MFS_CASHOUT":
        _require_fields(event, ["customer", "account_id", "amount", "agent_id", "geo"])
        _validate_customer(event["customer"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or not _is_str(event["agent_id"])
            or not _is_str(event["geo"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
        if "memo" in event and event["memo"] is not None and not _is_str(event["memo"]):
            raise ValidationError(400, "INVALID_FIELD")
    elif ev_type == "TRANSFER":
        _require_fields(
            event,
            [
                "customer",
                "account_id",
                "amount",
                "rail",
                "device_id",
                "geo",
                "counterparty",
            ],
        )
        _validate_customer(event["customer"])
        _validate_counterparty(event["counterparty"])
        if (
            not _is_nonempty_str(event["account_id"])
            or not _is_pos_int(event["amount"])
            or event["rail"] not in VALID_RAILS
            or not _is_str(event["device_id"])
            or not _is_str(event["geo"])
        ):
            raise ValidationError(400, "INVALID_FIELD")
        if "memo" in event and event["memo"] is not None and not _is_str(event["memo"]):
            raise ValidationError(400, "INVALID_FIELD")

    # 4. Session existence check
    session = sessions.get(event["session_id"])
    if session is None:
        raise ValidationError(400, "UNKNOWN_SESSION")

    # 5. Account existence check for money events
    if ev_type in MONEY_TYPES:
        if event["account_id"] not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT")
        if ev_type == "TRANSFER" and event["rail"] == "INTERNAL":
            if event["counterparty"]["account_id"] not in session.accounts:
                raise ValidationError(400, "UNKNOWN_ACCOUNT")

    return session
