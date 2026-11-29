import csv
import hashlib
import io
import json
import re
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .rules import evaluate_transaction_enrichment


CSV_PRESETS: Dict[str, Dict[str, Any]] = {
    "auto": {
        "label": "Auto-Detect Columns",
        "date_col": "",
        "merchant_col": "",
        "amount_col": "",
        "debit_col": "",
        "credit_col": "",
        "category_col": "",
        "notes_col": "",
        "sign_convention": "negative_outflow",  # 'negative_outflow' | 'positive_outflow'
    },
    "monarch": {
        "label": "Monarch Money CSV",
        "date_col": "Date",
        "merchant_col": "Merchant",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "category_col": "Category",
        "notes_col": "Notes",
        "sign_convention": "negative_outflow",
    },
    "simplifi": {
        "label": "Quicken Simplifi CSV",
        "date_col": "Date",
        "merchant_col": "Payee",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "category_col": "Category",
        "notes_col": "Notes",
        "sign_convention": "negative_outflow",
    },
    "chase": {
        "label": "Chase Bank / Card CSV",
        "date_col": "Transaction Date",
        "merchant_col": "Description",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "category_col": "Category",
        "notes_col": "Memo",
        "sign_convention": "negative_outflow",
    },
    "amex": {
        "label": "American Express CSV",
        "date_col": "Date",
        "merchant_col": "Description",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "category_col": "Category",
        "notes_col": "Extended Details",
        "sign_convention": "positive_outflow",  # Amex exports charges as positive numbers!
    },
    "capital_one": {
        "label": "Capital One (Debit / Credit Split)",
        "date_col": "Transaction Date",
        "merchant_col": "Description",
        "amount_col": "",
        "debit_col": "Debit",
        "credit_col": "Credit",
        "category_col": "Category",
        "notes_col": "",
        "sign_convention": "negative_outflow",
    },
    "generic": {
        "label": "Generic Bank CSV",
        "date_col": "Date",
        "merchant_col": "Description",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "category_col": "Category",
        "notes_col": "Notes",
        "sign_convention": "negative_outflow",
    },
}


DATE_FORMATS = [
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%b %d, %Y",
    "%d/%m/%Y",
]


def parse_flexible_date(raw_val: str) -> str:
    val = (raw_val or "").strip()
    if not val:
        raise ValueError("Empty date")
    # Strip trailing timestamp if ISO-like
    if "T" in val:
        val = val.split("T", 1)[0]
    elif " " in val and len(val) > 12 and val[4:5] == "-":
        val = val.split(" ", 1)[0]

    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: '{raw_val}'")


def parse_currency_amount(raw_val: str) -> float:
    val = (raw_val or "").strip()
    if not val:
        return 0.0
    is_paren_negative = val.startswith("(") and val.endswith(")")
    cleaned = re.sub(r"[^0-9.\-+]", "", val)
    if not cleaned or cleaned in ("-", "+", "."):
        return 0.0
    num = float(cleaned)
    if is_paren_negative and num > 0:
        num = -num
    return round(num, 2)


def normalize_merchant_for_hash(merchant: str) -> str:
    cleaned = re.sub(r"\s+", " ", (merchant or "").strip().lower())
    return cleaned


def compute_csv_tx_hash(
    account_id: int,
    tx_date: str,
    amount: float,
    merchant_raw: str,
    occurrence_index: int,
) -> str:
    norm_merchant = normalize_merchant_for_hash(merchant_raw)
    canonical = f"csv|{account_id}|{tx_date}|{amount:.2f}|{norm_merchant}|{occurrence_index}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:28]
    return f"csv_{digest}"


def _auto_detect_mapping(headers: List[str]) -> Dict[str, str]:
    lower_map = {h.strip().lower(): h for h in headers if h}

    def pick(candidates: List[str]) -> str:
        for cand in candidates:
            if cand in lower_map:
                return lower_map[cand]
        for cand in candidates:
            for low_h, orig_h in lower_map.items():
                if cand in low_h:
                    return orig_h
        return ""

    date_col = pick(["transaction date", "posted date", "posting date", "tx_date", "date"])
    merchant_col = pick(["merchant_clean", "merchant", "payee", "description", "original description", "name", "memo"])
    amount_col = pick(["amount", "transaction amount", "value"])
    debit_col = pick(["debit", "withdrawal", "outflow", "charge"])
    credit_col = pick(["credit", "deposit", "inflow", "payment"])
    category_col = pick(["category", "subcategory"])
    notes_col = pick(["notes", "note", "memo", "extended details"])

    return {
        "date_col": date_col,
        "merchant_col": merchant_col,
        "amount_col": amount_col if not (debit_col and credit_col and not amount_col) else amount_col,
        "debit_col": debit_col if not amount_col else "",
        "credit_col": credit_col if not amount_col else "",
        "category_col": category_col,
        "notes_col": notes_col,
    }


def resolve_mapping(headers: List[str], preset: str = "auto", custom_mapping: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    auto = _auto_detect_mapping(headers)
    preset_cfg = dict(CSV_PRESETS.get(preset, CSV_PRESETS["auto"]))
    header_set = set(headers)

    resolved = {
        "date_col": preset_cfg["date_col"] if preset_cfg["date_col"] in header_set else auto["date_col"],
        "merchant_col": preset_cfg["merchant_col"] if preset_cfg["merchant_col"] in header_set else auto["merchant_col"],
        "amount_col": preset_cfg["amount_col"] if preset_cfg["amount_col"] in header_set else auto["amount_col"],
        "debit_col": preset_cfg["debit_col"] if preset_cfg["debit_col"] in header_set else auto["debit_col"],
        "credit_col": preset_cfg["credit_col"] if preset_cfg["credit_col"] in header_set else auto["credit_col"],
        "category_col": preset_cfg["category_col"] if preset_cfg["category_col"] in header_set else auto["category_col"],
        "notes_col": preset_cfg["notes_col"] if preset_cfg["notes_col"] in header_set else auto["notes_col"],
        "sign_convention": preset_cfg.get("sign_convention", "negative_outflow"),
    }

    if custom_mapping:
        for k in ("date_col", "merchant_col", "amount_col", "debit_col", "credit_col", "category_col", "notes_col", "sign_convention"):
            val = custom_mapping.get(k)
            if val is not None and val != "":
                resolved[k] = val

    return resolved


def parse_and_stage_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: int,
    preset: str = "auto",
    custom_mapping: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    # Strip UTF-8 BOM if present
    cleaned_text = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned_text))
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise ValueError("CSV file appears empty or has no header row.")

    mapping = resolve_mapping(headers, preset=preset, custom_mapping=custom_mapping)
    date_col = mapping["date_col"]
    merchant_col = mapping["merchant_col"]
    amount_col = mapping["amount_col"]
    debit_col = mapping["debit_col"]
    credit_col = mapping["credit_col"]
    category_col = mapping["category_col"]
    notes_col = mapping["notes_col"]
    sign_convention = mapping.get("sign_convention", "negative_outflow")

    if not date_col or date_col not in headers:
        raise ValueError(f"Could not find a Date column in headers: {headers}")
    if not merchant_col or merchant_col not in headers:
        raise ValueError(f"Could not find a Merchant/Description column in headers: {headers}")
    if (not amount_col or amount_col not in headers) and not (debit_col in headers or credit_col in headers):
        raise ValueError(f"Could not find an Amount or Debit/Credit column in headers: {headers}")

    # Lookup existing external_tx_ids on this account for duplicate preview
    existing_ids = {
        r["external_tx_id"]
        for r in conn.execute(
            "SELECT external_tx_id FROM transactions WHERE account_id = ? AND external_tx_id IS NOT NULL",
            (account_id,),
        ).fetchall()
    }

    # Lookup categories by case-insensitive name for CSV category matching
    cat_rows = conn.execute("SELECT id, name, group_name, budget_bucket FROM categories").fetchall()
    cat_by_name = {r["name"].strip().lower(): dict(r) for r in cat_rows}
    category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_rows}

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

    occurrence_counters: Dict[Tuple[str, float, str], int] = {}
    staged_rows: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for idx, row in enumerate(reader, start=2):
        # Skip completely blank lines
        if not any((v or "").strip() for v in row.values() if v is not None):
            continue
        try:
            tx_date = parse_flexible_date(row.get(date_col, ""))
        except ValueError as exc:
            warnings.append(f"Row {idx}: {exc}")
            continue

        merchant_raw = (row.get(merchant_col) or "").strip() or "Unknown Merchant"

        if amount_col and amount_col in headers and (row.get(amount_col) or "").strip() != "":
            raw_amt = parse_currency_amount(row.get(amount_col, "0"))
            amount = -raw_amt if sign_convention == "positive_outflow" else raw_amt
        else:
            debit_val = abs(parse_currency_amount(row.get(debit_col, "0"))) if debit_col else 0.0
            credit_val = abs(parse_currency_amount(row.get(credit_col, "0"))) if credit_col else 0.0
            amount = round(credit_val - debit_val, 2)

        # Normalize -0.0 to 0.0
        if amount == 0.0:
            amount = 0.0

        occ_key = (tx_date, amount, normalize_merchant_for_hash(merchant_raw))
        occ_idx = occurrence_counters.get(occ_key, 0)
        occurrence_counters[occ_key] = occ_idx + 1

        ext_id = compute_csv_tx_hash(account_id, tx_date, amount, merchant_raw, occ_idx)
        is_duplicate = ext_id in existing_ids

        csv_cat_name = (row.get(category_col) or "").strip() if category_col else ""
        matched_cat = cat_by_name.get(csv_cat_name.lower()) if csv_cat_name else None
        initial_cat_id = matched_cat["id"] if matched_cat else None

        notes = (row.get(notes_col) or "").strip() if notes_col else ""

        tx_candidate = {
            "account_id": account_id,
            "external_tx_id": ext_id,
            "tx_date": tx_date,
            "amount": amount,
            "merchant_raw": merchant_raw,
            "merchant_clean": merchant_raw,
            "category_id": initial_cat_id,
            "is_bill": 0,
            "bill_id": None,
            "is_transfer": 1 if (matched_cat and matched_cat["budget_bucket"] == "transfer") else 0,
            "is_hidden": 1 if (matched_cat and matched_cat["budget_bucket"] == "ignored") else 0,
            "notes": notes,
            "raw_payload": json.dumps(row, ensure_ascii=False),
        }

        enriched = evaluate_transaction_enrichment(
            conn,
            tx_candidate,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
        )
        tx_candidate.update(
            {
                "merchant_clean": enriched["merchant_clean"],
                "category_id": enriched["category_id"],
                "is_bill": enriched["is_bill"],
                "bill_id": enriched["bill_id"],
                "is_transfer": enriched["is_transfer"],
                "is_hidden": enriched["is_hidden"],
                "is_duplicate": is_duplicate,
                "csv_category_hint": csv_cat_name,
            }
        )
        staged_rows.append(tx_candidate)

    summary = {
        "headers": headers,
        "resolved_mapping": mapping,
        "total_parsed": len(staged_rows),
        "new_count": sum(1 for r in staged_rows if not r["is_duplicate"]),
        "duplicate_count": sum(1 for r in staged_rows if r["is_duplicate"]),
        "warning_count": len(warnings),
    }
    return summary, staged_rows, warnings


def commit_csv_import(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: int,
    preset: str = "auto",
    custom_mapping: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    summary, staged_rows, warnings = parse_and_stage_csv(
        conn,
        csv_text=csv_text,
        account_id=account_id,
        preset=preset,
        custom_mapping=custom_mapping,
    )
    inserted = 0
    skipped_duplicates = 0

    for row in staged_rows:
        if row["is_duplicate"]:
            skipped_duplicates += 1
            continue
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO transactions (
                account_id, external_tx_id, tx_date, amount,
                merchant_raw, merchant_clean, category_id,
                is_bill, bill_id, is_pending, is_transfer, is_hidden,
                notes, raw_payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
            """,
            (
                row["account_id"],
                row["external_tx_id"],
                row["tx_date"],
                row["amount"],
                row["merchant_raw"],
                row["merchant_clean"],
                row["category_id"],
                row["is_bill"],
                row["bill_id"],
                row["is_transfer"],
                row["is_hidden"],
                row["notes"],
                row["raw_payload"],
            ),
        )
        if cur.rowcount > 0:
            inserted += 1
        else:
            skipped_duplicates += 1

    from .transfer_service import auto_link_transfers

    linked_info = auto_link_transfers(conn)

    return {
        "inserted": inserted,
        "skipped_duplicates": skipped_duplicates,
        "total_parsed": summary["total_parsed"],
        "auto_linked_transfers": linked_info["linked_pairs"],
        "warnings": warnings[:25],
    }


def import_balances_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    default_account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Imports historical balance snapshots from CSV.
    Columns supported: Date, Balance/Amount, and optional Account (matched by account name) if default_account_id is omitted.
    """
    cleaned_text = csv_text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned_text))
    headers = [h for h in (reader.fieldnames or []) if h is not None]
    if not headers:
        raise ValueError("Balance CSV appears empty.")

    lower_map = {h.strip().lower(): h for h in headers}
    date_col = next((lower_map[c] for c in ("balance_date", "date") if c in lower_map), None)
    bal_col = next((lower_map[c] for c in ("current_balance", "balance", "amount", "value") if c in lower_map), None)
    acct_col = next((lower_map[c] for c in ("account", "account_name", "account name") if c in lower_map), None)

    if not date_col or not bal_col:
        raise ValueError(f"Balance CSV must include Date and Balance columns (found: {headers}).")

    acct_rows = conn.execute("SELECT id, name, account_type FROM accounts").fetchall()
    acct_by_name = {r["name"].strip().lower(): dict(r) for r in acct_rows}

    upserted = 0
    warnings = []
    for idx, row in enumerate(reader, start=2):
        if not any((v or "").strip() for v in row.values() if v is not None):
            continue
        try:
            b_date = parse_flexible_date(row.get(date_col, ""))
        except ValueError as exc:
            warnings.append(f"Row {idx}: {exc}")
            continue

        acct_id = default_account_id
        if acct_col and (row.get(acct_col) or "").strip():
            matched = acct_by_name.get(row[acct_col].strip().lower())
            if matched:
                acct_id = matched["id"]
        if not acct_id:
            warnings.append(f"Row {idx}: Could not resolve account.")
            continue

        bal = parse_currency_amount(row.get(bal_col, "0"))
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, source)
            VALUES (?, ?, ?, 'csv')
            ON CONFLICT(account_id, balance_date) DO UPDATE SET
                current_balance = excluded.current_balance,
                source = 'csv'
            """,
            (acct_id, b_date, bal),
        )
        upserted += 1

    return {"upserted": upserted, "warnings": warnings[:25]}


def export_transactions_csv(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        """
        SELECT
            t.tx_date AS date,
            a.name AS account,
            t.merchant_clean AS merchant,
            t.merchant_raw AS original_description,
            cg.name AS category_group,
            c.name AS category,
            c.budget_bucket AS bucket,
            t.amount AS amount,
            t.is_bill AS is_bill,
            b.name AS bill_name,
            t.is_transfer AS is_transfer,
            t.is_hidden AS is_hidden,
            t.is_pending AS is_pending,
            t.notes AS notes,
            t.external_tx_id AS external_tx_id
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN category_groups cg ON cg.id = c.group_id
        LEFT JOIN bills b ON b.id = t.bill_id
        ORDER BY t.tx_date DESC, t.id DESC
        """
    ).fetchall()

    buf = io.StringIO()
    fieldnames = [
        "date",
        "account",
        "merchant",
        "original_description",
        "category_group",
        "category",
        "bucket",
        "amount",
        "is_bill",
        "bill_name",
        "is_transfer",
        "is_hidden",
        "is_pending",
        "notes",
        "external_tx_id",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for r in rows:
        writer.writerow(dict(r))
    return buf.getvalue()


def export_balances_csv(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        """
        SELECT
            ab.balance_date AS date,
            a.name AS account,
            a.account_type AS account_type,
            ab.current_balance AS current_balance,
            ab.available_balance AS available_balance,
            ab.credit_limit AS credit_limit,
            ab.source AS source
        FROM account_balances ab
        JOIN accounts a ON a.id = ab.account_id
        ORDER BY ab.balance_date DESC, a.name ASC
        """
    ).fetchall()

    buf = io.StringIO()
    fieldnames = [
        "date",
        "account",
        "account_type",
        "current_balance",
        "available_balance",
        "credit_limit",
        "source",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for r in rows:
        writer.writerow(dict(r))
    return buf.getvalue()
