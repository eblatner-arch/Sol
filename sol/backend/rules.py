import re
import sqlite3
from typing import Any, Dict, List, Optional

from .smart_enrichment import clean_raw_merchant_string, smart_guess_category_id


def validate_regex(pattern: Optional[str]) -> None:
    if pattern is not None and pattern.strip() != "":
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regular expression '{pattern}': {exc}") from exc


def _amount_matches(amount: float, min_amount: Optional[float], max_amount: Optional[float]) -> bool:
    if min_amount is None and max_amount is None:
        return True
    has_negative_bound = (min_amount is not None and min_amount < 0) or (
        max_amount is not None and max_amount < 0
    )
    target = amount if has_negative_bound else abs(amount)
    if min_amount is not None and target < min_amount:
        return False
    if max_amount is not None and target > max_amount:
        return False
    return True


VALID_RULE_MATCH_TYPES = {"contains", "exact", "regex"}


def normalize_rule_match_type(match_type: Optional[str]) -> str:
    mt = (match_type or "regex").strip().lower()
    return mt if mt in VALID_RULE_MATCH_TYPES else "regex"


def rule_matches_tx(rule: Dict[str, Any], tx: Dict[str, Any]) -> bool:
    if not rule.get("enabled", 1):
        return False

    pattern = (rule.get("match_merchant_regex") or "").strip()
    has_any_matcher = (
        bool(pattern)
        or rule.get("match_account_id") is not None
        or rule.get("min_amount") is not None
        or rule.get("max_amount") is not None
    )
    if not has_any_matcher:
        return False

    if rule.get("match_account_id") is not None:
        if int(rule["match_account_id"]) != int(tx["account_id"]):
            return False

    if not _amount_matches(
        float(tx["amount"]),
        rule.get("min_amount"),
        rule.get("max_amount"),
    ):
        return False

    haystack_raw = tx.get("merchant_raw") or ""
    haystack_clean = tx.get("merchant_clean") or ""
    raw_lower = haystack_raw.lower()
    clean_lower = haystack_clean.lower()

    if pattern:
        match_type = normalize_rule_match_type(rule.get("match_type"))
        if match_type == "contains":
            needle = pattern.lower()
            if not (needle in raw_lower or needle in clean_lower):
                return False
        elif match_type == "exact":
            needle = pattern.lower()
            if not (raw_lower.strip() == needle or clean_lower.strip() == needle):
                return False
        else:
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error:
                return False
            if not (regex.search(haystack_raw) or regex.search(haystack_clean)):
                return False

    exclude_raw = (rule.get("exclude_merchant_contains") or "").strip()
    if exclude_raw:
        terms = [t.strip().lower() for t in exclude_raw.split(",") if t.strip()]
        for term in terms:
            if term in raw_lower or term in clean_lower:
                return False

    return True


def evaluate_transaction_enrichment(
    conn: sqlite3.Connection,
    tx: Dict[str, Any],
    rules: Optional[List[Dict[str, Any]]] = None,
    bills: Optional[List[Dict[str, Any]]] = None,
    category_buckets: Optional[Dict[int, str]] = None,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
    enable_smart_fallback: bool = True,
) -> Dict[str, Any]:
    """
    Full 3-stage enrichment pipeline (Monarch / Simplifi style):
      1. Ordered User Rules (Merchant Renaming, Category, Bill Link, Hide Flags, Review, Tags)
      2. Active Recurring Bill Auto-Matchers
      3. Smart Built-In Merchant Cleaner & Heuristic Auto-Categorizer when no rule matched!
    """
    if rules is None:
        rows = conn.execute(
            "SELECT * FROM rules WHERE enabled = 1 ORDER BY priority ASC, id ASC"
        ).fetchall()
        rules = [dict(r) for r in rows]

    if bills is None:
        bill_rows = conn.execute(
            "SELECT * FROM bills WHERE is_active = 1 ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        bills = [dict(b) for b in bill_rows]

    if cat_lookup is None:
        cat_rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        cat_lookup = [dict(r) for r in cat_rows]

    if category_buckets is None:
        category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_lookup}

    raw_str = tx.get("merchant_raw") or ""
    existing_clean = tx.get("merchant_clean") or ""

    # Default smart-cleaned merchant name if clean name equals raw bank string or is empty
    initial_clean = (
        clean_raw_merchant_string(raw_str)
        if (enable_smart_fallback and (not existing_clean or existing_clean == raw_str))
        else (existing_clean or raw_str)
    )

    result = {
        "merchant_clean": initial_clean,
        "category_id": tx.get("category_id"),
        "is_bill": int(tx.get("is_bill") or 0),
        "bill_id": tx.get("bill_id"),
        "is_transfer": int(tx.get("is_transfer") or 0),
        "is_hidden": int(tx.get("is_hidden") or 0),
        "exclude_from_budget": int(tx.get("exclude_from_budget") or 0),
        "exclude_from_reports": int(tx.get("exclude_from_reports") or 0),
        "is_reviewed": int(tx.get("is_reviewed") or 0),
        "tags": tx.get("tags") or "",
        "matched_rule_id": None,
    }

    # Stage 1: Evaluate ordered user rules (supports cumulative renaming rule + categorization rule!)
    # Notice: A dedicated Merchant Renaming rule (priority 10, sets merchant only) can clean the name,
    # and a subsequent rule (or the same rule) can set category_id — higher priority always wins per field!
    set_fields_locked = set()
    for rule in rules:
        if rule_matches_tx(rule, tx):
            if result["matched_rule_id"] is None:
                result["matched_rule_id"] = rule["id"]
            if rule.get("set_merchant") and "merchant" not in set_fields_locked:
                result["merchant_clean"] = rule["set_merchant"]
                set_fields_locked.add("merchant")
            if rule.get("set_category_id") is not None and "category" not in set_fields_locked:
                result["category_id"] = rule["set_category_id"]
                set_fields_locked.add("category")
            if rule.get("set_bill_id") is not None and "bill" not in set_fields_locked:
                result["bill_id"] = rule["set_bill_id"]
                result["is_bill"] = 1
                set_fields_locked.add("bill")
            if rule.get("set_is_bill") is not None and "is_bill" not in set_fields_locked:
                result["is_bill"] = int(rule["set_is_bill"])
                if result["is_bill"] == 0:
                    result["bill_id"] = None
                set_fields_locked.add("is_bill")
            if rule.get("set_is_transfer") is not None and "transfer" not in set_fields_locked:
                result["is_transfer"] = int(rule["set_is_transfer"])
                set_fields_locked.add("transfer")
            if rule.get("set_is_hidden") is not None and "hidden" not in set_fields_locked:
                result["is_hidden"] = int(rule["set_is_hidden"])
                set_fields_locked.add("hidden")
            if rule.get("set_exclude_from_budget") is not None and "ex_budget" not in set_fields_locked:
                result["exclude_from_budget"] = int(rule["set_exclude_from_budget"])
                set_fields_locked.add("ex_budget")
            if rule.get("set_exclude_from_reports") is not None and "ex_reports" not in set_fields_locked:
                result["exclude_from_reports"] = int(rule["set_exclude_from_reports"])
                set_fields_locked.add("ex_reports")
            if rule.get("set_is_reviewed") is not None and "reviewed" not in set_fields_locked:
                result["is_reviewed"] = int(rule["set_is_reviewed"])
                set_fields_locked.add("reviewed")
            if rule.get("set_tags") and "tags" not in set_fields_locked:
                result["tags"] = rule["set_tags"]
                set_fields_locked.add("tags")

    # Stage 2: Auto-match active recurring Bills, Subscriptions & Recurring Income
    tx_amt = float(tx["amount"])
    if result["bill_id"] is None and "is_bill" not in set_fields_locked and abs(tx_amt) > 0:
        haystack_raw = raw_str
        haystack_clean = result["merchant_clean"] or ""
        for bill in bills:
            bill_flow = (bill.get("flow_type") or "expense").strip().lower()
            if bill_flow == "income" and tx_amt <= 0:
                continue
            if bill_flow != "income" and tx_amt >= 0:
                continue
            if bill.get("account_id") is not None and int(bill["account_id"]) != int(tx["account_id"]):
                continue
            pattern = (bill.get("match_merchant_regex") or "").strip()
            if not pattern:
                continue
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error:
                continue
            if regex.search(haystack_raw) or regex.search(haystack_clean):
                result["bill_id"] = bill["id"]
                result["is_bill"] = 1
                if result["category_id"] is None and bill.get("category_id") is not None:
                    result["category_id"] = bill["category_id"]
                break

    # Stage 3: Smart Auto-Categorizer when NO rule or bill set a category!
    if enable_smart_fallback and result["category_id"] is None:
        guessed_cat = smart_guess_category_id(
            conn,
            merchant_raw=raw_str,
            merchant_clean=result["merchant_clean"],
            amount=float(tx["amount"]),
            cat_lookup=cat_lookup,
            raw_payload=tx.get("raw_payload"),
            exclude_tx_id=tx.get("id"),
        )
        if guessed_cat is not None:
            result["category_id"] = guessed_cat

    # Stage 4: Sync transfer / hidden flags when assigned to a Transfer or Ignored category
    if result["category_id"] is not None:
        bucket = category_buckets.get(int(result["category_id"]))
        if bucket == "transfer" and "transfer" not in set_fields_locked and not tx.get("transfer_unlinked"):
            result["is_transfer"] = 1
        elif bucket == "ignored" and "hidden" not in set_fields_locked:
            result["is_hidden"] = 1

    return result


def preview_rule(conn: sqlite3.Connection, rule_payload: Dict[str, Any], limit: int = 25) -> Dict[str, Any]:
    if normalize_rule_match_type(rule_payload.get("match_type")) == "regex":
        validate_regex(rule_payload.get("match_merchant_regex"))
    tx_rows = conn.execute(
        """
        SELECT t.*, a.name AS account_name, c.name AS category_name
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE COALESCE(t.is_split_parent, 0) = 0
        ORDER BY t.tx_date DESC, t.id DESC
        """
    ).fetchall()

    candidate = dict(rule_payload)
    candidate["enabled"] = 1

    matches = []
    for row in tx_rows:
        tx_dict = dict(row)
        if rule_matches_tx(candidate, tx_dict):
            matches.append(tx_dict)

    return {
        "total_matches": len(matches),
        "sample_matches": matches[:limit],
    }


def apply_rules_to_existing(
    conn: sqlite3.Connection,
    only_uncategorized: bool = False,
) -> Dict[str, Any]:
    rules = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM rules WHERE enabled = 1 ORDER BY priority ASC, id ASC"
        ).fetchall()
    ]
    bills = [
        dict(b)
        for b in conn.execute(
            "SELECT * FROM bills WHERE is_active = 1 ORDER BY sort_order ASC, id ASC"
        ).fetchall()
    ]
    cat_rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
    cat_lookup = [dict(r) for r in cat_rows]
    category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_lookup}

    clauses = ["COALESCE(is_split_parent, 0) = 0"]
    if only_uncategorized:
        clauses.append("category_id IS NULL")
    where_clause = "WHERE " + " AND ".join(clauses)
    tx_rows = conn.execute(f"SELECT * FROM transactions {where_clause}").fetchall()

    updated_count = 0
    for row in tx_rows:
        tx = dict(row)
        enriched = evaluate_transaction_enrichment(
            conn,
            tx,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
            cat_lookup=cat_lookup,
            enable_smart_fallback=True,
        )
        changed = (
            enriched["merchant_clean"] != (tx["merchant_clean"] or "")
            or enriched["category_id"] != tx["category_id"]
            or enriched["is_bill"] != int(tx["is_bill"] or 0)
            or enriched["bill_id"] != tx["bill_id"]
            or enriched["is_transfer"] != int(tx["is_transfer"] or 0)
            or enriched["is_hidden"] != int(tx["is_hidden"] or 0)
            or enriched["exclude_from_budget"] != int(tx.get("exclude_from_budget") or 0)
            or enriched["exclude_from_reports"] != int(tx.get("exclude_from_reports") or 0)
            or enriched["is_reviewed"] != int(tx.get("is_reviewed") or 0)
            or enriched["tags"] != (tx.get("tags") or "")
        )
        if changed:
            conn.execute(
                """
                UPDATE transactions
                SET merchant_clean = ?,
                    category_id = ?,
                    is_bill = ?,
                    bill_id = ?,
                    is_transfer = ?,
                    is_hidden = ?,
                    exclude_from_budget = ?,
                    exclude_from_reports = ?,
                    is_reviewed = ?,
                    tags = ?
                WHERE id = ?
                """,
                (
                    enriched["merchant_clean"],
                    enriched["category_id"],
                    enriched["is_bill"],
                    enriched["bill_id"],
                    enriched["is_transfer"],
                    enriched["is_hidden"],
                    enriched["exclude_from_budget"],
                    enriched["exclude_from_reports"],
                    enriched["is_reviewed"],
                    enriched["tags"],
                    tx["id"],
                ),
            )
            updated_count += 1

    from .transfer_service import auto_link_transfers

    linked = auto_link_transfers(conn)
    return {"evaluated": len(tx_rows), "updated": updated_count, "linked_transfers": linked["linked_pairs"]}
