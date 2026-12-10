from __future__ import annotations

import re
from typing import Any, Optional

from app.models import CompiledRule, CompiledRuleset, VALID_DECISIONS, VALID_REASONS


class CompilationError(Exception):
    pass


# ---------------------------------------------------------------------------
# Keyword & Enum Mappings (Rule Language §2)
# ---------------------------------------------------------------------------

EVENT_TYPE_PHRASES: dict[str, str] = {
    "login": "LOGIN",
    "log in": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "beneficiary addition": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}

REASON_PHRASES: list[tuple[str, str]] = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

RAIL_PHRASES: dict[str, str] = {
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
}

SEGMENT_PHRASES: dict[str, str] = {
    "student": "STUDENT",
    "students": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
}

AGE_BAND_PHRASES: dict[str, str] = {
    "18-25": "18-25",
    "18 to 25": "18-25",
    "26-35": "26-35",
    "26 to 35": "26-35",
    "36-45": "36-45",
    "36 to 45": "36-45",
    "46-59": "46-59",
    "46 to 59": "46-59",
    "60+": "60+",
    "60 or more": "60+",
    "aged 60 or more": "60+",
}

ENTRY_MODE_PHRASES: dict[str, str] = {
    "online": "ONLINE",
    "pos": "POS",
    "point of sale": "POS",
}

VERDICT_PHRASES: dict[str, str] = {
    "fraud": "FRAUD",
    "legit": "LEGIT",
}

KNOWN_EVENT_FIELDS: set[str] = {
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
}

KNOWN_BUILTIN_FACTS: set[str] = {
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

KNOWN_FEATURES: set[str] = {
    "f.agents_90m",
    "f.bills_20m",
    "f.card_30m",
    "f.card_cnt_5m",
    "f.card_count_10m",
    "f.card_max_120m",
    "f.card_max_30m",
    "f.card_txn_15m",
    "f.cash_count_60m",
    "f.cash_max_45m",
    "f.cashouts_10m",
    "f.cp_senders_30m",
    "f.cust_amt_60m",
    "f.dev_big_60m",
    "f.dev_fail_30m",
    "f.dev_people_60m",
    "f.devices_60m",
    "f.failed_25m",
    "f.failed_logins_20m",
    "f.failed_logins_30m",
    "f.failed_logins_45m",
    "f.failed_logins_60m",
    "f.last_memo",
    "f.last_out_memo",
    "f.last_reset_method",
    "f.mins_since_device_change",
    "f.mins_since_fail",
    "f.mins_since_login",
    "f.mins_since_out",
    "f.mins_since_reset",
    "f.mins_since_sim_swap",
    "f.new_device",
    "f.out_cnt_60m",
    "f.out_count_10m",
    "f.out_count_15m",
    "f.out_count_20m",
    "f.out_count_25m",
    "f.out_count_30m",
    "f.out_new_sum_90m",
    "f.out_sum_30m_inc",
    "f.out_sum_15m",
    "f.out_sum_30m",
    "f.out_sum_60m",
    "f.out_sum_90m",
    "f.payers_60m",
    "f.senders_15m",
    "f.senders_to_cp_60m",
    "f.small_card_10m",
    "f.tr_max_60m",
}

ALL_KNOWN_KEYWORDS = KNOWN_EVENT_FIELDS | KNOWN_BUILTIN_FACTS | KNOWN_FEATURES


# ---------------------------------------------------------------------------
# Helpers for string manipulation & quote-aware splitting
# ---------------------------------------------------------------------------


def _mask_quotes_and_parens(text: str) -> str:
    """Replace characters inside double quotes or parentheses with spaces
    so top-level regex/splitting doesn't match inside them."""
    out = list(text)
    in_quote = False
    paren_depth = 0
    i = 0
    while i < len(out):
        ch = out[i]
        if ch == '"' and (i == 0 or out[i - 1] != "\\"):
            in_quote = not in_quote
            out[i] = " "
        elif in_quote:
            out[i] = " "
        elif ch == "(":
            paren_depth += 1
            out[i] = " "
        elif ch == ")":
            if paren_depth > 0:
                paren_depth -= 1
            out[i] = " "
        elif paren_depth > 0:
            out[i] = " "
        i += 1
    return "".join(out)


def _strip_outer_punctuation(s: str) -> str:
    s = s.strip()
    while s and s[-1] in ".;":
        s = s[:-1].strip()
    while s and s[0] in ",;:":
        s = s[1:].strip()
    if s.endswith(","):
        s = s[:-1].strip()
    return s


def _extract_quoted_strings(s: str) -> list[str]:
    return re.findall(r'"((?:[^"\\]|\\.)*)"', s)


# ---------------------------------------------------------------------------
# Outcome & Condition Separation
# ---------------------------------------------------------------------------


def _extract_outcome_and_condition(text: str) -> tuple[str, str, str, bool, bool]:
    """Return (condition_text, decision, reason, freeze, stop)."""
    raw = text.strip()
    lower = raw.lower()

    # 1. Extract stop flag
    stop: Optional[bool] = None
    stop_patterns = [
        (r"(?:,?\s*(?:once that matches|if it matches|when it matches),?\s*|,?\s*and\s+|\.\s*)?(?:don't|do not) check any further rules\.?", True),
        (r"(?:,?\s*(?:once that matches|if it matches|when it matches),?\s*|,?\s*and\s+|\.\s*)?keep checking the rest\.?", False),
    ]
    cleaned = raw
    for pat, val in stop_patterns:
        m = re.search(pat, cleaned, flags=re.IGNORECASE)
        if m:
            stop = val
            cleaned = cleaned[: m.start()] + cleaned[m.end() :]
            break

    if stop is None:
        raise CompilationError(f"Could not find stop flag in rule: {text}")

    cleaned = _strip_outer_punctuation(cleaned)

    # 2. Extract decision, reason, freeze
    # Decision can be at the end: "... , then decline it as an account takeover, freeze the account"
    # or at the beginning: "Decline it as an account takeover and freeze the account when ..."
    outcome_re = re.compile(
        r"\b(?P<dec>approve|hold|decline)\s+it\b"
        r"(?:\s+for\s+the\s+analysts)?"
        r"(?:\s+(?:as\s+(?:an?\s+)?(?P<reason1>account takeover|mule activity|social engineering scam|card testing|dormant reactivation)|with\s+(?P<reason2>no fraud reason)))?"
        r"(?:\s*(?:,?\s*and\s+|,\s*)(?P<freeze>freeze\s+the\s+account))?",
        flags=re.IGNORECASE,
    )

    # Also handle "hold it for the analysts as ..." or "as ... and freeze the account"
    # Let's check matches on masked text (outside quotes)
    masked = _mask_quotes_and_parens(cleaned)
    matches = list(outcome_re.finditer(masked))
    if not matches:
        raise CompilationError(f"Could not find outcome in rule: {text}")

    # Pick the match that has a reason (or the last/first match)
    m = matches[-1]
    dec_word = m.group("dec").lower()
    decision = {"approve": "APPROVE", "hold": "HOLD", "decline": "DECLINE"}[dec_word]

    reason_str = (m.group("reason1") or m.group("reason2") or "").lower().strip()
    reason = None
    for phrase, code in REASON_PHRASES:
        if phrase == reason_str:
            reason = code
            break
    if reason is None:
        # Check if reason appears slightly differently in the same outcome span
        raise CompilationError(f"Could not find fraud reason in rule: {text}")

    freeze = bool(m.group("freeze"))
    if freeze and decision != "DECLINE":
        raise CompilationError("Freeze only allowed on DECLINE rules")

    # Remove outcome span from cleaned
    before = cleaned[: m.start()].strip()
    after = cleaned[m.end() :].strip()

    if before and not after:
        # Format: "If <cond>, then <outcome>" or "When <cond>, <outcome>"
        cond_text = before
        cond_text = re.sub(r"^(?:if|when)\s+", "", cond_text, flags=re.IGNORECASE)
        cond_text = re.sub(r",?\s*(?:then)?\s*$", "", cond_text, flags=re.IGNORECASE)
    elif after and not before:
        # Format: "<outcome> when/if <cond>"
        cond_text = after
        cond_text = re.sub(
            r"^(?:when|if)(?:\s+(?:all\s+of\s+these|any\s+of\s+these|these\s+things|two\s+things|three\s+things|four\s+things|five\s+things)(?:\s+come\s+together)?\s*:)?\s*",
            "",
            cond_text,
            flags=re.IGNORECASE,
        )
        # Wait: if it was "when three things come together: A, B, and C", we WANT to keep "three things come together: ..." for grouping!
        # So only strip leading "when " or "if "
        cond_text = re.sub(r"^(?:when|if)\s+", "", after, flags=re.IGNORECASE)
    elif before and after:
        cond_text = f"{before} {after}".strip()
    else:
        raise CompilationError(f"Empty condition in rule: {text}")

    return _strip_outer_punctuation(cond_text), decision, reason, freeze, stop


# ---------------------------------------------------------------------------
# Recursive Condition Parser
# ---------------------------------------------------------------------------


def _split_top_level(text: str, sep_pattern: str) -> list[str]:
    """Split text by sep_pattern only at top level (not inside quotes, parens,
    or nested 'both ... and' / 'either ... or')."""
    masked = _mask_quotes_and_parens(text)
    parts: list[str] = []
    last = 0
    # Track depth of both/either
    # Actually, let's find all sep matches and filter out those inside a both..and or either..or
    # Simple approach: tokenize by keywords 'both', 'either', 'all of these:', 'any one of these:', etc.
    for m in re.finditer(sep_pattern, masked, flags=re.IGNORECASE):
        prefix = masked[: m.start()].lower()
        # Count unclosed 'both' vs 'and' and 'either' vs 'or'
        # This is heuristic; for exactness, we handle 'both ... and ...' and 'either ... or ...' explicitly below.
        parts.append(text[last : m.start()].strip())
        last = m.end()
    parts.append(text[last:].strip())
    return [p for p in parts if p]


def _split_list_items(text: str) -> list[str]:
    """Split a spoken list like 'A, B, and C' or 'A; B; and C'."""
    masked = _mask_quotes_and_parens(text)
    # Replace ', and ' or ', or ' or ';' or ',' at top level
    # Be careful: "50,000" is never used (§1.7: no separators in numbers),
    # and "transfers, MFS cash-outs, card payments or bill payments" is inside parens (masked!).
    # What about "contains any of these, ignoring case: \"a\", \"b\""? Those commas are after a colon,
    # so we should not split inside a leaf's list!
    # We detect leaf lists by checking if a comma is inside a list-valued operator.
    tokens: list[int] = []
    i = 0
    in_list_val = False
    lower_masked = masked.lower()
    while i < len(masked):
        if lower_masked.startswith("is one of", i) or lower_masked.startswith("is none of", i) or lower_masked.startswith("contains any of these", i):
            in_list_val = True
        if in_list_val:
            # List ends at ', and ' / ', or ' followed by a new clause? Usually list items are separated by ', '
            # and the next condition starts after '; ' or ', and ' when followed by a subject.
            pass
        i += 1

    # Simpler: split by '; ' or ', and ' or ', or ' or ', ' at top level,
    # except don't split inside quotes/parens.
    # To avoid splitting `"a", "b"` in `is one of "a", "b"`, we check if the part after `, ` starts with `"` or is a literal!
    split_positions: list[tuple[int, int]] = []
    for m in re.finditer(r"\s*(?:;\s*(?:and\s+|or\s+)?|,\s*(?:and\s+|or\s+)?|\band\b|\bor\b)\s*", masked, flags=re.IGNORECASE):
        sep = m.group(0).strip().lower()
        after_str = text[m.end() :].lstrip()
        before_str = text[: m.start()].rstrip()
        # Don't split "ignoring case:" or "60 minutes ago or less" or "2 or more" or "50000 Taka or more"
        if sep in ("or", ", or") and re.match(r"^(?:more|less|null)\b", after_str, flags=re.IGNORECASE):
            continue
        if sep == "," and after_str.startswith('"') and (
            re.search(r'(?:is one of|is none of|ignoring case:?)\s*(?:"[^"]*"\s*,\s*)*$', before_str, flags=re.IGNORECASE)
        ):
            continue
        split_positions.append((m.start(), m.end()))

    if not split_positions:
        return [text.strip()]

    items: list[str] = []
    pos = 0
    for start, end in split_positions:
        chunk = text[pos:start].strip()
        if chunk:
            items.append(chunk)
        pos = end
    tail = text[pos:].strip()
    if tail:
        items.append(tail)
    return items


def _parse_condition(text: str) -> dict[str, Any]:
    s = _strip_outer_punctuation(text)
    if not s:
        raise CompilationError("Empty condition")

    lower = s.lower()

    # Empty list of conditions
    if "empty list of conditions" in lower:
        if "all of an empty list" in lower:
            return {"all": []}
        if "any" in lower or "one of an empty list" in lower:
            return {"any": []}

    # Negation: "it is not the case that ..."
    m_not = re.match(r"^it is not the case that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        return {"not": _parse_condition(m_not.group(1))}

    # Spoken group headers with colon:
    # "three things come together: A, B, and C"
    # "all of these: A, B, and C"
    # "any one of these: A, B, or C"
    m_group = re.match(
        r"^(?:(?:all|any(?:\s+one)?)\s+of\s+(?:these|the\s+following)|(?:two|three|four|five|six|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_group:
        header = s[: m_group.start(1)].lower()
        body = m_group.group(1).strip()
        op_key = "any" if ("any" in header) else "all"
        items = _split_list_items(body)
        return {op_key: [_parse_condition(item) for item in items]}

    # Split by top-level conjunctions ('on top of both of those', ', and ', ' and ', ', or ', ' or ')
    # while skipping inside 'both ... and' and 'either ... or'
    masked = _mask_quotes_and_parens(s)
    masked_lower = masked.lower()

    top_seps: list[tuple[int, int, str]] = []
    pos = 0
    depth = 0
    while pos < len(masked_lower):
        if re.match(r"\b(?:both|either)\b", masked_lower[pos:]):
            depth += 1
            pos += 4
            continue
        m_ontop = re.match(r",?\s*\band\s+on\s+top\s+of\s+(?:both|all)\s+of\s+those\b\s*,?\s*", masked_lower[pos:])
        if m_ontop and depth == 0:
            top_seps.append((pos + m_ontop.start(), pos + m_ontop.end(), "and"))
            pos += m_ontop.end()
            continue
        m_sep = re.match(r",?\s*\b(and|or)\b\s+", masked_lower[pos:])
        if m_sep:
            after_sep = masked_lower[pos + m_sep.end() :]
            if m_sep.group(1) == "or" and re.match(r"^(?:more|less|null)\b", after_sep):
                pos += m_sep.end()
                continue
            if depth > 0:
                depth -= 1
                pos += m_sep.end()
                continue
            # Also don't split "is one of X, Y or Z"
            before_sep = masked_lower[: pos + m_sep.start()]
            if re.search(r"(?:is one of|is none of|ignoring case:?)\s*(?:\"[^\"]*\"\s*,\s*)*[^,;]*$", before_sep):
                pos += m_sep.end()
                continue
            top_seps.append((pos + m_sep.start(), pos + m_sep.end(), m_sep.group(1)))
            pos += m_sep.end()
            continue
        pos += 1

    if top_seps:
        kinds = {sep[2] for sep in top_seps}
        if len(kinds) == 1:
            op_key = "all" if "and" in kinds else "any"
            children: list[dict[str, Any]] = []
            cur = 0
            for start, end, _ in top_seps:
                chunk = s[cur:start].strip()
                if chunk:
                    children.append(_parse_condition(chunk))
                cur = end
            tail = s[cur:].strip()
            if tail:
                children.append(_parse_condition(tail))
            return {op_key: children}

    # Check if the entire string is wrapped in "both ... and ..." or "either ... or ..."
    if masked_lower.startswith("both ") or masked_lower.startswith("either "):
        is_either = masked_lower.startswith("either ")
        kw_len = 7 if is_either else 5
        depth = 1
        pos = kw_len
        split_at: Optional[tuple[int, int]] = None
        while pos < len(masked_lower):
            if re.match(r"\b(?:both|either)\b", masked_lower[pos:]):
                depth += 1
                pos += 4
                continue
            m_sep = re.match(r",?\s*\b(and|or)\b\s+", masked_lower[pos:])
            if m_sep:
                after_sep = masked_lower[pos + m_sep.end() :]
                if m_sep.group(1) == "or" and re.match(r"^(?:more|less|null)\b", after_sep):
                    pos += m_sep.end()
                    continue
                depth -= 1
                if depth == 0:
                    split_at = (pos + m_sep.start(), pos + m_sep.end())
                    break
                pos += m_sep.end()
                continue
            pos += 1
        if split_at is not None:
            left = s[kw_len : split_at[0]].strip()
            right = s[split_at[1] :].strip()
            return {
                "any" if is_either else "all": [
                    _parse_condition(left),
                    _parse_condition(right),
                ]
            }

    # Otherwise, it's a leaf condition!
    return _parse_leaf(s)


# ---------------------------------------------------------------------------
# Leaf Condition Parser
# ---------------------------------------------------------------------------


def _parse_typed_value(val_str: str, expected_hint: Optional[str] = None) -> Any:
    s = _strip_outer_punctuation(val_str)
    sl = s.lower()

    # Explicit type prefixes (§1.7): "the number 1", "the string \"7000\""
    m_num = re.match(r"^the\s+number\s+(-?\d+)$", sl)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r'^the\s+string\s+"((?:[^"\\]|\\.)*)"$', s, flags=re.IGNORECASE)
    if m_str:
        return m_str.group(1)

    if sl == "true":
        return True
    if sl == "false":
        return False
    if sl == "null":
        return None

    # Quoted string
    m_q = re.match(r'^"((?:[^"\\]|\\.)*)"$', s)
    if m_q:
        return m_q.group(1)

    # Integer with optional unit
    m_int = re.match(r"^(-?\d+)(?:\s+(?:taka|minutes?(?:\s+ago)?|days?|times?|percent|%))?$", sl)
    if m_int:
        return int(m_int.group(1))

    # Enum plain words
    for mapping in (
        EVENT_TYPE_PHRASES,
        RAIL_PHRASES,
        SEGMENT_PHRASES,
        AGE_BAND_PHRASES,
        ENTRY_MODE_PHRASES,
        VERDICT_PHRASES,
    ):
        if sl in mapping:
            return mapping[sl]

    # Check if s is already an uppercase enum
    if s in (
        "NPSB", "BEFTN", "RTGS", "INTERNAL",
        "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
        "ONLINE", "POS", "FRAUD", "LEGIT",
    ):
        return s

    return s


def _resolve_fact_phrase(phrase: str) -> str:
    """Map an English fact/feature description to its exact §2 keyword,
    or 'unknown.<slug>' if not in §2."""
    p = phrase.strip().lower()
    p = re.sub(r"\s+", " ", p)

    # Direct keyword if someone ever wrote it
    if phrase.strip() in ALL_KNOWN_KEYWORDS:
        return phrase.strip()

    # --- Event fields ---
    if p in ("the amount", "amount", "the transaction amount", "the payment amount"):
        return "event.amount"
    if p in ("the event type", "event type", "the type"):
        return "event.type"
    if p in ("the account", "the account id", "account id", "the customer's account"):
        return "event.account_id"
    if p in ("the rail", "the transfer rail", "rail"):
        return "event.rail"
    if p in ("the memo", "memo", "the transfer memo", "the payment memo"):
        return "event.memo"
    if p in ("the geo", "the location", "location", "where the event was made"):
        return "event.geo"
    if p in ("the device", "the device id", "device id", "the device used"):
        return "event.device_id"
    if p in ("the customer's segment", "customer segment", "segment", "the segment"):
        return "event.customer.segment"
    if p in ("the customer's age band", "customer age band", "age band", "the age band"):
        return "event.customer.age_band"
    if p in ("the customer's account age", "account age", "account age in days", "days since the account was opened"):
        return "event.customer.account_age_days"
    if p in ("days since last active", "days since the customer was last active", "last active days", "the customer's last active days"):
        return "event.customer.last_active_days"
    if p in ("average monthly outgoing", "the customer's average monthly outgoing", "avg monthly out"):
        return "event.customer.avg_monthly_out"
    if p in ("the customer's home geo", "home geo", "usual city", "usual city or district"):
        return "event.customer.home_geo"
    if p in ("the payee's account", "payee account", "counterparty account"):
        return "event.counterparty.account_id"
    if p in ("the payee's bank", "payee bank", "counterparty bank"):
        return "event.counterparty.bank"
    if p in ("the payee's name", "payee name", "counterparty name"):
        return "event.counterparty.name"
    if p in ("the agent", "the agent id", "agent id", "the mfs agent"):
        return "event.agent_id"
    if p in ("the card", "the card id", "card id"):
        return "event.card_id"
    if p in ("the merchant", "the merchant id", "merchant id"):
        return "event.merchant.id"
    if p in ("the merchant's category", "merchant category", "what the merchant sells"):
        return "event.merchant.category"
    if p in ("the merchant's country", "merchant country"):
        return "event.merchant.country"
    if p in ("the entry mode", "entry mode", "how the card was used"):
        return "event.entry_mode"
    if p in ("the biller category", "biller category", "what kind of bill"):
        return "event.biller_category"
    if p in ("the salary source", "who paid the salary", "source"):
        return "event.source"
    if p in ("the remittance source country", "source country", "where the remittance came from"):
        return "event.source_country"
    if p in ("the password reset method", "reset method", "method"):
        return "event.method"

    # --- Built-in facts ---
    if p in ("the account balance", "account balance", "available balance", "the available balance"):
        return "account.balance"
    if p in ("the hour", "the transaction hour", "the hour in dhaka", "hour in dhaka"):
        return "txn.hour"
    if p in ("whether the event is from the customer's home geo", "whether geo is home", "geo is home"):
        return "txn.geo_is_home"
    if "percent of" in p and "monthly" in p:
        return "txn.amount_pct_of_monthly_avg"
    if p in ("whether the payee is new", "payee is new"):
        return "counterparty.is_new"
    if "days ago" in p and "first paid" in p:
        return "counterparty.first_seen_days"
    if "confirmed" in p and "fraud" in p:
        return "counterparty.confirmed_fraud"
    if "minutes" in p and "beneficiary" in p:
        return "counterparty.mins_since_beneficiary_add"

    # --- Features ---
    if "sim swap" in p and "minute" in p:
        return "f.mins_since_sim_swap"
    if "password reset" in p and "minute" in p:
        return "f.mins_since_reset"
    if "device change" in p and "minute" in p:
        return "f.mins_since_device_change"
    if "failed" in p and "login" in p and "minute" in p and ("since" in p or "ago" in p):
        return "f.mins_since_fail"
    if "login" in p and "minute" in p and ("since" in p or "ago" in p):
        return "f.mins_since_login"
    if "outgoing" in p and "minute" in p and ("since" in p or "ago" in p):
        return "f.mins_since_out"
    if "last" in p and "memo" in p:
        return "f.last_out_memo" if ("outgoing" in p or "cash-out" in p) else "f.last_memo"
    if "last" in p and "reset method" in p:
        return "f.last_reset_method"
    if "new device" in p and "device change" in p:
        return "f.new_device"

    # Windowed features: extract N minutes
    m_win = re.search(r"(\d+)\s+minutes?", p)
    win = int(m_win.group(1)) if m_win else None

    if win is not None:
        if "outgoing payment" in p:
            if "sum" in p or "total" in p:
                if win == 30 and ("including this" in p or "this event also counts" in p):
                    return "f.out_sum_30m_inc"
                if win in (15, 30, 60, 90):
                    return f"f.out_sum_{win}m"
            else:
                if win == 60:
                    return "f.out_cnt_60m"
                if win in (10, 15, 20, 25, 30):
                    return f"f.out_count_{win}m"
        if "failed" in p and "login" in p:
            if "device" in p and win == 30:
                return "f.dev_fail_30m"
            if win == 25:
                return "f.failed_25m"
            if win in (20, 30, 45, 60):
                return f"f.failed_logins_{win}m"
        if "mfs cash-out" in p or "mfs cashout" in p:
            if "agent" in p and win == 90:
                return "f.agents_90m"
            if ("largest" in p or "max" in p) and win == 45:
                return "f.cash_max_45m"
            if "customer" in p and win == 60:
                return "f.cash_count_60m"
            if win == 10:
                return "f.cashouts_10m"
        if "bill payment" in p and win == 20:
            return "f.bills_20m"
        if "card payment" in p:
            if ("largest" in p or "max" in p) and win in (30, 120):
                return f"f.card_max_{win}m"
            if "100" in p and win == 10:
                return "f.small_card_10m"
            if win == 5:
                return "f.card_cnt_5m"
            if win == 10:
                return "f.card_count_10m"
            if win == 15:
                return "f.card_txn_15m"
            if win == 30:
                return "f.card_30m"
        if "transfer" in p:
            if ("largest" in p or "max" in p) and win == 60:
                return "f.tr_max_60m"
            if ("new" in p or "never paid" in p or "first_seen" in p) and win == 90:
                return "f.out_new_sum_90m"
            if "payee" in p:
                if win == 15:
                    return "f.senders_15m"
                if win == 30:
                    return "f.cp_senders_30m"
                if win == 60:
                    return "f.senders_to_cp_60m" if ("including" in p or "this event" in p) else "f.payers_60m"

    # Unknown fact (e.g. risk score or unsupported window)
    slug = re.sub(r"[^a-z0-9]+", "_", p).strip("_")
    return f"unknown.{slug}"


def _parse_leaf(text: str) -> dict[str, Any]:
    s = _strip_outer_punctuation(text)
    sl = s.lower()

    # -----------------------------------------------------------------------
    # 1. Shorthand / idiomatic patterns from Night 0 & Rule Language §1.7
    # -----------------------------------------------------------------------

    # "it's a transfer to a payee they/this customer has/have never paid before"
    if re.search(r"(?:it'?s|it is)\s+a\s+transfer\s+to\s+a\s+payee\s+(?:they|this\s+customer|the\s+customer)\s+(?:has|have)\s+never\s+paid\s+before", sl):
        # Note: in Night 0 R-ATO-02, "it's a transfer to a payee they have never paid before"
        # compiled to just {"fact": "counterparty.is_new", "op": "eq", "value": true}!
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    # "it's a <event_type>" / "it is a <event_type>"
    m_ev = re.match(r"^(?:it'?s|it is|the\s+event\s+is)\s+(?:a|an)\s+(.+)$", sl)
    if m_ev:
        ev_phrase = m_ev.group(1).strip()
        if ev_phrase in EVENT_TYPE_PHRASES:
            return {"fact": "event.type", "op": "eq", "value": EVENT_TYPE_PHRASES[ev_phrase]}

    # "the customer's [latest] SIM swap was 60 minutes ago or less" / "SIM was swapped 60 minutes ago or less"
    m_sim = re.search(r"(?:sim\s+(?:was\s+)?swapped|latest\s+sim\s+swap\s+was)\s+(\d+)\s+minutes?\s+ago\s+or\s+(less|more)", sl)
    if m_sim:
        op = "lte" if m_sim.group(2) == "less" else "gte"
        return {"fact": "f.mins_since_sim_swap", "op": op, "value": int(m_sim.group(1))}

    # Generic "<time_event> was <N> minutes ago or less/more"
    m_ago = re.search(
        r"(?:(password\s+(?:was\s+)?reset|device\s+(?:was\s+)?changed|last\s+logged\s+in|failed\s+to\s+log\s+in|added\s+this\s+payee\s+as\s+a\s+beneficiary))\s+(\d+)\s+minutes?\s+ago\s+or\s+(less|more)",
        sl,
    )
    if m_ago:
        what = m_ago.group(1)
        val = int(m_ago.group(2))
        op = "lte" if m_ago.group(3) == "less" else "gte"
        if "password" in what:
            fact = "f.mins_since_reset"
        elif "device" in what:
            fact = "f.mins_since_device_change"
        elif "failed" in what:
            fact = "f.mins_since_fail"
        elif "beneficiary" in what:
            fact = "counterparty.mins_since_beneficiary_add"
        else:
            fact = "f.mins_since_login"
        return {"fact": fact, "op": op, "value": val}

    # "the customer has failed to log in 2 or more times in the 45 minutes before this event"
    m_fail = re.search(
        r"failed\s+to\s+log\s+in\s+(?:(at\s+least|more\s+than|less\s+than|no\s+more\s+than)\s+)?(\d+)(?:\s+or\s+(more|less))?\s+times?\s+in\s+the\s+(\d+)\s+minutes?\s+before",
        sl,
    )
    if m_fail:
        prefix, num, suffix, win = m_fail.group(1), int(m_fail.group(2)), m_fail.group(3), int(m_fail.group(4))
        op = _resolve_cmp_op(prefix, suffix)
        if win == 25:
            fact = "f.failed_25m"
        elif win in (20, 30, 45, 60):
            fact = f"f.failed_logins_{win}m"
        else:
            fact = f"unknown.failed_logins_{win}m"
        return {"fact": fact, "op": op, "value": num}

    # "the account has already sent/made 1 or more outgoing payments (...) in the 10 minutes before this one"
    m_out = re.search(
        r"(?:already\s+)?(?:sent|made)\s+(?:(at\s+least|more\s+than|less\s+than|no\s+more\s+than)\s+)?(\d+)(?:\s+or\s+(more|less))?\s+outgoing\s+payments?.*?in\s+the\s+(\d+)\s+minutes?\s+before",
        sl,
    )
    if m_out:
        prefix, num, suffix, win = m_out.group(1), int(m_out.group(2)), m_out.group(3), int(m_out.group(4))
        op = _resolve_cmp_op(prefix, suffix)
        if win == 60:
            fact = "f.out_cnt_60m"
        elif win in (10, 15, 20, 25, 30):
            fact = f"f.out_count_{win}m"
        else:
            fact = f"unknown.out_count_{win}m"
        return {"fact": fact, "op": op, "value": num}

    # "sent by RTGS" / "sent via NPSB" / "over BEFTN"
    m_rail = re.match(r"^(?:it'?s\s+|the\s+transfer\s+is\s+)?(?:sent\s+)?(?:by|via|over)\s+(npsb|beftn|rtgs|internal)$", sl)
    if m_rail:
        return {"fact": "event.rail", "op": "eq", "value": m_rail.group(1).upper()}

    # "the customer is elderly" / "elderly customer"
    m_seg = re.match(r"^(?:the\s+customer\s+is\s+(?:an?\s+)?)(student|salaried|business|elderly|expat\s+family|general)(?:\s+customer)?$", sl)
    if m_seg:
        return {"fact": "event.customer.segment", "op": "eq", "value": SEGMENT_PHRASES[m_seg.group(1)]}

    # "the customer is aged 60 or more"
    m_age = re.match(r"^(?:the\s+customer\s+is\s+)?(aged\s+60\s+or\s+more|18-25|26-35|36-45|46-59|60\+)$", sl)
    if m_age:
        return {"fact": "event.customer.age_band", "op": "eq", "value": AGE_BAND_PHRASES[m_age.group(1)]}

    # -----------------------------------------------------------------------
    # 2. General "<fact> <op> <value>" patterns
    # -----------------------------------------------------------------------

    # is_missing: "<fact> is missing or null"
    m_miss = re.match(r"^(.+?)\s+is\s+(?:missing\s+or\s+null|missing|null)$", s, flags=re.IGNORECASE)
    if m_miss:
        return {"fact": _resolve_fact_phrase(m_miss.group(1)), "op": "is_missing", "value": None}

    # contains_any: "<fact> contains any of these, ignoring case: ..."
    m_ca = re.match(r"^(.+?)\s+contains\s+any\s+of\s+these,\s*ignoring\s+case\s*:\s*(.*)$", s, flags=re.IGNORECASE)
    if m_ca:
        fact = _resolve_fact_phrase(m_ca.group(1))
        rest = m_ca.group(2).strip()
        if "empty list" in rest.lower():
            vals: list[str] = []
        else:
            vals = _extract_quoted_strings(rest)
        return {"fact": fact, "op": "contains_any", "value": vals}

    # in / not_in: "<fact> is one of ..." / "<fact> is none of ..."
    m_in = re.match(r"^(.+?)\s+is\s+(one|none)\s+of(?:\s+these)?\s*:?\s*(.+)$", s, flags=re.IGNORECASE)
    if m_in:
        fact = _resolve_fact_phrase(m_in.group(1))
        op = "in" if m_in.group(2).lower() == "one" else "not_in"
        rest = m_in.group(3).strip()
        if "empty list" in rest.lower():
            vals_list: list[Any] = []
        else:
            # Split by comma or "or"
            raw_items = re.split(r'\s*,\s*(?:or\s+)?|\s+or\s+', rest)
            vals_list = [_parse_typed_value(item) for item in raw_items if item.strip()]
        return {"fact": fact, "op": op, "value": vals_list}

    # neq: "<fact> is not equal to <val>" / "<fact> is something other than <val>"
    m_neq = re.match(r"^(.+?)\s+(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)$", s, flags=re.IGNORECASE)
    if m_neq:
        fact = _resolve_fact_phrase(m_neq.group(1))
        val = _parse_typed_value(m_neq.group(2))
        return {"fact": fact, "op": "neq", "value": val}

    # Numeric comparisons:
    # "<fact> is at least X" / "<fact> is X or more" / "<fact> is more than X" / "<fact> is less than X" / "<fact> is no more than X" / "<fact> is X or less"
    m_num_cmp = re.match(
        r"^(.+?)\s+(?:is|was|equals?)\s+(?:(at\s+least|more\s+than|less\s+than|no\s+more\s+than|at\s+most)\s+)?(-?\d+)(?:\s+(?:taka|minutes?|days?|times?|percent|%))?(?:\s+or\s+(more|less))?$",
        s,
        flags=re.IGNORECASE,
    )
    if m_num_cmp and (m_num_cmp.group(2) or m_num_cmp.group(4)):
        fact = _resolve_fact_phrase(m_num_cmp.group(1))
        op = _resolve_cmp_op(m_num_cmp.group(2), m_num_cmp.group(4))
        return {"fact": fact, "op": op, "value": int(m_num_cmp.group(3))}

    # eq: match explicit "is equal to" / "equals" before bare "is" / "was"
    m_eq = re.match(r"^(.+?)\s+(?:is\s+equal\s+to|equals?)\s+(.+)$", s, flags=re.IGNORECASE)
    if not m_eq:
        m_eq = re.match(r"^(.+?)\s+(?:is|was)\s+(.+)$", s, flags=re.IGNORECASE)
    if m_eq:
        fact = _resolve_fact_phrase(m_eq.group(1))
        val = _parse_typed_value(m_eq.group(2))
        return {"fact": fact, "op": "eq", "value": val}

    raise CompilationError(f"Could not parse leaf condition: {text}")


def _resolve_cmp_op(prefix: Optional[str], suffix: Optional[str]) -> str:
    if prefix:
        pl = prefix.lower().strip()
        if pl == "at least":
            return "gte"
        if pl == "more than":
            return "gt"
        if pl == "less than":
            return "lt"
        if pl in ("no more than", "at most"):
            return "lte"
    if suffix:
        sl = suffix.lower().strip()
        if sl == "more":
            return "gte"
        if sl == "less":
            return "lte"
    return "eq"


# ---------------------------------------------------------------------------
# Fact Extractor & Public Compiler Entrypoint
# ---------------------------------------------------------------------------


def _collect_facts(cond: dict[str, Any], out: set[str]) -> None:
    if "fact" in cond:
        out.add(cond["fact"])
    elif "all" in cond:
        for c in cond["all"]:
            _collect_facts(c, out)
    elif "any" in cond:
        for c in cond["any"]:
            _collect_facts(c, out)
    elif "not" in cond:
        _collect_facts(cond["not"], out)


def compile_ruleset(rules_obj: dict[str, Any]) -> CompiledRuleset:
    try:
        version = str(rules_obj["version"])
        default_obj = rules_obj["default"]
        default_decision = default_obj["decision"]
        default_reason = default_obj["reason"]
        if default_decision not in VALID_DECISIONS or default_reason not in VALID_REASONS:
            raise CompilationError("Invalid default decision or reason")

        compiled_rules: list[CompiledRule] = []
        for r in rules_obj["rules"]:
            rule_id = str(r["id"])
            priority = int(r["priority"])
            enabled = bool(r["enabled"])
            text = str(r["text"])

            cond_text, decision, reason, freeze, stop = _extract_outcome_and_condition(text)
            when = _parse_condition(cond_text)
            refs: set[str] = set()
            _collect_facts(when, refs)

            compiled_rules.append(
                CompiledRule(
                    id=rule_id,
                    priority=priority,
                    enabled=enabled,
                    when=when,
                    decision=decision,
                    reason=reason,
                    freeze=freeze,
                    stop=stop,
                    referenced_facts=refs,
                )
            )

        # Sort by priority ascending, tie-broken by id in ascending code-point order
        compiled_rules.sort(key=lambda rule: (rule.priority, rule.id))

        return CompiledRuleset(
            version=version,
            default_decision=default_decision,
            default_reason=default_reason,
            rules=compiled_rules,
        )
    except CompilationError:
        raise
    except Exception as exc:
        raise CompilationError(f"Failed to compile ruleset: {exc}") from exc
