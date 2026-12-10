from __future__ import annotations

import unicodedata
from typing import Any

from app.models import CompiledRule, CompiledRuleset

_SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _eval_leaf(fact_val: Any, op: str, rule_val: Any) -> bool:
    if op == "is_missing":
        return fact_val is None

    # Every other operator is false if fact is missing (None)
    if fact_val is None:
        return False

    if op == "eq":
        return type(fact_val) is type(rule_val) and fact_val == rule_val

    if op == "neq":
        if type(fact_val) is not type(rule_val):
            return False
        return fact_val != rule_val

    if op in ("gt", "gte", "lt", "lte"):
        if type(fact_val) is not int or type(rule_val) is not int:
            return False
        if op == "gt":
            return fact_val > rule_val
        if op == "gte":
            return fact_val >= rule_val
        if op == "lt":
            return fact_val < rule_val
        return fact_val <= rule_val

    if op == "in":
        if not isinstance(rule_val, list):
            return False
        return any(type(e) is type(fact_val) and e == fact_val for e in rule_val)

    if op == "not_in":
        if not isinstance(rule_val, list):
            return False
        return not any(type(e) is type(fact_val) and e == fact_val for e in rule_val)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(rule_val, list):
            return False
        norm_fact = unicodedata.normalize("NFC", fact_val).lower()
        for elem in rule_val:
            if isinstance(elem, str):
                norm_elem = unicodedata.normalize("NFC", elem).lower()
                if norm_elem in norm_fact:
                    return True
        return False

    return False


def eval_condition(cond: dict[str, Any], facts_lookup: dict[str, Any]) -> bool:
    if "fact" in cond:
        return _eval_leaf(
            facts_lookup.get(cond["fact"]),
            cond["op"],
            cond.get("value"),
        )
    if "all" in cond:
        return all(eval_condition(c, facts_lookup) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, facts_lookup) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], facts_lookup)
    return False


def evaluate_ruleset(
    ruleset: CompiledRuleset,
    facts_lookup: dict[str, Any],
) -> tuple[str, list[str], list[str], bool]:
    """Evaluate compiled ruleset against facts_lookup.

    Returns (decision, reason_codes, matched_rule_ids, freeze).
    """
    matched_rules: list[CompiledRule] = []
    for rule in ruleset.rules:
        if not rule.enabled:
            continue
        if eval_condition(rule.when, facts_lookup):
            matched_rules.append(rule)
            if rule.stop:
                break

    if not matched_rules:
        return (
            ruleset.default_decision,
            [ruleset.default_reason],
            [],
            False,
        )

    best_decision = max(matched_rules, key=lambda r: _SEVERITY[r.decision]).decision
    matched_ids = [r.id for r in matched_rules]

    reasons: list[str] = []
    for r in matched_rules:
        if r.reason != "NONE" and r.reason not in reasons:
            reasons.append(r.reason)
    if not reasons:
        reasons = ["NONE"]

    freeze = (
        best_decision == "DECLINE"
        and any(r.decision == "DECLINE" and r.freeze for r in matched_rules)
    )

    return best_decision, reasons, matched_ids, freeze
