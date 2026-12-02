import re
import sqlite3
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from .budget_service import get_bill_occurrences_in_month
from .smart_enrichment import (
    _match_known_merchant_entry,
    build_learned_merchant_map,
    clean_raw_merchant_string,
    detect_internal_transfer_account,
    lookup_learned_merchant_name,
    normalize_merchant_fingerprint,
    smart_guess_category_id,
)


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
VALID_RULE_DIRECTIONS = {"any", "expense", "income"}


def normalize_rule_match_type(match_type: Optional[str]) -> str:
    mt = (match_type or "regex").strip().lower()
    return mt if mt in VALID_RULE_MATCH_TYPES else "regex"


def normalize_rule_direction(direction: Optional[str]) -> str:
    d = (direction or "any").strip().lower()
    return d if d in VALID_RULE_DIRECTIONS else "any"


def rule_matches_tx(rule: Dict[str, Any], tx: Dict[str, Any]) -> bool:
    if not rule.get("enabled", 1):
        return False

    direction = normalize_rule_direction(rule.get("direction"))
    tx_amt = float(tx["amount"])
    if direction == "expense" and tx_amt >= 0:
        return False
    if direction == "income" and tx_amt <= 0:
        return False

    pattern = (rule.get("match_merchant_regex") or "").strip()
    has_any_matcher = (
        bool(pattern)
        or rule.get("match_account_id") is not None
        or rule.get("min_amount") is not None
        or rule.get("max_amount") is not None
        or direction != "any"
    )
    if not has_any_matcher:
        return False

    if rule.get("match_account_id") is not None:
        if int(rule["match_account_id"]) != int(tx["account_id"]):
            return False

    if not _amount_matches(
        tx_amt,
        rule.get("min_amount"),
        rule.get("max_amount"),
    ):
        return False

    haystack_raw = tx.get("merchant_raw") or ""
    haystack_clean = tx.get("merchant_clean") or ""
    haystack_cp = tx.get("counterparty_name") or ""
    raw_lower = haystack_raw.lower()
    clean_lower = haystack_clean.lower()
    cp_lower = haystack_cp.lower()

    if pattern:
        match_type = normalize_rule_match_type(rule.get("match_type"))
        if match_type == "contains":
            # Support comma-separated OR terms (e.g. "Shorepoints, Cibo, Global Bazaar")
            terms = [t.strip().lower() for t in pattern.split(",") if t.strip()]
            if not terms:
                terms = [pattern.lower()]
            if not any(
                (t in raw_lower or t in clean_lower or (cp_lower and t in cp_lower))
                for t in terms
            ):
                return False
        elif match_type == "exact":
            needle = pattern.lower().strip()
            if not (
                raw_lower.strip() == needle
                or clean_lower.strip() == needle
                or (cp_lower and cp_lower.strip() == needle)
            ):
                return False
        else:
            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error:
                return False
            if not (
                regex.search(haystack_raw)
                or regex.search(haystack_clean)
                or (haystack_cp and regex.search(haystack_cp))
            ):
                return False

    exclude_raw = (rule.get("exclude_merchant_contains") or "").strip()
    if exclude_raw:
        terms = [t.strip().lower() for t in exclude_raw.split(",") if t.strip()]
        for term in terms:
            if term in raw_lower or term in clean_lower or (cp_lower and term in cp_lower):
                return False

    return True


def _bill_display_name(bill_name: str) -> str:
    """Strips parenthetical amount hints like 'LA Fitness ($29.99)' into clean merchant names."""
    cleaned = re.sub(r"\s*\(\$[\d.,]+\)\s*$", "", (bill_name or "")).strip()
    return cleaned or (bill_name or "")


def _bill_amount_matches(bill: Dict[str, Any], tx_amt: float) -> bool:
    abs_amt = abs(float(tx_amt))
    b_min = bill.get("min_amount")
    b_max = bill.get("max_amount")
    if b_min is not None or b_max is not None:
        bounds = [abs(float(x)) for x in (b_min, b_max) if x is not None]
        if b_min is not None and b_max is not None:
            lo, hi = min(bounds), max(bounds)
            return lo - 0.005 <= abs_amt <= hi + 0.005
        if b_min is not None and b_max is None:
            # Handle negative min stored directly (e.g. min=-300 means <= 300 magnitude if positive was max,
            # whereas min_amount is normally minimum magnitude)
            val = float(b_min)
            if val < 0:
                return abs_amt <= abs(val) + 0.005
            return abs_amt >= val - 0.005
        if b_max is not None and b_min is None:
            val = float(b_max)
            if val < 0:
                return abs_amt >= abs(val) - 0.005
            return abs_amt <= val + 0.005

    # Default sanity floor when no explicit bounds: avoid an $8 reimbursement hitting a $5,100 paycheck
    exp = abs(float(bill.get("expected_amount") or 0.0))
    if exp >= 100.0 and abs_amt < max(15.0, exp * 0.15):
        return False
    return True


def _bill_eligible(
    bill: Dict[str, Any],
    tx_amt: float,
    account_id: Optional[int],
    raw_lower: str,
    clean_lower: str,
    cp_lower: str,
) -> bool:
    bill_flow = (bill.get("flow_type") or "expense").strip().lower()
    if bill_flow == "income" and tx_amt <= 0:
        return False
    if bill_flow != "income" and tx_amt >= 0:
        return False
    if bill.get("account_id") is not None and (account_id is None or int(bill["account_id"]) != int(account_id)):
        return False

    excl = (bill.get("exclude_merchant_contains") or "").strip()
    if excl:
        for term in [t.strip().lower() for t in excl.split(",") if t.strip()]:
            if term in raw_lower or term in clean_lower or (cp_lower and term in cp_lower):
                return False

    if not _bill_amount_matches(bill, tx_amt):
        return False

    return True


def _score_bill_candidate(bill: Dict[str, Any], tx_amt: float, tx_date: Optional[str]) -> Tuple[float, int]:
    exp = max(1.0, abs(float(bill.get("expected_amount") or 0.0)))
    abs_amt = abs(float(tx_amt))
    amt_err = abs(abs_amt - exp) / exp

    day_dist = 0
    if tx_date and len(tx_date) >= 10:
        try:
            d_day = int(tx_date[8:10])
            due_day = int(bill.get("due_day") or d_day)
            raw_diff = abs(d_day - due_day)
            day_dist = min(raw_diff, 31 - raw_diff)
        except (ValueError, TypeError):
            day_dist = 0

    return (amt_err + 0.015 * day_dist, int(bill["id"]))


def _match_bill_3_tier(
    conn: sqlite3.Connection,
    tx: Dict[str, Any],
    bills: List[Dict[str, Any]],
    raw_str: str,
    clean_str: str,
    cp_str: str,
) -> Optional[Dict[str, Any]]:
    """
    3-Tier Smart Recurring Matcher:
      Tier 1: Explicit `match_merchant_regex` (ranks all eligible matches by closest amount + due day)
      Tier 2: Normalized token/truncation match against `bill.name` + amount tolerance
      Tier 3: Unambiguous same-account + exact amount (±$0.50) + unpaid due-date window (±5d)
    """
    tx_amt = float(tx["amount"])
    abs_amt = abs(tx_amt)
    acct_id = int(tx["account_id"]) if tx.get("account_id") is not None else None
    tx_date = (tx.get("tx_date") or "")[:10]
    raw_lower = raw_str.lower()
    clean_lower = clean_str.lower()
    cp_lower = cp_str.lower()

    eligible = [
        b for b in bills
        if _bill_eligible(b, tx_amt, acct_id, raw_lower, clean_lower, cp_lower)
    ]
    if not eligible:
        return None

    # Tier 1: Regex match (evaluate ALL eligible bills & score best fit instead of naive break)
    tier1: List[Dict[str, Any]] = []
    for bill in eligible:
        pattern = (bill.get("match_merchant_regex") or "").strip()
        if not pattern:
            continue
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error:
            continue
        if (
            regex.search(raw_str)
            or regex.search(clean_str)
            or (cp_str and regex.search(cp_str))
        ):
            tier1.append(bill)
    if tier1:
        tier1.sort(key=lambda b: _score_bill_candidate(b, tx_amt, tx_date))
        return tier1[0]

    # Tier 2: Fuzzy token / prefix truncation match (e.g. 'ACH HOLD SOMERSET REGAL B' -> 'Somerset Regal Bank')
    tx_fp = normalize_merchant_fingerprint(f"{raw_str} {clean_str} {cp_str}")
    tx_tokens = [t for t in tx_fp.split() if len(t) >= 3]
    raw_tokens = [t for t in re.findall(r"[a-z0-9]+", f"{raw_lower} {clean_lower} {cp_lower}") if len(t) >= 3]
    tier2: List[Dict[str, Any]] = []
    if tx_tokens or raw_tokens:
        for bill in eligible:
            b_clean_name = _bill_display_name(bill.get("name") or "")
            b_fp = normalize_merchant_fingerprint(b_clean_name)
            b_tokens = [t for t in b_fp.split() if len(t) >= 3]
            if not b_tokens:
                continue
            exp = abs(float(bill.get("expected_amount") or 0.0))
            tol = max(exp * 0.20, 15.0) if exp > 0 else 15.0
            if exp > 0 and abs(abs_amt - exp) > tol:
                continue

            exact_hits = sum(1 for bt in b_tokens if bt in tx_tokens or bt in raw_tokens)
            prefix_hits = 0
            for bt in b_tokens:
                if bt in tx_tokens or bt in raw_tokens:
                    continue
                if any(
                    (len(tt) >= 4 and len(bt) >= 4 and (bt.startswith(tt[:4]) or tt.startswith(bt[:4])))
                    or (len(tt) == 1 and len(bt) >= 3 and bt.startswith(tt))
                    for tt in raw_tokens
                ):
                    prefix_hits += 1

            matched_ok = (
                exact_hits >= 2
                or (len(b_tokens) == 1 and exact_hits == 1)
                or (exact_hits >= 1 and prefix_hits >= 1)
            )
            if matched_ok:
                tier2.append(bill)
    if tier2:
        tier2.sort(key=lambda b: _score_bill_candidate(b, tx_amt, tx_date))
        return tier2[0]

    # Tier 3: Unambiguous account + exact expected amount (±$0.50) + unpaid due-date window (±5d)
    if acct_id is not None and len(tx_date) == 10:
        try:
            tx_dt = date.fromisoformat(tx_date)
        except ValueError:
            tx_dt = None
        if tx_dt is not None:
            month_str = tx_date[:7]
            excl_id = int(tx["id"]) if tx.get("id") is not None else -1
            tier3: List[Dict[str, Any]] = []
            for bill in eligible:
                if bill.get("account_id") is None:
                    continue
                exp = abs(float(bill.get("expected_amount") or 0.0))
                if exp <= 0 or abs(abs_amt - exp) > 0.50:
                    continue
                occs = get_bill_occurrences_in_month(bill, month_str)
                if not occs:
                    continue
                within_window = any(
                    abs((tx_dt - date.fromisoformat(occ)).days) <= 5
                    for occ in occs
                )
                if not within_window:
                    continue
                try:
                    paid_cnt = conn.execute(
                        """
                        SELECT COUNT(*) AS cnt FROM transactions
                        WHERE bill_id = ?
                          AND id != ?
                          AND strftime('%Y-%m', tx_date) = ?
                          AND is_hidden = 0
                          AND COALESCE(is_split_parent, 0) = 0
                        """,
                        (int(bill["id"]), excl_id, month_str),
                    ).fetchone()["cnt"]
                except sqlite3.OperationalError:
                    paid_cnt = 0
                if int(paid_cnt or 0) < len(occs):
                    tier3.append(bill)
            if len(tier3) == 1:
                return tier3[0]

    return None


def evaluate_transaction_enrichment(
    conn: sqlite3.Connection,
    tx: Dict[str, Any],
    rules: Optional[List[Dict[str, Any]]] = None,
    bills: Optional[List[Dict[str, Any]]] = None,
    category_buckets: Optional[Dict[int, str]] = None,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
    enable_smart_fallback: bool = True,
    open_accounts: Optional[List[Dict[str, Any]]] = None,
    learned_merchant_map: Optional[Dict[str, str]] = None,
    history_rows_cache: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Full multi-stage enrichment pipeline:
      1. Ordered User Rules (Merchant Renaming, Category, Bill Link, Transfer Target, Flags)
      2. 3-Tier Smart Recurring Bill & Income Matcher (with Transfer Override Guard)
      2.5 Account-Mask Internal Transfer Detection
      3. Account-Aware / Fuzzy / Amount-Band / Refund-Smart History + Plaid PFC + Heuristics
      4. Transfer / Ignored category bucket sync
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
    tx_amt = float(tx["amount"])
    cp_str = tx.get("counterparty_name") or ""

    # Default smart-cleaned merchant name if clean name equals raw bank string or is empty
    if enable_smart_fallback and (not existing_clean or existing_clean == raw_str):
        known_brand = _match_known_merchant_entry(raw_str, amount=tx_amt)
        if known_brand:
            initial_clean = known_brand[1]
        else:
            learned_name = lookup_learned_merchant_name(conn, raw_str, learned_map=learned_merchant_map)
            initial_clean = learned_name or clean_raw_merchant_string(raw_str, amount=tx_amt)
    else:
        initial_clean = existing_clean or raw_str

    result: Dict[str, Any] = {
        "merchant_clean": initial_clean,
        "category_id": tx.get("category_id"),
        "is_bill": int(tx.get("is_bill") or 0),
        "bill_id": tx.get("bill_id"),
        "is_transfer": int(tx.get("is_transfer") or 0),
        "transfer_account_id": tx.get("transfer_account_id"),
        "is_hidden": int(tx.get("is_hidden") or 0),
        "exclude_from_budget": int(tx.get("exclude_from_budget") or 0),
        "exclude_from_reports": int(tx.get("exclude_from_reports") or 0),
        "include_transfer_in_budget": int(tx.get("include_transfer_in_budget") or 0),
        "include_transfer_in_reports": int(tx.get("include_transfer_in_reports") or 0),
        "is_reviewed": int(tx.get("is_reviewed") or 0),
        "tags": tx.get("tags") or "",
        "matched_rule_id": None,
    }

    # Stage 1: Evaluate ordered user rules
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
            if rule.get("set_transfer_account_id") is not None and "transfer_account" not in set_fields_locked:
                result["transfer_account_id"] = int(rule["set_transfer_account_id"])
                if "transfer" not in set_fields_locked:
                    result["is_transfer"] = 1
                    set_fields_locked.add("transfer")
                set_fields_locked.add("transfer_account")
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

    # Stage 2: 3-Tier Smart Recurring Bills, Subscriptions & Income Matcher
    matched_bill = None
    if result["bill_id"] is not None:
        matched_bill = next((b for b in bills if int(b["id"]) == int(result["bill_id"])), None)
    elif "is_bill" not in set_fields_locked and abs(tx_amt) > 0:
        matched_bill = _match_bill_3_tier(
            conn,
            tx=tx,
            bills=bills,
            raw_str=raw_str,
            clean_str=result["merchant_clean"] or "",
            cp_str=cp_str,
        )
        if matched_bill is not None:
            result["bill_id"] = matched_bill["id"]
            result["is_bill"] = 1

    if matched_bill is not None:
        if result["category_id"] is None and matched_bill.get("category_id") is not None:
            result["category_id"] = matched_bill["category_id"]
        if "merchant" not in set_fields_locked:
            b_clean = _bill_display_name(matched_bill.get("name") or "")
            if b_clean and (
                not existing_clean
                or existing_clean == raw_str
                or len(existing_clean) > len(b_clean) + 6
                or "loan payment" in existing_clean.lower()
                or "ach hold" in existing_clean.lower()
            ):
                result["merchant_clean"] = b_clean
        if "ex_budget" not in set_fields_locked and matched_bill.get("exclude_from_budget"):
            result["exclude_from_budget"] = 1
        if "ex_reports" not in set_fields_locked and matched_bill.get("exclude_from_reports"):
            result["exclude_from_reports"] = 1
        if matched_bill.get("include_transfer_in_budget"):
            result["include_transfer_in_budget"] = 1
        if matched_bill.get("include_transfer_in_reports"):
            result["include_transfer_in_reports"] = 1
        if "reviewed" not in set_fields_locked and matched_bill.get("auto_mark_reviewed"):
            result["is_reviewed"] = 1

        # Transfer Override Guard: non-transfer recurring bills clear Plaid TRANSFER_OUT misclassification
        bill_cat_bucket = (
            category_buckets.get(int(matched_bill["category_id"]))
            if matched_bill.get("category_id") is not None
            else None
        )
        is_bill_transfer = (
            matched_bill.get("transfer_account_id") is not None
            or bill_cat_bucket == "transfer"
            or bool(matched_bill.get("include_transfer_in_budget"))
            or bool(matched_bill.get("include_transfer_in_reports"))
        )
        if is_bill_transfer:
            if "transfer" not in set_fields_locked and not tx.get("transfer_unlinked"):
                result["is_transfer"] = 1
            if "transfer_account" not in set_fields_locked and matched_bill.get("transfer_account_id") is not None and not tx.get("transfer_unlinked"):
                result["transfer_account_id"] = int(matched_bill["transfer_account_id"])
        else:
            if "transfer" not in set_fields_locked:
                result["is_transfer"] = 0
            if "transfer_account" not in set_fields_locked:
                result["transfer_account_id"] = None

    # Stage 2.5: Embedded Account-Mask Transfer Detection (e.g. Acct# 8623, Brk 1385, XXXXXX3145)
    if (
        enable_smart_fallback
        and result["bill_id"] is None
        and not tx.get("transfer_unlinked")
        and "transfer" not in set_fields_locked
        and result.get("transfer_account_id") is None
    ):
        mask_hit = detect_internal_transfer_account(
            conn, tx, open_accounts=open_accounts, cat_lookup=cat_lookup
        )
        if mask_hit:
            result["is_transfer"] = 1
            result["transfer_account_id"] = mask_hit["transfer_account_id"]
            if "category" not in set_fields_locked and result["category_id"] is None and mask_hit.get("category_id") is not None:
                result["category_id"] = mask_hit["category_id"]
            if "merchant" not in set_fields_locked and (not existing_clean or existing_clean == raw_str):
                result["merchant_clean"] = mask_hit["merchant_clean"]

    # Stage 3: Smart Auto-Categorizer when NO rule, bill, or mask-transfer set a category
    if enable_smart_fallback and result["category_id"] is None:
        guessed_cat = smart_guess_category_id(
            conn,
            merchant_raw=raw_str,
            merchant_clean=result["merchant_clean"],
            amount=tx_amt,
            cat_lookup=cat_lookup,
            raw_payload=tx.get("raw_payload"),
            account_id=tx.get("account_id"),
            exclude_tx_id=tx.get("id"),
            history_rows_cache=history_rows_cache,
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
    open_accounts = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, account_type, mask FROM accounts WHERE COALESCE(is_closed, 0) = 0"
        ).fetchall()
    ]
    learned_map = build_learned_merchant_map(conn)

    # Preload categorized history once for the batch
    raw_hist = conn.execute(
        """
        SELECT id, account_id, merchant_raw, merchant_clean, amount, category_id
        FROM transactions
        WHERE COALESCE(is_split_parent, 0) = 0
          AND is_hidden = 0
          AND category_id IS NOT NULL
        """
    ).fetchall()
    history_rows_cache: List[Dict[str, Any]] = []
    for hr in raw_hist:
        d = dict(hr)
        d["_fp_raw"] = normalize_merchant_fingerprint(d.get("merchant_raw"))
        d["_fp_clean"] = normalize_merchant_fingerprint(d.get("merchant_clean"))
        history_rows_cache.append(d)

    clauses = ["COALESCE(is_split_parent, 0) = 0"]
    if only_uncategorized:
        clauses.append("category_id IS NULL")
    where_clause = "WHERE " + " AND ".join(clauses)
    tx_rows = conn.execute(f"SELECT * FROM transactions {where_clause}").fetchall()

    updated_count = 0
    for row in tx_rows:
        tx = dict(row)
        is_reviewed_existing = bool(int(tx.get("is_reviewed") or 0)) and not only_uncategorized
        enriched = evaluate_transaction_enrichment(
            conn,
            tx,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
            cat_lookup=cat_lookup,
            enable_smart_fallback=not is_reviewed_existing,
            open_accounts=open_accounts,
            learned_merchant_map=learned_map,
            history_rows_cache=history_rows_cache,
        )
        # Never overwrite manual edits on already-reviewed transactions unless an explicit Rule or Bill matched
        if is_reviewed_existing and enriched["matched_rule_id"] is None and enriched["bill_id"] is None:
            continue

        changed = (
            enriched["merchant_clean"] != (tx["merchant_clean"] or "")
            or enriched["category_id"] != tx["category_id"]
            or enriched["is_bill"] != int(tx["is_bill"] or 0)
            or enriched["bill_id"] != tx["bill_id"]
            or enriched["is_transfer"] != int(tx["is_transfer"] or 0)
            or enriched["transfer_account_id"] != tx.get("transfer_account_id")
            or enriched["is_hidden"] != int(tx["is_hidden"] or 0)
            or enriched["exclude_from_budget"] != int(tx.get("exclude_from_budget") or 0)
            or enriched["exclude_from_reports"] != int(tx.get("exclude_from_reports") or 0)
            or enriched["include_transfer_in_budget"] != int(tx.get("include_transfer_in_budget") or 0)
            or enriched["include_transfer_in_reports"] != int(tx.get("include_transfer_in_reports") or 0)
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
                    transfer_account_id = ?,
                    is_hidden = ?,
                    exclude_from_budget = ?,
                    exclude_from_reports = ?,
                    include_transfer_in_budget = ?,
                    include_transfer_in_reports = ?,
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
                    enriched["transfer_account_id"],
                    enriched["is_hidden"],
                    enriched["exclude_from_budget"],
                    enriched["exclude_from_reports"],
                    enriched["include_transfer_in_budget"],
                    enriched["include_transfer_in_reports"],
                    enriched["is_reviewed"],
                    enriched["tags"],
                    tx["id"],
                ),
            )
            updated_count += 1

    from .transfer_service import auto_link_transfers

    linked = auto_link_transfers(conn)
    return {"evaluated": len(tx_rows), "updated": updated_count, "linked_transfers": linked["linked_pairs"]}


def consolidate_redundant_bill_rules(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Migrates matching/flag/bound metadata from rules that target `set_bill_id` directly
    onto the corresponding `bills` row, and removes the redundant shadow rule whenever
    the rule has no extra rule-only action (such as `set_tags` or `set_is_hidden`).
    """
    rule_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM rules WHERE set_bill_id IS NOT NULL ORDER BY priority ASC, id ASC"
        ).fetchall()
    ]
    deleted_ids: List[int] = []
    consolidated = 0

    for r in rule_rows:
        bill_id = int(r["set_bill_id"])
        bill_row = conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not bill_row:
            continue
        bill = dict(bill_row)

        updates: Dict[str, Any] = {}
        r_min, r_max = r.get("min_amount"), r.get("max_amount")
        if (r_min is not None or r_max is not None) and bill.get("min_amount") is None and bill.get("max_amount") is None:
            if r_min is not None and r_max is not None:
                lo, hi = sorted([abs(float(r_min)), abs(float(r_max))])
                updates["min_amount"] = round(lo, 2)
                updates["max_amount"] = round(hi, 2)
            elif r_min is not None:
                val = float(r_min)
                if val < 0:
                    updates["max_amount"] = round(abs(val), 2)
                else:
                    updates["min_amount"] = round(val, 2)
            elif r_max is not None:
                val = float(r_max)
                if val < 0:
                    updates["min_amount"] = round(abs(val), 2)
                else:
                    updates["max_amount"] = round(val, 2)

        if (r.get("exclude_merchant_contains") or "").strip() and not (bill.get("exclude_merchant_contains") or "").strip():
            updates["exclude_merchant_contains"] = r["exclude_merchant_contains"].strip()

        if r.get("set_is_reviewed") and not bill.get("auto_mark_reviewed"):
            updates["auto_mark_reviewed"] = 1

        if r.get("set_exclude_from_budget") and not bill.get("exclude_from_budget"):
            updates["exclude_from_budget"] = 1

        if r.get("set_exclude_from_reports") and not bill.get("exclude_from_reports"):
            updates["exclude_from_reports"] = 1

        if r.get("match_account_id") is not None and bill.get("account_id") is None:
            updates["account_id"] = int(r["match_account_id"])

        if (r.get("match_merchant_regex") or "").strip() and not (bill.get("match_merchant_regex") or "").strip():
            mt = normalize_rule_match_type(r.get("match_type"))
            raw_pat = r["match_merchant_regex"].strip()
            if mt == "regex":
                updates["match_merchant_regex"] = raw_pat
            else:
                terms = [re.escape(t.strip()) for t in raw_pat.split(",") if t.strip()]
                updates["match_merchant_regex"] = "|".join(terms) if terms else re.escape(raw_pat)

        if updates:
            set_sql = ", ".join(f"{k} = ?" for k in updates.keys())
            conn.execute(
                f"UPDATE bills SET {set_sql} WHERE id = ?",
                [*updates.values(), bill_id],
            )

        has_rule_only_effect = bool((r.get("set_tags") or "").strip()) or (r.get("set_is_hidden") is not None)
        if not has_rule_only_effect:
            conn.execute("DELETE FROM rules WHERE id = ?", (int(r["id"]),))
            deleted_ids.append(int(r["id"]))
        consolidated += 1

    return {"consolidated": consolidated, "deleted_rule_ids": deleted_ids}
