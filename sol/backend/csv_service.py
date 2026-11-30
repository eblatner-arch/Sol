import csv
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .db import delete_all_categories
from .dedup_service import (
    TxMatcher,
    add_alias,
    apply_incoming_details,
    load_known_ids_by_account,
    source_kind,
)
from .rules import evaluate_transaction_enrichment


CSV_PRESETS: Dict[str, Dict[str, Any]] = {
    "auto": {
        "label": "Auto-Detect Any CSV (Recommended)",
        "date_col": "",
        "merchant_col": "",
        "original_statement_col": "",
        "amount_col": "",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "",
        "owner_col": "",
        "category_col": "",
        "notes_col": "",
        "tags_col": "",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
    "monarch": {
        "label": "Monarch Money CSV",
        "date_col": "Date",
        "merchant_col": "Merchant",
        "original_statement_col": "Original Statement",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "Account",
        "owner_col": "Owner",
        "category_col": "Category",
        "notes_col": "Notes",
        "tags_col": "Tags",
        "reviewed_col": "Reviewed",
        "pending_col": "Pending",
        "external_id_col": "Id",
        "sign_convention": "negative_outflow",
    },
    "simplifi": {
        "label": "Quicken Simplifi CSV",
        "date_col": "Date",
        "merchant_col": "Payee",
        "original_statement_col": "FI Payee",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "Account",
        "owner_col": "",
        "category_col": "Category",
        "notes_col": "Notes",
        "tags_col": "Tags",
        "reviewed_col": "Reviewed",
        "pending_col": "Status",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
    "chase": {
        "label": "Chase Bank / Card CSV",
        "date_col": "Transaction Date",
        "merchant_col": "Description",
        "original_statement_col": "",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "Type",
        "account_col": "",
        "owner_col": "",
        "category_col": "Category",
        "notes_col": "Memo",
        "tags_col": "",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
    "bofa": {
        "label": "Bank of America CSV",
        "date_col": "Date",
        "merchant_col": "Description",
        "original_statement_col": "",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "",
        "owner_col": "",
        "category_col": "",
        "notes_col": "",
        "tags_col": "",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
    "amex": {
        "label": "American Express CSV (Positive = Expense)",
        "date_col": "Date",
        "merchant_col": "Description",
        "original_statement_col": "Extended Details",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "Account",
        "owner_col": "Card Member",
        "category_col": "Category",
        "notes_col": "",
        "tags_col": "",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "Reference",
        "sign_convention": "positive_outflow",
    },
    "capital_one": {
        "label": "Capital One (Debit / Credit Split)",
        "date_col": "Transaction Date",
        "merchant_col": "Description",
        "original_statement_col": "",
        "amount_col": "",
        "debit_col": "Debit",
        "credit_col": "Credit",
        "type_col": "",
        "account_col": "Card No.",
        "owner_col": "",
        "category_col": "Category",
        "notes_col": "",
        "tags_col": "",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
    "generic": {
        "label": "Generic Bank CSV",
        "date_col": "Date",
        "merchant_col": "Description",
        "original_statement_col": "",
        "amount_col": "Amount",
        "debit_col": "",
        "credit_col": "",
        "type_col": "",
        "account_col": "Account",
        "owner_col": "",
        "category_col": "Category",
        "notes_col": "Notes",
        "tags_col": "Tags",
        "reviewed_col": "",
        "pending_col": "",
        "external_id_col": "",
        "sign_convention": "negative_outflow",
    },
}


DATE_FORMATS = [
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%Y/%m/%d",
    "%m-%d-%Y",
    "%m-%d-%y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
    "%d %b %Y",
    "%d/%m/%Y",
    "%Y%m%d",
]

MAPPING_KEYS = (
    "date_col",
    "merchant_col",
    "original_statement_col",
    "amount_col",
    "debit_col",
    "credit_col",
    "type_col",
    "account_col",
    "owner_col",
    "category_col",
    "notes_col",
    "tags_col",
    "reviewed_col",
    "pending_col",
    "external_id_col",
)

HEADER_HINT_TOKENS = {
    "date",
    "postedon",
    "transaction date",
    "posted date",
    "posting date",
    "amount",
    "debit",
    "credit",
    "merchant",
    "payee",
    "description",
    "account",
    "category",
    "original statement",
    "balance",
}


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._\- ]+", "_", (name or "Account").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("_")
    return cleaned or "Account"


def normalize_account_name_key(name: Optional[str]) -> str:
    """
    Normalizes account names for forgiving matching across CSVs, Plaid, and user-typed text:
    - Unicode NFKC normalization (converts NBSP, fullwidth chars, decomposed accents)
    - Strips zero-width / BOM / directional invisible characters
    - Unifies curly apostrophes/quotes (e.g. iOS smart quotes ’ -> ') and Unicode dashes (– — -> -)
    - Collapses internal whitespace runs and lowercases
    """
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", str(name))
    s = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", s)
    s = re.sub(r"[\u2018\u2019\u201a\u201b`´]", "'", s)
    s = re.sub(r"[\u201c\u201d\u201e\u201f]", '"', s)
    s = re.sub(r"[\u2010-\u2015\u2212]", "-", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def parse_flexible_date(raw_val: str) -> str:
    val = (raw_val or "").strip()
    if not val:
        raise ValueError("Empty date")
    if "T" in val and len(val) >= 10:
        val = val.split("T", 1)[0].strip()
    elif " " in val and len(val) > 12 and (val[4:5] in ("-", "/") or val[1:3].rstrip("/").isdigit()):
        first_part = val.split(" ", 1)[0]
        if any(sep in first_part for sep in ("-", "/")):
            val = first_part

    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(val, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date format: '{raw_val}'")


def format_date_mdy_no_pad(iso_date: str) -> str:
    """Formats YYYY-MM-DD as M/D/YYYY (e.g. 11/28/2026 or 1/5/2026)."""
    try:
        dt = datetime.strptime((iso_date or "").strip()[:10], "%Y-%m-%d")
        return f"{dt.month}/{dt.day}/{dt.year}"
    except ValueError:
        return iso_date or ""


def format_date_mdy_short_year(iso_date: str) -> str:
    """Formats YYYY-MM-DD as M/D/YY (e.g. 1/1/22 or 11/28/26) per Quicken Simplifi CSV import spec."""
    try:
        dt = datetime.strptime((iso_date or "").strip()[:10], "%Y-%m-%d")
        return f"{dt.month}/{dt.day}/{dt.year % 100:02d}"
    except ValueError:
        return iso_date or ""


def parse_currency_amount(raw_val: str) -> float:
    val = (raw_val or "").strip()
    if not val or val.lower() in ("nan", "null", "none", "—", "-"):
        return 0.0
    upper = val.upper()
    is_paren_negative = (val.startswith("(") and val.endswith(")")) or upper.endswith("DR")
    cleaned = re.sub(r"[^0-9.\-+]", "", val)
    if not cleaned or cleaned in ("-", "+", "."):
        return 0.0
    try:
        num = float(cleaned)
    except ValueError:
        return 0.0
    if is_paren_negative and num > 0:
        num = -num
    return round(num, 2)


def _parse_bool_review(raw_val: str) -> int:
    val = (raw_val or "").strip().lower()
    if val in ("reviewed", "true", "1", "yes", "y", "cleared"):
        return 1
    return 0


def _parse_bool_pending(raw_val: str) -> int:
    val = (raw_val or "").strip().lower()
    if val in ("true", "1", "yes", "y", "pending", "unposted", "processing"):
        return 1
    return 0


def normalize_merchant_for_hash(merchant: str) -> str:
    return re.sub(r"\s+", " ", (merchant or "").strip().lower())


def compute_csv_tx_hash(
    account_id: int,
    tx_date: str,
    amount: float,
    merchant_basis: str,
    occurrence_index: int,
) -> str:
    norm_merchant = normalize_merchant_for_hash(merchant_basis)
    canonical = f"csv|{account_id}|{tx_date}|{amount:.2f}|{norm_merchant}|{occurrence_index}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:28]
    return f"csv_{digest}"


def classify_imported_category(
    raw_cat_str: str,
    explicit_group_str: str = "",
    net_amount_hint: float = -1.0,
) -> Dict[str, str]:
    """
    Classifies an imported category name (e.g. from Monarch or Simplifi CSV) into
    (group_name, group_icon, section, group_mode, group_bucket, cat_name, cat_bucket, cat_icon).
    Only splits Group:Subcategory on ':' or ' > ' or ' › ' — NEVER bare '/',
    so Monarch categories like 'Property Tax/Sewer' remain intact.
    """
    cat_str = (raw_cat_str or "").strip()
    grp_override = (explicit_group_str or "").strip()

    for sep in (":", " > ", " › ", " -> "):
        if sep in cat_str and not grp_override:
            parts = [p.strip() for p in cat_str.split(sep, 1)]
            if parts[0] and parts[1]:
                grp_override, cat_str = parts[0], parts[1]
            break

    low = cat_str.lower()
    glow = grp_override.lower()

    # 1. Transfers
    transfer_exact = {
        "transfer",
        "transfers",
        "credit card payment",
        "credit card payments",
        "account transfer",
        "balance transfer",
        "payment",
        "card payment",
    }
    if low in transfer_exact or "transfer" in low or "credit card payment" in low or "transfer" in glow:
        icon = "💳" if "card" in low else "⇄"
        return {
            "group_name": grp_override or "Transfers",
            "group_icon": "⇄",
            "section": "transfer",
            "group_mode": "subcategory",
            "group_bucket": "transfer",
            "cat_name": cat_str,
            "cat_bucket": "transfer",
            "cat_icon": icon,
        }

    # 2. Ignored / Excluded
    if any(k in low for k in ("ignore", "exclude", "hide")):
        return {
            "group_name": grp_override or "Ignored",
            "group_icon": "🙈",
            "section": "ignored",
            "group_mode": "subcategory",
            "group_bucket": "ignored",
            "cat_name": cat_str,
            "cat_bucket": "ignored",
            "cat_icon": "🙈",
        }

    # 3. Income
    income_keywords = (
        "paycheck",
        "salary",
        "wages",
        "other income",
        "income",
        "bonus",
        "interest",
        "dividend",
        "tax refund",
        "unemployment",
        "credit card reward",
        "cashback",
        "rental income",
    )
    if any(k in low for k in income_keywords) or "income" in glow:
        icon = "💵" if "paycheck" in low or "salary" in low else ("🎁" if "reward" in low else "💰")
        return {
            "group_name": grp_override or "Income",
            "group_icon": "💰",
            "section": "income",
            "group_mode": "group",
            "group_bucket": "income",
            "cat_name": cat_str,
            "cat_bucket": "income",
            "cat_icon": icon,
        }

    # 4. Expenses (Fixed vs Flex + Clean Logical Group + Icon)
    is_fixed = (
        low.startswith("fixed ")
        or low in {
            "mortgage",
            "mortgage & rent",
            "rent",
            "hoa",
            "auto payment",
            "auto insurance",
            "home insurance",
            "property tax/sewer",
            "property tax",
            "monthly payments",
            "internet & cable",
            "utilities",
        }
    )
    bucket = "fixed" if is_fixed else "flex"

    icon = "🏷️"
    icon_rules = [
        (("mortgage", "rent", "hoa", "housing"), "🏡"),
        (("home improvement", "hardware", "home service", "maintenance"), "🧰"),
        (("home insurance", "auto insurance", "insurance"), "🛡️"),
        (("property tax", "tax", "sewer"), "🏛️"),
        (("utilit", "electric", "gas & electric", "water"), "⚡"),
        (("internet", "cable", "wifi", "fiber"), "🌐"),
        (("phone", "mobile", "wireless"), "📱"),
        (("auto", "car", "vehicle"), "🚗"),
        (("gas", "fuel", "charging"), "⛽"),
        (("grocer", "supermarket"), "🛒"),
        (("restaurant", "dining", "bar", "food"), "🍽️"),
        (("coffee", "cafe"), "☕"),
        (("airfare", "flight", "airline"), "✈️"),
        (("travel", "vacation", "hotel", "lodging"), "🏖️"),
        (("entertainment", "recreation", "movie", "concert", "game"), "🎬"),
        (("stream", "subscription"), "📺"),
        (("eyecare", "vision", "optical"), "👓"),
        (("medical", "doctor", "dental", "health", "pharmacy"), "🩺"),
        (("fitness", "gym", "workout"), "💪"),
        (("personal care", "salon", "hair", "spa"), "✨"),
        (("shopping", "clothing", "electronics", "amazon"), "🛍️"),
        (("fee", "charge", "interest paid"), "🏦"),
        (("work", "business", "office"), "💼"),
    ]
    for keys, candidate_icon in icon_rules:
        if any(k in low for k in keys):
            icon = candidate_icon
            break

    if grp_override:
        group_name = grp_override
        group_icon = icon
        group_bucket = bucket
    elif low.startswith("fixed "):
        group_name = "Fixed Bills & Utilities"
        group_icon = "📌"
        group_bucket = "fixed"
    elif any(k in low for k in ("mortgage", "rent", "hoa", "home", "property tax", "sewer", "utilit", "internet", "cable", "phone")):
        group_name = "Home & Utilities"
        group_icon = "🏠"
        group_bucket = bucket
    elif any(k in low for k in ("auto", "car", "gas", "fuel", "parking", "toll", "transit")):
        group_name = "Auto & Transport"
        group_icon = "🚗"
        group_bucket = "flex"
    elif any(k in low for k in ("grocer", "restaurant", "dining", "bar", "coffee", "cafe", "food")):
        group_name = "Food & Dining"
        group_icon = "🍽️"
        group_bucket = "flex"
    elif any(k in low for k in ("airfare", "flight", "travel", "vacation", "hotel", "entertainment", "recreation", "movie", "stream")):
        group_name = "Travel & Entertainment"
        group_icon = "✈️"
        group_bucket = "flex"
    elif any(k in low for k in ("eyecare", "vision", "medical", "dental", "health", "pharmacy", "fitness", "gym", "personal care")):
        group_name = "Health & Wellness"
        group_icon = "💪"
        group_bucket = "flex"
    else:
        group_name = "Shopping & General"
        group_icon = "🛍️"
        group_bucket = "flex"
        if net_amount_hint > 0 and low in ("refund", "reimbursement"):
            icon = "💸"

    return {
        "group_name": group_name,
        "group_icon": group_icon,
        "section": "expense",
        "group_mode": "subcategory",
        "group_bucket": group_bucket,
        "cat_name": cat_str,
        "cat_bucket": bucket,
        "cat_icon": icon,
    }


def _read_csv_rows_forgiving(csv_text: str) -> Tuple[List[str], List[Dict[str, str]]]:
    """
    Forgiving CSV reader:
    - Strips UTF-8 BOM and skips leading blank/preamble summary lines
    - Sniffs comma, semicolon, or tab delimiters
    - Trims whitespace around header names & handles ragged rows safely
    """
    cleaned = (csv_text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = [ln for ln in cleaned.split("\n")]
    sample_non_empty = "\n".join([ln for ln in raw_lines[:25] if ln.strip()])
    if not sample_non_empty.strip():
        raise ValueError("CSV file appears empty.")

    delimiter = ","
    first_line = next((ln for ln in raw_lines if ln.strip()), "")
    if first_line.count(",") == 0:
        if first_line.count("\t") >= 2:
            delimiter = "\t"
        elif first_line.count(";") >= 2:
            delimiter = ";"

    all_parsed_rows = list(csv.reader(io.StringIO(cleaned), delimiter=delimiter))
    if not all_parsed_rows:
        raise ValueError("CSV file appears empty.")

    header_idx = 0
    for idx, cells in enumerate(all_parsed_rows[:15]):
        stripped_cells = [c.strip() for c in cells if c and c.strip()]
        if len(stripped_cells) < 2:
            continue
        lower_cells = {c.lower() for c in stripped_cells}
        if lower_cells & HEADER_HINT_TOKENS or any(
            any(tok in c for tok in ("date", "amount", "merchant", "payee", "description", "debit", "balance"))
            for c in lower_cells
        ):
            header_idx = idx
            break

    raw_headers = all_parsed_rows[header_idx]
    headers: List[str] = []
    seen_counts: Dict[str, int] = {}
    for col_i, h in enumerate(raw_headers):
        clean_h = (h or "").strip()
        if not clean_h:
            clean_h = f"Column_{col_i + 1}"
        if clean_h in seen_counts:
            seen_counts[clean_h] += 1
            clean_h = f"{clean_h}_{seen_counts[clean_h]}"
        else:
            seen_counts[clean_h] = 1
        headers.append(clean_h)

    dict_rows: List[Dict[str, str]] = []
    for raw_row in all_parsed_rows[header_idx + 1 :]:
        if not any((cell or "").strip() for cell in raw_row):
            continue
        row_dict: Dict[str, str] = {}
        for col_i, h in enumerate(headers):
            row_dict[h] = (raw_row[col_i] if col_i < len(raw_row) else "").strip()
        dict_rows.append(row_dict)

    return headers, dict_rows


def _auto_detect_mapping(headers: List[str]) -> Tuple[str, Dict[str, Any]]:
    lower_map = {h.strip().lower(): h for h in headers if h}

    def pick_exact(candidates: List[str]) -> str:
        for cand in candidates:
            if cand in lower_map:
                return lower_map[cand]
        return ""

    def pick_fuzzy(candidates: List[str], exclude: Optional[set] = None) -> str:
        ex = exclude or set()
        for cand in candidates:
            if cand in lower_map and lower_map[cand] not in ex:
                return lower_map[cand]
        for cand in candidates:
            for low_h, orig_h in lower_map.items():
                if orig_h not in ex and cand in low_h:
                    return orig_h
        return ""

    detected_source = "generic"
    if "merchant" in lower_map and "original statement" in lower_map:
        detected_source = "monarch"
    elif "payee" in lower_map and ("status" in lower_map or "state" in lower_map or "tags" in lower_map):
        detected_source = "simplifi"
    elif "debit" in lower_map and "credit" in lower_map and "amount" not in lower_map:
        detected_source = "capital_one"

    used: set = set()

    date_col = pick_fuzzy(
        ["date", "transaction date", "posted date", "posting date", "postedon", "tx_date", "trans. date", "trans date"],
        used,
    )
    if date_col:
        used.add(date_col)

    merchant_col = pick_fuzzy(
        ["merchant", "payee", "merchant_clean", "merchant name", "description", "name", "clean description", "memo"],
        used,
    )
    if merchant_col:
        used.add(merchant_col)

    original_statement_col = pick_fuzzy(
        ["original statement", "original description", "original_description", "fi payee", "statement description", "raw description", "extended details"],
        used,
    )
    if original_statement_col:
        used.add(original_statement_col)

    amount_col = pick_exact(["amount", "transaction amount", "value", "total", "amt"]) or pick_fuzzy(
        ["amount", "transaction amount"], used
    )
    if amount_col:
        used.add(amount_col)

    debit_col = pick_fuzzy(["debit", "withdrawal", "outflow", "debit amount"], used) if not amount_col else ""
    credit_col = pick_fuzzy(["credit", "deposit", "inflow", "credit amount"], used) if not amount_col else ""

    type_col = pick_exact(["type", "transaction type", "debit/credit", "credit debit indicator", "usage"])
    account_col = pick_exact(["account", "account name", "account_name", "card no."]) or pick_fuzzy(["account"], used)
    owner_col = pick_exact(["owner", "card member", "holder"])
    category_col = pick_exact(["category", "categories", "subcategory"]) or pick_fuzzy(["category"], used)
    notes_col = pick_exact(["notes", "note", "memo", "comments"])
    if notes_col == merchant_col:
        notes_col = ""
    tags_col = pick_exact(["tags", "tag", "labels"])
    reviewed_col = pick_exact(["reviewed", "is_reviewed", "review status"])
    pending_col = pick_exact(["pending", "is_pending", "status", "state"])
    external_id_col = pick_exact(["id", "transaction id", "external_tx_id", "fitid", "reference"])

    return detected_source, {
        "date_col": date_col,
        "merchant_col": merchant_col,
        "original_statement_col": original_statement_col,
        "amount_col": amount_col,
        "debit_col": debit_col,
        "credit_col": credit_col,
        "type_col": type_col,
        "account_col": account_col,
        "owner_col": owner_col,
        "category_col": category_col,
        "notes_col": notes_col,
        "tags_col": tags_col,
        "reviewed_col": reviewed_col,
        "pending_col": pending_col,
        "external_id_col": external_id_col,
        "sign_convention": "negative_outflow",
    }


def resolve_mapping(
    headers: List[str],
    preset: str = "auto",
    custom_mapping: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any]]:
    detected_source, auto = _auto_detect_mapping(headers)
    preset_cfg = dict(CSV_PRESETS.get(preset, CSV_PRESETS["auto"]))
    header_ci = {h.lower(): h for h in headers}

    resolved: Dict[str, Any] = {}
    for k in MAPPING_KEYS:
        preset_val = (preset_cfg.get(k) or "").strip()
        if preset != "auto" and preset_val and preset_val.lower() in header_ci:
            resolved[k] = header_ci[preset_val.lower()]
        else:
            resolved[k] = auto.get(k, "")

    resolved["sign_convention"] = preset_cfg.get("sign_convention", "negative_outflow")

    if custom_mapping:
        for k in MAPPING_KEYS:
            val = custom_mapping.get(k)
            if val == "__ignore__":
                resolved[k] = ""
            elif val is not None and val != "" and val in headers:
                resolved[k] = val
        sc = custom_mapping.get("sign_convention")
        if sc in ("negative_outflow", "positive_outflow"):
            resolved["sign_convention"] = sc

    effective_source = preset if preset != "auto" else detected_source
    return effective_source, resolved


_INSTITUTION_PATTERNS: List[Tuple[str, str]] = [
    (r"\b(bank of america|bofa|boa)\b", "Bank of America"),
    (r"\b(american express|amex)\b", "American Express"),
    (r"\b(capital one|cap ?one|venture|quicksilver|savor)\b", "Capital One"),
    (r"\b(chase|sapphire|freedom|jpmorgan)\b", "Chase"),
    (r"\b(wells fargo)\b", "Wells Fargo"),
    (r"\b(citibank|citi)\b", "Citi"),
    (r"\b(discover)\b", "Discover"),
    (r"\b(vanguard)\b", "Vanguard"),
    (r"\b(fidelity)\b", "Fidelity"),
    (r"\b(charles schwab|schwab)\b", "Charles Schwab"),
    (r"\b(ally)\b", "Ally"),
    (r"\b(marcus|goldman sachs)\b", "Marcus by Goldman Sachs"),
    (r"\b(sofi)\b", "SoFi"),
    (r"\b(apple card|apple savings|apple)\b", "Apple"),
    (r"\b(usaa)\b", "USAA"),
    (r"\b(navy federal)\b", "Navy Federal"),
    (r"\b(pnc)\b", "PNC"),
    (r"\b(td bank)\b", "TD Bank"),
    (r"\b(u\.?s\.? bank|us bank)\b", "U.S. Bank"),
    (r"\b(rocket mortgage)\b", "Rocket Mortgage"),
    (r"\b(robinhood)\b", "Robinhood"),
    (r"\b(wealthfront)\b", "Wealthfront"),
    (r"\b(betterment)\b", "Betterment"),
    (r"\b(e\*?trade)\b", "E*TRADE"),
    (r"\b(merrill)\b", "Merrill"),
    (r"\b(barclays)\b", "Barclays"),
    (r"\b(bilt)\b", "Bilt"),
    (r"\b(synchrony)\b", "Synchrony"),
    (r"\b(paypal)\b", "PayPal"),
    (r"\b(venmo)\b", "Venmo"),
    (r"\b(coinbase)\b", "Coinbase"),
    (r"\b(zillow)\b", "Zillow"),
]


def infer_account_defaults(
    raw_name: str,
    *,
    rows: int = 0,
    min_date: str = "",
    max_date: str = "",
    latest_balance: Optional[float] = None,
    owner_hint: str = "",
    from_balances_csv: bool = False,
) -> Dict[str, Any]:
    """
    Infers sensible defaults (account_type, institution_name, mask, tracking_mode, owner)
    from a CSV account name (e.g. Monarch's 'Chase Sapphire (...4821)') so the user can
    confirm or tweak all detected accounts in one setup screen.
    """
    name_clean = (raw_name or "").strip()
    low = name_clean.lower()

    # Extract last-4 digits mask if present (e.g. '(...4821)', '(4821)', 'xx4821', '*4821', '- 4821')
    mask = ""
    mask_patterns = [
        r"\(\s*(?:\.{2,}|x{2,}|\*+)?\s*(\d{4})\s*\)",
        r"(?:x{2,}|\*{1,}|#{1,}|-\s*)(\d{4})\b",
        r"\b(\d{4})\s*$",
    ]
    for pat in mask_patterns:
        m = re.search(pat, name_clean, flags=re.IGNORECASE)
        if m:
            candidate = m.group(1)
            # Avoid mistaking common years/retirement plan numbers like 401k/2025/529
            if not (1990 <= int(candidate) <= 2035):
                mask = candidate
                break

    # Guess bank / institution
    institution_name = ""
    for pat, label in _INSTITUTION_PATTERNS:
        if re.search(pat, low):
            institution_name = label
            break

    # Guess account_type
    if any(k in low for k in ("mortgage", "heloc", "auto loan", "car loan", "student loan", "loan", "lien")):
        account_type = "loan"
    elif any(k in low for k in ("property", "real estate", "home value", "primary home", "house", "zillow", "vehicle", "asset")):
        account_type = "asset"
    elif any(
        k in low
        for k in (
            "401k",
            "401(k)",
            "403b",
            "457b",
            "ira",
            "roth",
            "brokerage",
            "vanguard",
            "fidelity",
            "schwab",
            "etrade",
            "e*trade",
            "robinhood",
            "wealthfront",
            "betterment",
            "merrill",
            "hsa",
            "529",
            "pension",
            "espp",
            "rsu",
            "invest",
            "retirement",
            "crypto",
            "coinbase",
            "trust",
        )
    ):
        account_type = "investment"
    elif any(
        k in low
        for k in (
            "credit",
            "card",
            "amex",
            "american express",
            "sapphire",
            "freedom",
            "venture",
            "quicksilver",
            "savor",
            "discover",
            "platinum",
            "gold",
            "reserve",
            "visa",
            "mastercard",
            "bilt",
            "barclays",
            "prime",
            "delta",
            "united",
            "marriott",
            "hilton",
            "southwest",
            "costco",
            "citi",
        )
    ):
        account_type = "credit"
    elif any(k in low for k in ("savings", "saving", "hysa", "money market", "emergency fund", "marcus", "cd ")):
        account_type = "savings"
    elif any(k in low for k in ("checking", "chk", "debit", "cash", "spend", "everyday")):
        account_type = "checking"
    elif latest_balance is not None and latest_balance < 0:
        account_type = "credit"
    else:
        account_type = "checking"

    # If coming from a Balance CSV, investment/loan/asset default to balance_only;
    # if coming from a Transactions CSV, default to transactions so rows can be imported!
    tracking_mode = (
        "balance_only"
        if (from_balances_csv and account_type in ("investment", "loan", "asset"))
        else "transactions"
    )

    return {
        "csv_name": name_clean,
        "name": name_clean,
        "rows": rows,
        "min_date": min_date,
        "max_date": max_date,
        "latest_balance": latest_balance,
        "inferred_account_type": account_type,
        "inferred_institution_name": institution_name,
        "inferred_mask": mask,
        "inferred_tracking_mode": tracking_mode,
        "inferred_owner": (owner_hint or "").strip() or "Joint",
        "suggested_sync_start_date": max_date,
        "can_create": True,
    }


def parse_and_stage_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: Optional[int] = None,
    preset: str = "auto",
    custom_mapping: Optional[Dict[str, Any]] = None,
    auto_create_categories: bool = True,
    clear_existing_categories: bool = False,
    skip_dedup: bool = False,
    account_map: Optional[Dict[str, int]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """
    Stages transactions from CSV cleanly:
    - Matches accounts by CSV `Account` column (case-insensitive) when `account_id` is None,
      or uses `account_id` override if explicitly selected, or `account_map` overrides.
    - SKIPS rows whose account does NOT exist in Sol (never silently auto-creates unwanted accounts),
      and returns rich inferred defaults for skipped accounts so the user can create them via the
      Account Setup screen if desired.
    - Preserves Monarch / Simplifi clean Merchant, Original Statement, Category, Tags, Notes,
      Reviewed status, Pending status, and unique IDs.
    - Optionally auto-creates missing Categories from the CSV's `Category` column.
    """
    headers, dict_rows = _read_csv_rows_forgiving(csv_text)
    detected_source, mapping = resolve_mapping(headers, preset=preset, custom_mapping=custom_mapping)

    date_col = mapping["date_col"]
    merchant_col = mapping["merchant_col"]
    orig_col = mapping["original_statement_col"]
    amount_col = mapping["amount_col"]
    debit_col = mapping["debit_col"]
    credit_col = mapping["credit_col"]
    type_col = mapping["type_col"]
    account_col = mapping["account_col"]
    owner_col = mapping["owner_col"]
    category_col = mapping["category_col"]
    notes_col = mapping["notes_col"]
    tags_col = mapping["tags_col"]
    reviewed_col = mapping["reviewed_col"]
    pending_col = mapping["pending_col"]
    ext_id_col = mapping["external_id_col"]
    sign_convention = mapping.get("sign_convention", "negative_outflow")

    if not date_col or date_col not in headers:
        raise ValueError(
            f"Could not auto-detect a Date column in {headers}. Select your Date column in Column Mapping below."
        )
    if (not amount_col or amount_col not in headers) and not (debit_col in headers or credit_col in headers):
        raise ValueError(
            f"Could not auto-detect an Amount or Debit/Credit column in {headers}. Select your Amount column below."
        )

    # Load existing accounts in Sol
    acct_rows = conn.execute("SELECT id, name, account_type, owner FROM accounts").fetchall()
    acct_by_id = {int(r["id"]): dict(r) for r in acct_rows}
    acct_by_name = {normalize_account_name_key(r["name"]): dict(r) for r in acct_rows}
    acct_map_ci: Dict[str, int] = {
        normalize_account_name_key(k): int(v)
        for k, v in (account_map or {}).items()
        if k and v is not None
    }

    known_ids_by_acct = load_known_ids_by_account(conn)
    matcher = TxMatcher(conn)

    if clear_existing_categories:
        cat_rows = []
    else:
        cat_rows = [dict(r) for r in conn.execute("SELECT id, name, group_name, budget_bucket, icon FROM categories").fetchall()]

    cat_by_name = {r["name"].strip().lower(): r for r in cat_rows}
    cat_by_group_and_name = {(r["group_name"].strip().lower(), r["name"].strip().lower()): r for r in cat_rows}
    category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_rows}

    rules = [
        dict(r)
        for r in conn.execute("SELECT * FROM rules WHERE enabled = 1 ORDER BY priority ASC, id ASC").fetchall()
    ]
    bills = [
        dict(b)
        for b in conn.execute("SELECT * FROM bills WHERE is_active = 1 ORDER BY sort_order ASC, id ASC").fetchall()
    ]

    csv_cat_net_sum: Dict[str, float] = {}
    if category_col and category_col in headers and amount_col and amount_col in headers:
        for r in dict_rows:
            cname = (r.get(category_col) or "").strip()
            if cname:
                amt_v = parse_currency_amount(r.get(amount_col, "0"))
                if sign_convention == "positive_outflow":
                    amt_v = -amt_v
                csv_cat_net_sum[cname.lower()] = csv_cat_net_sum.get(cname.lower(), 0.0) + amt_v

    categories_to_create: Dict[str, Dict[str, str]] = {}
    matched_account_names: set = set()
    skipped_missing_account_rows = 0
    skipped_account_meta: Dict[str, Dict[str, Any]] = {}

    occurrence_counters: Dict[Tuple[int, str, float, str], int] = {}
    staged_rows: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for idx, row in enumerate(dict_rows, start=2):
        # 1. Resolve Account — skip row cleanly if account does not exist in Sol!
        resolved_acct: Optional[Dict[str, Any]] = None
        if account_id is not None:
            resolved_acct = acct_by_id.get(int(account_id))
            if not resolved_acct:
                skipped_missing_account_rows += 1
                lbl = f"Account #{account_id}"
                meta = skipped_account_meta.setdefault(lbl, {"rows": 0, "can_create": False, "min_date": "", "max_date": "", "owner": ""})
                meta["rows"] += 1
                continue
        else:
            csv_acct_name = (row.get(account_col) or "").strip() if account_col else ""
            if csv_acct_name:
                low_aname = normalize_account_name_key(csv_acct_name)
                mapped_id = acct_map_ci.get(low_aname)
                resolved_acct = acct_by_id.get(mapped_id) if mapped_id is not None else acct_by_name.get(low_aname)
                if not resolved_acct:
                    skipped_missing_account_rows += 1
                    meta = skipped_account_meta.setdefault(
                        csv_acct_name,
                        {"rows": 0, "can_create": True, "min_date": "", "max_date": "", "owner": ""},
                    )
                    meta["rows"] += 1
                    try:
                        parsed_dt = parse_flexible_date(row.get(date_col, ""))
                        if not meta["min_date"] or parsed_dt < meta["min_date"]:
                            meta["min_date"] = parsed_dt
                        if not meta["max_date"] or parsed_dt > meta["max_date"]:
                            meta["max_date"] = parsed_dt
                    except ValueError:
                        pass
                    if not meta["owner"] and owner_col:
                        own_val = (row.get(owner_col) or "").strip()
                        if own_val:
                            meta["owner"] = own_val
                    continue
            else:
                # CSV has no Account column and user did not select a specific Target Account
                skipped_missing_account_rows += 1
                lbl = "(No Account Column — select a Target Account)"
                meta = skipped_account_meta.setdefault(lbl, {"rows": 0, "can_create": False, "min_date": "", "max_date": "", "owner": ""})
                meta["rows"] += 1
                continue

        resolved_acct_id = int(resolved_acct["id"])
        resolved_acct_name = resolved_acct["name"]
        matched_account_names.add(resolved_acct_name)

        # 2. Parse Date
        raw_date = row.get(date_col, "")
        try:
            tx_date = parse_flexible_date(raw_date)
        except ValueError as exc:
            warnings.append(f"Row {idx}: {exc}")
            continue

        # 3. Resolve Merchant & Original Statement
        clean_col_val = (row.get(merchant_col) or "").strip() if merchant_col else ""
        orig_col_val = (row.get(orig_col) or "").strip() if orig_col else ""

        if clean_col_val and orig_col_val:
            merchant_clean_seed = clean_col_val
            merchant_raw = orig_col_val
            preserve_csv_clean_merchant = True
        elif clean_col_val:
            merchant_raw = clean_col_val
            merchant_clean_seed = clean_col_val
            preserve_csv_clean_merchant = detected_source in ("monarch", "simplifi")
        elif orig_col_val:
            merchant_raw = orig_col_val
            merchant_clean_seed = orig_col_val
            preserve_csv_clean_merchant = False
        else:
            fallback_note = (row.get(notes_col) or "").strip() if notes_col else ""
            merchant_raw = fallback_note or "Imported Transaction"
            merchant_clean_seed = merchant_raw
            preserve_csv_clean_merchant = False

        # 4. Resolve Signed Amount
        if amount_col and amount_col in headers and (row.get(amount_col) or "").strip() != "":
            raw_amt = parse_currency_amount(row.get(amount_col, "0"))
            if sign_convention == "positive_outflow":
                amount = -raw_amt
            elif type_col and type_col in headers:
                tval = (row.get(type_col) or "").strip().lower()
                if tval in ("debit", "dr", "withdrawal", "outflow", "sale", "charge") and raw_amt > 0:
                    amount = -raw_amt
                elif tval in ("credit", "cr", "deposit", "inflow", "payment", "return") and raw_amt < 0:
                    amount = abs(raw_amt)
                else:
                    amount = raw_amt
            else:
                amount = raw_amt
        else:
            debit_val = abs(parse_currency_amount(row.get(debit_col, "0"))) if debit_col else 0.0
            credit_val = abs(parse_currency_amount(row.get(credit_col, "0"))) if credit_col else 0.0
            amount = round(credit_val - debit_val, 2)

        if amount == 0.0:
            amount = 0.0

        occ_key = (resolved_acct_id, tx_date, amount, normalize_merchant_for_hash(merchant_raw))
        occ_idx = occurrence_counters.get(occ_key, 0)
        occurrence_counters[occ_key] = occ_idx + 1

        content_hash = compute_csv_tx_hash(resolved_acct_id, tx_date, amount, merchant_raw, occ_idx)
        raw_ext_id = (row.get(ext_id_col) or "").strip() if ext_id_col else ""
        ext_id = f"csvid_{resolved_acct_id}_{raw_ext_id}" if raw_ext_id else content_hash

        acct_known_ids = known_ids_by_acct.get(resolved_acct_id, {})
        exact_match_tx_id = None
        if not skip_dedup:
            exact_match_tx_id = acct_known_ids.get(ext_id) or acct_known_ids.get(content_hash)
            if exact_match_tx_id is not None:
                matcher.claim(exact_match_tx_id)
        is_duplicate = exact_match_tx_id is not None
        match_reason = "exact_id" if is_duplicate else None

        # 5. Resolve Category (match existing OR stage auto-creation from CSV for matched accounts!)
        csv_cat_raw = (row.get(category_col) or "").strip() if category_col else ""
        matched_cat: Optional[Dict[str, Any]] = None
        staged_new_cat_spec: Optional[Dict[str, str]] = None

        if csv_cat_raw and csv_cat_raw.lower() not in ("uncategorized", "none", "null"):
            spec = classify_imported_category(
                csv_cat_raw,
                net_amount_hint=csv_cat_net_sum.get(csv_cat_raw.lower(), amount),
            )
            matched_cat = (
                cat_by_group_and_name.get((spec["group_name"].lower(), spec["cat_name"].lower()))
                or cat_by_name.get(spec["cat_name"].lower())
                or cat_by_name.get(csv_cat_raw.lower())
            )
            if not matched_cat and auto_create_categories:
                staged_new_cat_spec = spec
                categories_to_create[spec["cat_name"].lower()] = spec

        initial_cat_id = int(matched_cat["id"]) if matched_cat else None
        effective_bucket = (
            matched_cat["budget_bucket"]
            if matched_cat
            else (staged_new_cat_spec["cat_bucket"] if staged_new_cat_spec else "")
        )

        notes = (row.get(notes_col) or "").strip() if notes_col else ""
        tags = (row.get(tags_col) or "").strip() if tags_col else ""
        is_reviewed = _parse_bool_review(row.get(reviewed_col, "")) if reviewed_col else 1
        is_pending = _parse_bool_pending(row.get(pending_col, "")) if pending_col else 0

        is_transfer_seed = 1 if effective_bucket == "transfer" else 0
        is_hidden_seed = 1 if effective_bucket == "ignored" else 0

        tx_candidate = {
            "account_id": resolved_acct_id,
            "account_name": resolved_acct_name,
            "external_tx_id": ext_id,
            "content_hash": content_hash,
            "tx_date": tx_date,
            "amount": amount,
            "merchant_raw": merchant_raw,
            "merchant_clean": merchant_clean_seed,
            "category_id": initial_cat_id,
            "is_bill": 0,
            "bill_id": None,
            "is_pending": is_pending,
            "is_reviewed": is_reviewed,
            "is_transfer": is_transfer_seed,
            "is_hidden": is_hidden_seed,
            "tags": tags,
            "notes": notes,
            "raw_payload": json.dumps(row, ensure_ascii=False),
        }

        allow_fallback = not (preserve_csv_clean_merchant or bool(csv_cat_raw))
        enriched = evaluate_transaction_enrichment(
            conn,
            tx_candidate,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
            cat_lookup=cat_rows,
            enable_smart_fallback=allow_fallback,
        )

        final_merchant_clean = (
            enriched["merchant_clean"]
            if enriched.get("matched_rule_id") is not None
            else (merchant_clean_seed if preserve_csv_clean_merchant else enriched["merchant_clean"])
        )
        final_cat_id = initial_cat_id if (initial_cat_id is not None or staged_new_cat_spec is not None) else enriched["category_id"]

        resolved_cat_display = (
            matched_cat["name"]
            if matched_cat
            else (
                staged_new_cat_spec["cat_name"]
                if staged_new_cat_spec
                else next((c["name"] for c in cat_rows if int(c["id"]) == final_cat_id), "")
            )
        )

        tx_candidate.update(
            {
                "merchant_clean": final_merchant_clean,
                "category_id": final_cat_id,
                "category_display": resolved_cat_display,
                "new_category_spec": staged_new_cat_spec,
                "is_new_category": staged_new_cat_spec is not None,
                "is_bill": enriched["is_bill"],
                "bill_id": enriched["bill_id"],
                "is_transfer": 1 if is_transfer_seed else enriched["is_transfer"],
                "is_hidden": 1 if is_hidden_seed else enriched["is_hidden"],
                "is_reviewed": enriched["is_reviewed"] if enriched.get("matched_rule_id") is not None else is_reviewed,
                "tags": enriched["tags"] or tags,
                "is_duplicate": is_duplicate,
                "matched_tx_id": exact_match_tx_id,
                "match_reason": match_reason,
                "matched_existing": None,
                "csv_category_hint": csv_cat_raw,
            }
        )
        staged_rows.append(tx_candidate)

    # Pass 2: Cross-source fuzzy matching (same account + exact amount + ±4d merchant match or ±2d)
    # Runs AFTER exact-ID matches have claimed their DB rows so identical recurring purchases never collide.
    if not skip_dedup:
        for row in staged_rows:
            if row["is_duplicate"]:
                continue
            matched = matcher.match(
                account_id=row["account_id"],
                tx_date=row["tx_date"],
                amount=row["amount"],
                merchant_texts=[row["merchant_clean"], row["merchant_raw"]],
                incoming_ext_id=row["external_tx_id"],
                allow_same_csv=True,
            )
            if matched:
                row["is_duplicate"] = True
                row["matched_tx_id"] = int(matched["id"])
                row["match_reason"] = "fuzzy_match"
                row["matched_existing"] = {
                    "id": int(matched["id"]),
                    "tx_date": matched["tx_date"],
                    "merchant_clean": matched["merchant_clean"] or matched["merchant_raw"] or "",
                    "amount": matched["amount"],
                    "source": source_kind(matched["external_tx_id"]),
                }

    max_date_by_acct: Dict[int, str] = {}
    for row in staged_rows:
        aid = int(row["account_id"])
        dt = row["tx_date"]
        if aid not in max_date_by_acct or dt > max_date_by_acct[aid]:
            max_date_by_acct[aid] = dt

    exact_dup_count = sum(1 for r in staged_rows if r.get("match_reason") == "exact_id")
    fuzzy_match_count = sum(1 for r in staged_rows if r.get("match_reason") == "fuzzy_match")

    skipped_accounts_out: List[Dict[str, Any]] = []
    for k, meta in sorted(skipped_account_meta.items(), key=lambda item: -item[1]["rows"]):
        if meta["can_create"]:
            skipped_accounts_out.append(
                infer_account_defaults(
                    k,
                    rows=meta["rows"],
                    min_date=meta["min_date"],
                    max_date=meta["max_date"],
                    owner_hint=meta["owner"],
                    from_balances_csv=False,
                )
            )
        else:
            skipped_accounts_out.append(
                {
                    "csv_name": k,
                    "name": k,
                    "rows": meta["rows"],
                    "can_create": False,
                }
            )

    summary = {
        "detected_source": detected_source,
        "headers": headers,
        "resolved_mapping": mapping,
        "total_csv_rows": len(dict_rows),
        "total_parsed": len(staged_rows),
        "new_count": sum(1 for r in staged_rows if not r["is_duplicate"]),
        "duplicate_count": exact_dup_count + fuzzy_match_count,
        "exact_duplicate_count": exact_dup_count,
        "fuzzy_match_count": fuzzy_match_count,
        "skipped_missing_account_count": skipped_missing_account_rows,
        "skipped_accounts": skipped_accounts_out,
        "matched_accounts": sorted(matched_account_names),
        "max_date_by_account": max_date_by_acct,
        "warning_count": len(warnings),
        "categories_to_create": list(categories_to_create.values()),
    }
    return summary, staged_rows, warnings


def _ensure_imported_category(
    conn: sqlite3.Connection,
    spec: Dict[str, str],
    include_in_budget: bool,
) -> int:
    grp_row = conn.execute(
        "SELECT id, name FROM category_groups WHERE lower(name) = lower(?)",
        (spec["group_name"],),
    ).fetchone()
    grp_in_budget = 1 if (include_in_budget and spec["section"] == "expense") else 0
    if grp_row:
        group_id = int(grp_row["id"])
        group_name = grp_row["name"]
        if grp_in_budget == 1:
            conn.execute("UPDATE category_groups SET include_in_budget = 1 WHERE id = ?", (group_id,))
    else:
        max_sort = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM category_groups").fetchone()["m"]
        cur = conn.execute(
            """
            INSERT INTO category_groups (name, icon, section, budget_mode, budget_bucket, include_in_budget, sort_order)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                spec["group_name"],
                spec["group_icon"],
                spec["section"],
                spec["group_mode"],
                spec["group_bucket"],
                grp_in_budget,
                int(max_sort) + 10,
            ),
        )
        group_id = int(cur.lastrowid)
        group_name = spec["group_name"]

    cat_row = conn.execute(
        "SELECT id FROM categories WHERE lower(name) = lower(?)",
        (spec["cat_name"],),
    ).fetchone()
    if cat_row:
        return int(cat_row["id"])

    cat_in_budget = 1 if (include_in_budget and spec["cat_bucket"] in ("flex", "fixed")) else 0
    max_cat_sort = conn.execute(
        "SELECT COALESCE(MAX(sort_order), 0) AS m FROM categories WHERE group_id = ?",
        (group_id,),
    ).fetchone()["m"]
    c_cur = conn.execute(
        """
        INSERT INTO categories (group_id, group_name, name, icon, budget_bucket, include_in_budget, sort_order)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            group_id,
            group_name,
            spec["cat_name"],
            spec["cat_icon"],
            spec["cat_bucket"],
            cat_in_budget,
            int(max_cat_sort) + 10,
        ),
    )
    return int(c_cur.lastrowid)


def commit_csv_import(
    conn: sqlite3.Connection,
    csv_text: str,
    account_id: Optional[int] = None,
    preset: str = "auto",
    custom_mapping: Optional[Dict[str, Any]] = None,
    auto_create_categories: bool = True,
    clear_existing_categories: bool = False,
    include_new_categories_in_budget: bool = False,
    skip_dedup: bool = False,
    merge_matched_duplicates: bool = True,
    set_sync_cutoff: bool = False,
    account_map: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    if clear_existing_categories:
        delete_all_categories(conn)

    summary, staged_rows, warnings = parse_and_stage_csv(
        conn,
        csv_text=csv_text,
        account_id=account_id,
        preset=preset,
        custom_mapping=custom_mapping,
        auto_create_categories=auto_create_categories,
        clear_existing_categories=False,
        skip_dedup=skip_dedup,
        account_map=account_map,
    )

    created_cat_map: Dict[str, int] = {}
    if auto_create_categories:
        for c_spec in summary["categories_to_create"]:
            cid = _ensure_imported_category(conn, c_spec, include_in_budget=include_new_categories_in_budget)
            created_cat_map[c_spec["cat_name"].lower()] = cid

    inserted = 0
    merged_duplicates = 0
    skipped_duplicates = 0

    for idx, row in enumerate(staged_rows):
        final_cat_id = row["category_id"]
        if final_cat_id is None and row.get("new_category_spec"):
            final_cat_id = created_cat_map.get(row["new_category_spec"]["cat_name"].lower())

        if row["is_duplicate"]:
            matched_tx_id = row.get("matched_tx_id")
            if matched_tx_id is not None:
                add_alias(conn, row["external_tx_id"], matched_tx_id)
                if row.get("content_hash") and row["content_hash"] != row["external_tx_id"]:
                    add_alias(conn, row["content_hash"], matched_tx_id)
                if merge_matched_duplicates:
                    incoming_payload = {
                        "merchant_clean": row["merchant_clean"],
                        "category_id": final_cat_id,
                        "is_bill": row["is_bill"],
                        "bill_id": row["bill_id"],
                        "is_transfer": row["is_transfer"],
                        "tags": row["tags"],
                        "notes": row["notes"],
                        "is_reviewed": row["is_reviewed"],
                    }
                    if apply_incoming_details(conn, {"id": matched_tx_id}, incoming_payload, mode="smart"):
                        merged_duplicates += 1
                    else:
                        skipped_duplicates += 1
                else:
                    skipped_duplicates += 1
            else:
                skipped_duplicates += 1
            continue

        ext_id = row["external_tx_id"]
        if skip_dedup:
            ext_id = f"{ext_id}_force_{idx}_{hashlib.sha256(str(datetime.utcnow().timestamp()).encode()).hexdigest()[:6]}"

        cur = conn.execute(
            """
            INSERT OR IGNORE INTO transactions (
                account_id, external_tx_id, tx_date, amount,
                merchant_raw, merchant_clean, category_id,
                is_bill, bill_id, is_pending, is_reviewed,
                is_transfer, is_hidden, tags, notes, raw_payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["account_id"],
                ext_id,
                row["tx_date"],
                row["amount"],
                row["merchant_raw"],
                row["merchant_clean"],
                final_cat_id,
                row["is_bill"],
                row["bill_id"],
                row["is_pending"],
                row["is_reviewed"],
                row["is_transfer"],
                row["is_hidden"],
                row["tags"],
                row["notes"],
                row["raw_payload"],
            ),
        )
        if cur.rowcount > 0:
            inserted += 1
            if row.get("content_hash") and row["content_hash"] != ext_id:
                add_alias(conn, row["content_hash"], int(cur.lastrowid))
        else:
            skipped_duplicates += 1

    cutoff_dates_updated: Dict[int, str] = {}
    if set_sync_cutoff:
        for aid, max_dt in (summary.get("max_date_by_account") or {}).items():
            cur_row = conn.execute("SELECT sync_start_date FROM accounts WHERE id = ?", (aid,)).fetchone()
            existing_cutoff = (cur_row["sync_start_date"] or "") if cur_row else ""
            if not existing_cutoff or max_dt > existing_cutoff:
                conn.execute("UPDATE accounts SET sync_start_date = ? WHERE id = ?", (max_dt, aid))
                cutoff_dates_updated[aid] = max_dt

    from .transfer_service import auto_link_transfers

    linked_info = auto_link_transfers(conn)

    return {
        "inserted": inserted,
        "merged_duplicates": merged_duplicates,
        "skipped_duplicates": skipped_duplicates,
        "fuzzy_match_count": summary["fuzzy_match_count"],
        "skipped_missing_account_count": summary["skipped_missing_account_count"],
        "skipped_accounts": summary["skipped_accounts"],
        "matched_accounts": summary["matched_accounts"],
        "cutoff_dates_updated": cutoff_dates_updated,
        "total_parsed": summary["total_parsed"],
        "categories_created": len(created_cat_map),
        "auto_linked_transfers": linked_info["linked_pairs"],
        "warnings": warnings[:25],
    }


def _stage_balances_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    default_account_id: Optional[int] = None,
    account_map: Optional[Dict[str, int]] = None,
) -> Tuple[List[Tuple[int, str, float]], Dict[int, str], Dict[str, Any]]:
    headers, dict_rows = _read_csv_rows_forgiving(csv_text)
    lower_map = {h.strip().lower(): h for h in headers}
    date_col = next((lower_map[c] for c in ("balance_date", "date") if c in lower_map), None)
    bal_col = next((lower_map[c] for c in ("current_balance", "balance", "amount", "value") if c in lower_map), None)
    acct_col = next((lower_map[c] for c in ("account", "account_name", "account name") if c in lower_map), None)

    if not date_col or not bal_col:
        raise ValueError(f"Balance CSV must include Date and Balance columns (found: {headers}).")

    acct_rows = conn.execute("SELECT id, name, account_type FROM accounts").fetchall()
    acct_by_id = {int(r["id"]): dict(r) for r in acct_rows}
    acct_by_name = {normalize_account_name_key(r["name"]): dict(r) for r in acct_rows}
    acct_map_ci: Dict[str, int] = {
        normalize_account_name_key(k): int(v)
        for k, v in (account_map or {}).items()
        if k and v is not None
    }

    to_upsert: List[Tuple[int, str, float]] = []
    latest_month_by_acct: Dict[int, str] = {}
    matched_accounts: set = set()
    skipped_missing_account_rows = 0
    skipped_account_meta: Dict[str, Dict[str, Any]] = {}
    warnings: List[str] = []

    for idx, row in enumerate(dict_rows, start=2):
        resolved_acct: Optional[Dict[str, Any]] = None
        if default_account_id is not None:
            resolved_acct = acct_by_id.get(int(default_account_id))
            if not resolved_acct:
                skipped_missing_account_rows += 1
                lbl = f"Account #{default_account_id}"
                meta = skipped_account_meta.setdefault(
                    lbl, {"rows": 0, "can_create": False, "min_date": "", "max_date": "", "latest_balance": None}
                )
                meta["rows"] += 1
                continue
        elif acct_col and (row.get(acct_col) or "").strip():
            raw_aname = row[acct_col].strip()
            low_aname = normalize_account_name_key(raw_aname)
            mapped_id = acct_map_ci.get(low_aname)
            resolved_acct = acct_by_id.get(mapped_id) if mapped_id is not None else acct_by_name.get(low_aname)
            if not resolved_acct:
                skipped_missing_account_rows += 1
                meta = skipped_account_meta.setdefault(
                    raw_aname,
                    {"rows": 0, "can_create": True, "min_date": "", "max_date": "", "latest_balance": None},
                )
                meta["rows"] += 1
                try:
                    b_dt = parse_flexible_date(row.get(date_col, ""))
                    b_val = parse_currency_amount(row.get(bal_col, "0"))
                    if not meta["min_date"] or b_dt < meta["min_date"]:
                        meta["min_date"] = b_dt
                    if not meta["max_date"] or b_dt >= meta["max_date"]:
                        meta["max_date"] = b_dt
                        meta["latest_balance"] = b_val
                except ValueError:
                    pass
                continue
        else:
            skipped_missing_account_rows += 1
            lbl = "(No Account Matched)"
            meta = skipped_account_meta.setdefault(
                lbl, {"rows": 0, "can_create": False, "min_date": "", "max_date": "", "latest_balance": None}
            )
            meta["rows"] += 1
            continue

        try:
            b_date = parse_flexible_date(row.get(date_col, ""))
        except ValueError as exc:
            warnings.append(f"Row {idx}: {exc}")
            continue

        aid = int(resolved_acct["id"])
        matched_accounts.add(resolved_acct["name"])
        bal = parse_currency_amount(row.get(bal_col, "0"))
        to_upsert.append((aid, b_date, bal))
        ym = b_date[:7]
        if ym > latest_month_by_acct.get(aid, ""):
            latest_month_by_acct[aid] = ym

    skipped_accounts_out: List[Dict[str, Any]] = []
    for k, meta in sorted(skipped_account_meta.items(), key=lambda item: -item[1]["rows"]):
        if meta["can_create"]:
            skipped_accounts_out.append(
                infer_account_defaults(
                    k,
                    rows=meta["rows"],
                    min_date=meta["min_date"],
                    max_date=meta["max_date"],
                    latest_balance=meta["latest_balance"],
                    from_balances_csv=True,
                )
            )
        else:
            skipped_accounts_out.append(
                {
                    "csv_name": k,
                    "name": k,
                    "rows": meta["rows"],
                    "can_create": False,
                }
            )

    report = {
        "total_csv_rows": len(dict_rows),
        "ready_count": len(to_upsert),
        "matched_accounts": sorted(matched_accounts),
        "skipped_missing_account_count": skipped_missing_account_rows,
        "skipped_accounts": skipped_accounts_out,
        "warnings": warnings[:25],
    }
    return to_upsert, latest_month_by_acct, report


def preview_balances_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    default_account_id: Optional[int] = None,
    account_map: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    _, _, report = _stage_balances_csv(
        conn,
        csv_text=csv_text,
        default_account_id=default_account_id,
        account_map=account_map,
    )
    return report


def import_balances_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    default_account_id: Optional[int] = None,
    account_map: Optional[Dict[str, int]] = None,
) -> Dict[str, Any]:
    """
    Imports historical balance snapshots from CSV (matches Monarch's `Date,Balance,Account`
    CSV format as well as generic `Date,Balance` CSVs).
    SKIPS rows whose `Account` does not exist in Sol rather than failing or creating unwanted accounts.
    """
    to_upsert, latest_month_by_acct, report = _stage_balances_csv(
        conn,
        csv_text=csv_text,
        default_account_id=default_account_id,
        account_map=account_map,
    )

    if to_upsert:
        conn.executemany(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, source)
            VALUES (?, ?, ?, 'csv')
            ON CONFLICT(account_id, balance_date) DO UPDATE SET
                current_balance = excluded.current_balance,
                source = 'csv'
            """,
            to_upsert,
        )
        for aid, ym in latest_month_by_acct.items():
            conn.execute(
                "UPDATE accounts SET last_written_month = ? WHERE id = ? AND (last_written_month IS NULL OR last_written_month < ?)",
                (ym, aid, ym),
            )

    return {
        "upserted": len(to_upsert),
        "matched_accounts": report["matched_accounts"],
        "skipped_missing_account_count": report["skipped_missing_account_count"],
        "skipped_accounts": report["skipped_accounts"],
        "warnings": report["warnings"],
    }


def detect_accounts_from_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    filename: str = "",
) -> Dict[str, Any]:
    """
    Inspects any uploaded CSV (Monarch/Simplifi transactions CSV, Monarch balances CSV,
    or single-account bank CSV) and returns all missing accounts with smart inferred
    defaults ready for the Account Setup confirmation screen.
    """
    headers, dict_rows = _read_csv_rows_forgiving(csv_text)
    lower_set = {h.strip().lower() for h in headers}

    # Distinguish balance history CSV (`Date, Balance, [Account]`) from transaction CSV
    is_balance_csv = (
        ("balance" in lower_set or "current_balance" in lower_set)
        and not (lower_set & {"merchant", "payee", "description", "original statement", "debit", "credit"})
    )

    if is_balance_csv:
        report = preview_balances_csv(conn, csv_text=csv_text)
        missing = [s for s in report["skipped_accounts"] if s.get("can_create")]
        existing = report["matched_accounts"]
        csv_kind = "balances"
    else:
        summary, _, _ = parse_and_stage_csv(conn, csv_text=csv_text, auto_create_categories=False)
        missing = [s for s in summary["skipped_accounts"] if s.get("can_create")]
        existing = summary["matched_accounts"]
        csv_kind = "transactions"

    # Fallback for single-account bank CSVs that have no `Account` column:
    # propose one account derived from the uploaded filename!
    if not missing and not existing and dict_rows:
        stem = re.sub(r"\.csv$", "", (filename or "").strip(), flags=re.IGNORECASE)
        stem = re.sub(r"[_\-]+", " ", stem).strip()
        stem = re.sub(r"\s+", " ", stem) or "Imported Account"
        stem_key = normalize_account_name_key(stem)
        existing_match = next(
            (
                r["name"]
                for r in conn.execute("SELECT name FROM accounts").fetchall()
                if normalize_account_name_key(r["name"]) == stem_key
            ),
            None,
        )
        if existing_match:
            existing = [existing_match]
        else:
            missing = [
                infer_account_defaults(
                    stem,
                    rows=len(dict_rows),
                    from_balances_csv=is_balance_csv,
                )
            ]

    return {
        "csv_kind": csv_kind,
        "total_rows": len(dict_rows),
        "missing_accounts": missing,
        "existing_accounts": existing,
    }


def _query_exportable_transactions(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> List[sqlite3.Row]:
    clauses = ["COALESCE(t.is_split_parent, 0) = 0"]
    params: List[Any] = []
    if account_id is not None:
        clauses.append("t.account_id = ?")
        params.append(int(account_id))
    where_sql = "WHERE " + " AND ".join(clauses)
    return conn.execute(
        f"""
        SELECT
            t.tx_date AS date,
            a.id AS account_id,
            a.name AS account,
            a.owner AS owner,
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
            t.exclude_from_budget AS exclude_from_budget,
            t.exclude_from_reports AS exclude_from_reports,
            t.is_pending AS is_pending,
            t.is_reviewed AS is_reviewed,
            t.tags AS tags,
            t.notes AS notes,
            t.external_tx_id AS external_tx_id
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN category_groups cg ON cg.id = c.group_id
        LEFT JOIN bills b ON b.id = t.bill_id
        {where_sql}
        ORDER BY t.tx_date DESC, t.id DESC
        """,
        params,
    ).fetchall()


def export_monarch_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> str:
    """
    Exports transactions in Monarch Money's exact 8-column CSV import/export format:
    Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags
    """
    rows = _query_exportable_transactions(conn, account_id=account_id)
    buf = io.StringIO()
    fieldnames = [
        "Date",
        "Merchant",
        "Category",
        "Account",
        "Original Statement",
        "Notes",
        "Amount",
        "Tags",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for r in rows:
        cat_label = r["category"] or ("Transfer" if r["is_transfer"] else "Uncategorized")
        merchant_clean = (r["merchant"] or r["original_description"] or "Transaction").strip()
        orig_stmt = (r["original_description"] or merchant_clean).strip()
        writer.writerow(
            {
                "Date": r["date"],
                "Merchant": merchant_clean,
                "Category": cat_label,
                "Account": r["account"],
                "Original Statement": orig_stmt,
                "Notes": r["notes"] or "",
                "Amount": f"{float(r['amount']):.2f}",
                "Tags": r["tags"] or "",
            }
        )
    return buf.getvalue()


def export_monarch_balances_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> str:
    """
    Exports historical account balances in Monarch Money's exact Balance CSV format:
    Date,Balance,Account (ordered chronologically by Date ASC, matching Monarch's export).
    """
    clauses = []
    params: List[Any] = []
    if account_id is not None:
        clauses.append("ab.account_id = ?")
        params.append(int(account_id))
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"""
        SELECT ab.balance_date AS date, ab.current_balance AS balance, a.name AS account
        FROM account_balances ab
        JOIN accounts a ON a.id = ab.account_id
        {where_sql}
        ORDER BY ab.balance_date ASC, a.name ASC
        """,
        params,
    ).fetchall()

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["Date", "Balance", "Account"])
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {
                "Date": r["date"],
                "Balance": f"{float(r['balance']):.2f}",
                "Account": r["account"],
            }
        )
    return buf.getvalue()


def export_simplifi_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
    mode: str = "full",
) -> str:
    """
    Exports transactions in Quicken Simplifi's CSV formats:
    - mode == 'template': Official Quicken Simplifi Manual Import Template
      (`Date,Payee,Amount,Category,Tags,Notes,Check_No`, dates formatted `M/D/YY`,
      plain signed decimal amounts per Simplifi Support Article 4413430).
    - mode == 'full': Quicken Simplifi Full Reference Export
      (`Date,Account,Status,Payee,Category,Tags,Notes,Amount`, `M/D/YYYY`).
    """
    rows = _query_exportable_transactions(conn, account_id=account_id)
    buf = io.StringIO()

    if mode == "template":
        fieldnames = ["Date", "Payee", "Amount", "Category", "Tags", "Notes", "Check_No"]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            payee = (r["merchant"] or r["original_description"] or "Transaction").strip()
            cat_label = (r["category"] or ("Transfer" if r["is_transfer"] else "")).strip()
            writer.writerow(
                {
                    "Date": format_date_mdy_short_year(r["date"]),
                    "Payee": payee,
                    "Amount": f"{float(r['amount']):.2f}",
                    "Category": cat_label,
                    "Tags": (r["tags"] or "").strip(),
                    "Notes": (r["notes"] or "").strip(),
                    "Check_No": "",
                }
            )
    else:
        fieldnames = ["Date", "Account", "Status", "Payee", "Category", "Tags", "Notes", "Amount"]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            payee = (r["merchant"] or r["original_description"] or "Transaction").strip()
            cat_label = r["category"] or ("Transfer" if r["is_transfer"] else "Uncategorized")
            writer.writerow(
                {
                    "Date": format_date_mdy_no_pad(r["date"]),
                    "Account": r["account"],
                    "Status": "Pending" if r["is_pending"] else "Cleared",
                    "Payee": payee,
                    "Category": cat_label,
                    "Tags": r["tags"] or "",
                    "Notes": r["notes"] or "",
                    "Amount": f"{float(r['amount']):.2f}",
                }
            )
    return buf.getvalue()


def export_simplifi_balances_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> str:
    """
    Exports historical account balances matching Quicken Simplifi's official
    Import Historical Balances CSV template (`Date,Amount`, dates formatted `M/D/YY`,
    plain signed decimal amounts without '$' or commas per Simplifi Support Article 8912157).
    """
    clauses = []
    params: List[Any] = []
    if account_id is not None:
        clauses.append("ab.account_id = ?")
        params.append(int(account_id))
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"""
        SELECT
            ab.balance_date AS date,
            ab.current_balance AS amount
        FROM account_balances ab
        JOIN accounts a ON a.id = ab.account_id
        {where_sql}
        ORDER BY ab.balance_date ASC, ab.id ASC
        """,
        params,
    ).fetchall()

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["Date", "Amount"])
    writer.writeheader()
    for r in rows:
        writer.writerow(
            {
                "Date": format_date_mdy_short_year(r["date"]),
                "Amount": f"{float(r['amount']):.2f}",
            }
        )
    return buf.getvalue()


def export_transactions_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> str:
    rows = _query_exportable_transactions(conn, account_id=account_id)
    buf = io.StringIO()
    fieldnames = [
        "date",
        "account",
        "owner",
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
        "exclude_from_budget",
        "exclude_from_reports",
        "is_pending",
        "is_reviewed",
        "tags",
        "notes",
        "external_tx_id",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for r in rows:
        d = dict(r)
        d.pop("account_id", None)
        writer.writerow(d)
    return buf.getvalue()


def export_balances_csv(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
) -> str:
    clauses = []
    params: List[Any] = []
    if account_id is not None:
        clauses.append("ab.account_id = ?")
        params.append(int(account_id))
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"""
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
        {where_sql}
        ORDER BY ab.balance_date ASC, a.name ASC
        """,
        params,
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


def build_export_bundle_zip(
    conn: sqlite3.Connection,
    fmt: str = "monarch",  # 'monarch' | 'simplifi' | 'sol'
) -> bytes:
    """
    Exports EVERYTHING as 1 combined CSV AND every account as an individual CSV inside a single .zip:
    - fmt == 'monarch':
        * All_Accounts_Transactions.csv (Monarch 8-col format)
        * Accounts/<Account_Name>_Transactions.csv (one per account)
        * All_Accounts_Balances.csv (Monarch `Date,Balance,Account` format)
        * Balances/<Account_Name>_Balances.csv (one per account)
    - fmt == 'simplifi':
        * All_Accounts_Simplifi_Full.csv (`Date,Account,Status,Payee,Category,Tags,Notes,Amount`, M/D/YYYY)
        * All_Accounts_Simplifi_Template.csv (`Date,Payee,Amount,Category,Tags,Notes,Check_No`, M/D/YY)
        * Accounts_Import_Template/<Account_Name>_Simplifi_Import.csv (per-account Simplifi manual import template)
        * Accounts_Full/<Account_Name>_Simplifi_Full.csv (one per account)
        * Balances/<Account_Name>_Simplifi_Balances.csv (`Date,Amount`, M/D/YY per account for Simplifi Historical Balance import)
    - fmt == 'sol':
        * All_Accounts_Transactions.csv
        * Accounts/<Account_Name>_Transactions.csv (one per account)
        * All_Accounts_Balances.csv
        * Balances/<Account_Name>_Balances.csv (one per account)
    """
    accounts = [dict(r) for r in conn.execute("SELECT id, name FROM accounts ORDER BY name ASC").fetchall()]
    mem = io.BytesIO()
    used_slugs: Dict[str, int] = {}

    def unique_slug(raw_name: str) -> str:
        base = _safe_filename(raw_name)
        if base in used_slugs:
            used_slugs[base] += 1
            return f"{base}_{used_slugs[base]}"
        used_slugs[base] = 1
        return base

    with zipfile.ZipFile(mem, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if fmt == "monarch":
            zf.writestr("All_Accounts_Transactions.csv", export_monarch_csv(conn, account_id=None))
            zf.writestr("All_Accounts_Balances.csv", export_monarch_balances_csv(conn, account_id=None))
            for acct in accounts:
                slug = unique_slug(acct["name"])
                aid = int(acct["id"])
                zf.writestr(f"Accounts/{slug}_Transactions.csv", export_monarch_csv(conn, account_id=aid))
                zf.writestr(f"Balances/{slug}_Balances.csv", export_monarch_balances_csv(conn, account_id=aid))

        elif fmt == "simplifi":
            zf.writestr("All_Accounts_Simplifi_Full.csv", export_simplifi_csv(conn, account_id=None, mode="full"))
            zf.writestr("All_Accounts_Simplifi_Template.csv", export_simplifi_csv(conn, account_id=None, mode="template"))
            for acct in accounts:
                slug = unique_slug(acct["name"])
                aid = int(acct["id"])
                zf.writestr(
                    f"Accounts_Import_Template/{slug}_Simplifi_Import.csv",
                    export_simplifi_csv(conn, account_id=aid, mode="template"),
                )
                zf.writestr(
                    f"Accounts_Full/{slug}_Simplifi_Full.csv",
                    export_simplifi_csv(conn, account_id=aid, mode="full"),
                )
                zf.writestr(
                    f"Balances/{slug}_Simplifi_Balances.csv",
                    export_simplifi_balances_csv(conn, account_id=aid),
                )
        else:
            zf.writestr("All_Accounts_Transactions.csv", export_transactions_csv(conn, account_id=None))
            zf.writestr("All_Accounts_Balances.csv", export_balances_csv(conn, account_id=None))
            for acct in accounts:
                slug = unique_slug(acct["name"])
                aid = int(acct["id"])
                zf.writestr(f"Accounts/{slug}_Transactions.csv", export_transactions_csv(conn, account_id=aid))
                zf.writestr(f"Balances/{slug}_Balances.csv", export_balances_csv(conn, account_id=aid))

    return mem.getvalue()
