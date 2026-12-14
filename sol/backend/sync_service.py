import asyncio
import json
import logging
import sqlite3
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from .config import get_settings
from .crypto import decrypt_secret, encrypt_secret
from .db import get_db
from .dedup_service import (
    TxMatcher,
    add_alias,
    is_deleted_provider_tx,
    lookup_alias,
    merchants_similar,
)
from .providers.base import NormalizedTransaction, SyncProvider
from .providers.plaid_provider import (
    REAUTH_ERROR_CODES,
    PlaidProvider,
    _parse_plaid_iso_utc,
    extract_plaid_tx_metadata,
    is_plaid_update_stale,
)
from .rules import evaluate_transaction_enrichment
from .smart_enrichment import (
    build_learned_merchant_map,
    normalize_merchant_fingerprint,
)

_sol_root_logger = logging.getLogger("sol")
if not _sol_root_logger.handlers:
    _sol_handler = logging.StreamHandler(sys.stdout)
    _sol_handler.setFormatter(logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s"))
    _sol_root_logger.addHandler(_sol_handler)
_sol_root_logger.setLevel(logging.INFO)

logger = logging.getLogger("sol.sync")

_INSTITUTION_LOCKS: Dict[int, threading.Lock] = {}
_INSTITUTION_LOCKS_GUARD = threading.Lock()


def _get_institution_lock(institution_id: int) -> threading.Lock:
    with _INSTITUTION_LOCKS_GUARD:
        lock = _INSTITUTION_LOCKS.get(int(institution_id))
        if lock is None:
            lock = threading.Lock()
            _INSTITUTION_LOCKS[int(institution_id)] = lock
        return lock


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def should_write_account_update(account: Dict[str, Any], today: Optional[date] = None) -> bool:
    """
    Determines whether an account should write a synced update on `today`.
    Weekly rule:
      For sync_cadence == 'weekly', write whenever at least 7 days have elapsed
      since `last_written_date` (or on first sync if never written).
    Monthly catch-up rule (Spec Section 4):
      For sync_cadence == 'monthly', write whenever today.day >= sync_day
      AND last_written_month != current_month ('YYYY-MM') so a temporary hiccup
      on the 1st automatically catches up on the 2nd!
    """
    d = today or date.today()
    if account.get("is_closed"):
        return False
    cadence = (account.get("sync_cadence") or "daily").lower()
    if cadence == "manual":
        return False
    if cadence == "daily":
        return True
    if cadence == "weekly":
        last_date_str = (account.get("last_written_date") or "").strip()
        if not last_date_str:
            last_date_str = (account.get("latest_balance_date") or "").strip()
        if not last_date_str:
            raw_meta = account.get("property_meta")
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    import json as _json

                    raw_meta = _json.loads(raw_meta)
                except Exception:
                    raw_meta = {}
            if isinstance(raw_meta, dict):
                last_date_str = str(raw_meta.get("last_zestimate_at") or "").strip()
        if not last_date_str:
            return True
        try:
            last_d = date.fromisoformat(last_date_str[:10])
        except ValueError:
            return True
        return (d - last_d).days >= 7
    if cadence == "monthly":
        sync_day = max(1, min(28, int(account.get("sync_day") or 1)))
        cur_month = d.strftime("%Y-%m")
        return d.day >= sync_day and (account.get("last_written_month") != cur_month)
    return True


def get_plaid_trial_slot_status(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = get_settings()
    rows = conn.execute(
        """
        SELECT id, name, external_item_id, plaid_institution_id, product_scope, status, last_synced_at
        FROM institutions
        WHERE provider = 'plaid'
        ORDER BY id ASC
        """
    ).fetchall()
    used = len(rows)
    cap = max(0, int(settings.plaid_trial_item_cap or 0))
    unlimited = cap == 0
    return {
        "used_items": used,
        "trial_cap": cap,
        "unlimited": unlimited,
        "remaining_slots": None if unlimited else max(0, cap - used),
        "at_or_near_cap": False if unlimited else used >= max(1, cap - 2),
        "items": [dict(r) for r in rows],
    }


def check_duplicate_plaid_institution(
    conn: sqlite3.Connection,
    plaid_institution_id: Optional[str],
    institution_name: str,
    product_scope: str = "transactions",
) -> Optional[Dict[str, Any]]:
    if plaid_institution_id:
        row = conn.execute(
            """
            SELECT * FROM institutions
            WHERE provider = 'plaid' AND plaid_institution_id = ? AND product_scope = ?
            """,
            (plaid_institution_id, product_scope),
        ).fetchone()
        if row:
            return dict(row)

    row_by_name = conn.execute(
        """
        SELECT * FROM institutions
        WHERE provider = 'plaid' AND lower(name) = lower(?) AND product_scope = ?
        """,
        (institution_name.strip(), product_scope),
    ).fetchone()
    return dict(row_by_name) if row_by_name else None


def link_plaid_institution(
    conn: sqlite3.Connection,
    public_token: str,
    institution_name: str,
    plaid_institution_id: Optional[str] = None,
    product_scope: str = "transactions",
    force_duplicate: bool = False,
    provider: Optional[PlaidProvider] = None,
) -> Dict[str, Any]:
    """
    Exchanges public_token and persists encrypted access_token safely.
    Allows linking multiple Plaid logins at the same institution (e.g. separate household logins).
    """
    plaid = provider or PlaidProvider()
    exchanged = plaid.exchange_public_token(public_token)
    encrypted_token = encrypt_secret(exchanged["access_token"])

    cur = conn.execute(
        """
        INSERT INTO institutions (
            provider, external_item_id, plaid_institution_id, product_scope,
            name, encrypted_credentials, status
        ) VALUES ('plaid', ?, ?, ?, ?, ?, 'ok')
        """,
        (
            exchanged["item_id"],
            plaid_institution_id,
            product_scope,
            institution_name.strip(),
            encrypted_token,
        ),
    )
    inst_id = int(cur.lastrowid)
    ensure_institution_logo(conn, inst_id, provider=plaid)
    sync_summary = sync_single_institution(conn, inst_id, provider=plaid, force_write=True)
    return {"institution_id": inst_id, "item_id": exchanged["item_id"], "initial_sync": sync_summary}


def disconnect_plaid_institution(
    conn: sqlite3.Connection,
    institution_id: int,
    provider: Optional[PlaidProvider] = None,
) -> Dict[str, Any]:
    """
    Disconnects a Plaid institution by calling Plaid `/item/remove` (to stop monthly
    Production Item billing) and converting its accounts to manual accounts so all
    transactions and balance history remain intact.
    """
    from .providers.plaid_provider import PlaidApiError

    inst_row = conn.execute(
        "SELECT * FROM institutions WHERE id = ? AND provider = 'plaid'",
        (int(institution_id),),
    ).fetchone()
    if not inst_row:
        raise ValueError("Plaid institution not found.")
    inst = dict(inst_row)

    is_sim = str(inst.get("external_item_id") or "").startswith("sim_")
    plaid_removed = False
    if not is_sim:
        token = decrypt_secret(inst.get("encrypted_credentials"))
        if token:
            plaid = provider or PlaidProvider()
            try:
                plaid.remove_item(token)
                plaid_removed = True
            except PlaidApiError as exc:
                if exc.error_code == "ITEM_NOT_FOUND":
                    plaid_removed = True
                else:
                    raise

    acct_rows = conn.execute(
        "SELECT id FROM accounts WHERE institution_id = ?",
        (int(institution_id),),
    ).fetchall()
    converted_accounts = len(acct_rows)
    if converted_accounts > 0:
        existing_manual = conn.execute(
            "SELECT id FROM institutions WHERE provider = 'manual' AND lower(name) = lower(?)",
            (inst["name"],),
        ).fetchone()
        if existing_manual:
            manual_inst_id = int(existing_manual["id"])
        else:
            cur_m = conn.execute(
                "INSERT INTO institutions (provider, name, status) VALUES ('manual', ?, 'ok')",
                (inst["name"],),
            )
            manual_inst_id = int(cur_m.lastrowid)
        conn.execute(
            """
            UPDATE accounts
            SET institution_id = ?,
                external_account_id = NULL,
                sync_cadence = 'manual'
            WHERE institution_id = ?
            """,
            (manual_inst_id, int(institution_id)),
        )

    conn.execute("DELETE FROM sync_logs WHERE institution_id = ?", (int(institution_id),))
    conn.execute("DELETE FROM institutions WHERE id = ?", (int(institution_id),))
    return {
        "disconnected": True,
        "institution_id": int(institution_id),
        "institution_name": inst["name"],
        "plaid_item_removed": plaid_removed,
        "converted_accounts": converted_accounts,
    }


def ensure_institution_logo(
    conn: sqlite3.Connection,
    institution_id: int,
    provider: Optional[PlaidProvider] = None,
    force: bool = False,
) -> bool:
    """
    Fetches and caches official 152x152 PNG logo & primary brand color from Plaid's
    free `/institutions/get_by_id` or `/institutions/search` endpoints.
    Safe no-op if Plaid is unconfigured, simulated, Zillow, or already cached.
    """
    row = conn.execute("SELECT * FROM institutions WHERE id = ?", (int(institution_id),)).fetchone()
    if not row:
        return False
    inst = dict(row)
    if not force and (inst.get("logo_base64") or "").strip():
        return False
    ext_id = str(inst.get("external_item_id") or "")
    name = (inst.get("name") or "").strip()
    if ext_id.startswith("sim_") or name.lower() in ("", "zillow", "manual", "other"):
        return False

    plaid = provider if isinstance(provider, PlaidProvider) else PlaidProvider()
    if not plaid.is_configured:
        return False

    try:
        meta = plaid.fetch_institution_metadata(
            plaid_institution_id=inst.get("plaid_institution_id"),
            institution_name=name,
        )
    except Exception as exc:
        logger.debug("Could not fetch logo for institution %s (%s): %s", institution_id, name, exc)
        return False

    logo = meta.get("logo_base64")
    color = meta.get("primary_color")
    if not logo and not color:
        if force and (inst.get("logo_base64") or "").strip():
            conn.execute(
                "UPDATE institutions SET logo_base64 = NULL WHERE id = ?",
                (int(institution_id),),
            )
            return True
        return False

    if force:
        conn.execute(
            """
            UPDATE institutions
            SET logo_base64 = ?,
                primary_color = COALESCE(?, primary_color),
                plaid_institution_id = COALESCE(plaid_institution_id, ?)
            WHERE id = ?
            """,
            (logo, color, meta.get("plaid_institution_id"), int(institution_id)),
        )
    else:
        conn.execute(
            """
            UPDATE institutions
            SET logo_base64 = COALESCE(?, logo_base64),
                primary_color = COALESCE(?, primary_color),
                plaid_institution_id = COALESCE(plaid_institution_id, ?)
            WHERE id = ?
            """,
            (logo, color, meta.get("plaid_institution_id"), int(institution_id)),
        )
    return True


def refresh_all_institution_logos(
    conn: sqlite3.Connection,
    provider: Optional[PlaidProvider] = None,
    force: bool = False,
) -> Dict[str, int]:
    plaid = provider if isinstance(provider, PlaidProvider) else PlaidProvider()
    if not plaid.is_configured:
        return {"checked": 0, "updated": 0}
    where = "" if force else "WHERE COALESCE(TRIM(logo_base64), '') = ''"
    rows = conn.execute(f"SELECT id FROM institutions {where} ORDER BY id ASC").fetchall()
    updated = 0
    for r in rows:
        if ensure_institution_logo(conn, int(r["id"]), provider=plaid, force=force):
            updated += 1
    return {"checked": len(rows), "updated": updated}


def _lookup_tx_by_ext_or_alias(conn: sqlite3.Connection, ext_id: Optional[str]) -> Optional[sqlite3.Row]:
    clean_ext = (ext_id or "").strip()
    if not clean_ext:
        return None
    row = conn.execute(
        "SELECT * FROM transactions WHERE external_tx_id = ?",
        (clean_ext,),
    ).fetchone()
    if row:
        return row
    alias_tx_id = lookup_alias(conn, clean_ext)
    if alias_tx_id is not None:
        return conn.execute("SELECT * FROM transactions WHERE id = ?", (alias_tx_id,)).fetchone()
    return None


def _find_smart_pending_match(
    conn: sqlite3.Connection,
    account_id: int,
    ntx: NormalizedTransaction,
    claimed_ids: Optional[set[int]] = None,
) -> Optional[sqlite3.Row]:
    """
    Matches an incoming posted provider transaction against an existing `is_pending = 1` row
    on the same account (within ±7 days), handling:
      1. Exact cent match + similar merchant / normalized fingerprint (closest date wins, safe even with multiple charges).
      2. Unique exact cent match on the same account within ±7d when no unclaimed posted CSV/manual row conflicts
         (handles Simplifi/CSV merchant renames such as 'Bank Of America' vs Plaid 'ONLINE TRANSFER...').
      3. Tip / hold tolerance (up to 35% or $25 under $75) + similar merchant when uniquely matched.
    """
    if ntx.is_pending:
        return None
    excluded = claimed_ids or set()
    pend_cands = [
        r
        for r in conn.execute(
            """
            SELECT *
            FROM transactions
            WHERE account_id = ?
              AND is_pending = 1
              AND COALESCE(is_split_parent, 0) = 0
              AND ((amount < 0 AND ? < 0) OR (amount > 0 AND ? > 0))
              AND ABS(julianday(tx_date) - julianday(?)) <= 7
            ORDER BY ABS(julianday(tx_date) - julianday(?)) ASC, id ASC
            """,
            (account_id, float(ntx.amount), float(ntx.amount), ntx.tx_date, ntx.tx_date),
        ).fetchall()
        if int(r["id"]) not in excluded
    ]
    if not pend_cands:
        return None

    in_abs = abs(float(ntx.amount))
    in_fp = normalize_merchant_fingerprint(ntx.merchant_clean or ntx.merchant_raw)
    ntx_texts = [ntx.merchant_clean, ntx.merchant_raw, ntx.counterparty_name]

    exact_sim: List[sqlite3.Row] = []
    exact_any: List[sqlite3.Row] = []
    tip_sim: List[sqlite3.Row] = []

    for pc in pend_cands:
        pend_abs = abs(float(pc["amount"]))
        is_exact = abs(in_abs - pend_abs) < 0.005
        pc_fp = normalize_merchant_fingerprint(pc["merchant_clean"] or pc["merchant_raw"])
        sim = merchants_similar(
            [pc["merchant_clean"], pc["merchant_raw"]],
            ntx_texts,
        ) or (bool(in_fp) and in_fp == pc_fp)

        if is_exact:
            exact_any.append(pc)
            if sim:
                exact_sim.append(pc)
        if sim:
            tol = max(pend_abs * 0.35, 25.0 if pend_abs < 75.0 else 0.0)
            if abs(in_abs - pend_abs) <= tol:
                tip_sim.append(pc)

    if exact_sim:
        return exact_sim[0]

    # Only allow merchant-agnostic exact-cent matching for CSV/manual pending rows (e.g. renamed Monarch/Simplifi imports)
    # so Plaid-to-Plaid pending matches never collide across unrelated merchants of the same dollar amount.
    from .dedup_service import source_kind as _pending_source_kind

    exact_any_csv_manual = [
        pc for pc in exact_any if _pending_source_kind(pc["external_tx_id"]) in ("csv", "manual")
    ]
    if len(exact_any_csv_manual) == 1:
        # Ensure we don't steal a transaction that clearly belongs to an unclaimed posted row of the exact same amount
        posted_same_amt = conn.execute(
            """
            SELECT id, merchant_clean, merchant_raw
            FROM transactions
            WHERE account_id = ?
              AND is_pending = 0
              AND COALESCE(is_split_parent, 0) = 0
              AND ABS(amount - ?) < 0.005
              AND ABS(julianday(tx_date) - julianday(?)) <= 7
            """,
            (account_id, float(ntx.amount), ntx.tx_date),
        ).fetchall()
        has_posted_conflict = any(
            int(pr["id"]) not in excluded
            and merchants_similar([pr["merchant_clean"], pr["merchant_raw"]], ntx_texts)
            for pr in posted_same_amt
        )
        if not has_posted_conflict:
            return exact_any_csv_manual[0]

    if len(tip_sim) == 1:
        return tip_sim[0]

    return None


def _upsert_synced_transaction(
    conn: sqlite3.Connection,
    account_id: int,
    ntx: NormalizedTransaction,
    rules: List[Dict[str, Any]],
    bills: List[Dict[str, Any]],
    category_buckets: Dict[int, str],
    matcher: Optional[TxMatcher] = None,
    cat_lookup: Optional[List[Dict[str, Any]]] = None,
    open_accounts: Optional[List[Dict[str, Any]]] = None,
    learned_merchant_map: Optional[Dict[str, str]] = None,
    quiet_unchanged: bool = False,
    suppress_insert: bool = False,
    fallback_exact_amount_csv_match: bool = False,
    resolved_pending_out: Optional[List[str]] = None,
) -> str:
    """
    Inserts or updates a provider transaction without duplicating existing CSV/manual rows:
    - Updates pending rows IN PLACE when posted (preserving ID, transfer links, categories, notes, & review state).
    - Recognizes transactions via exact external_tx_id OR transaction_aliases.
    - Fuzzy-matches against existing CSV/manual transactions (same account, exact amount, ±7d)
      and links Plaid's external_tx_id to the existing row while preserving user edits.
    Returns 'added' | 'modified' | 'matched_existing' | 'unchanged' | 'skipped_replay_old'.
    """
    from .dedup_service import merge_transactions, source_kind

    active_matcher = matcher or TxMatcher(
        conn, account_ids=[account_id], allowed_sources={"csv", "manual"}, window_days=7
    )

    def _record_resolved(label_date: str, label_merchant: Optional[str], label_amt: float) -> None:
        if resolved_pending_out is not None:
            resolved_pending_out.append(f"{label_date} {(label_merchant or 'Tx')[:28]} {label_amt:+.2f}")

    existing = _lookup_tx_by_ext_or_alias(conn, ntx.external_tx_id)
    pending_row = (
        _lookup_tx_by_ext_or_alias(conn, ntx.pending_external_tx_id)
        if ntx.pending_external_tx_id
        else None
    )
    if pending_row is not None and int(pending_row["account_id"]) != int(account_id):
        pending_row = None

    if pending_row is None and existing is None and not ntx.is_pending:
        pending_row = _find_smart_pending_match(
            conn, account_id, ntx, claimed_ids=active_matcher.claimed
        )

    # If both a posted existing row AND a separate pending row matched, merge the pending row's edits onto existing
    if existing is not None and pending_row is not None and int(existing["id"]) != int(pending_row["id"]):
        was_pend = int(pending_row["is_pending"] or 0) == 1
        active_matcher.claim(int(pending_row["id"]))
        merge_transactions(conn, int(existing["id"]), int(pending_row["id"]))
        if was_pend and not ntx.is_pending:
            _record_resolved(ntx.tx_date, pending_row["merchant_clean"] or ntx.merchant_clean, ntx.amount)
        existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(existing["id"]),)).fetchone()
        pending_row = None

    # In-place Pending -> Posted transition (never DELETE pend_row so transfer_peer_tx_id & aliases stay intact!)
    if pending_row is not None and existing is None:
        pid = int(pending_row["id"])
        active_matcher.claim(pid)
        was_pending = int(pending_row["is_pending"] or 0) == 1
        old_ext_id = (pending_row["external_tx_id"] or "").strip()
        is_reviewed = bool(int(pending_row["is_reviewed"] or 0))
        from .smart_enrichment import clean_raw_merchant_string as _clean_raw_m

        pend_clean = (pending_row["merchant_clean"] or "").strip()
        pend_raw = (pending_row["merchant_raw"] or "").strip()
        auto_cleaned_pend = _clean_raw_m(pend_raw, amount=float(pending_row["amount"] or 0.0)) if pend_raw else ""
        has_custom_merchant = bool(
            pend_clean
            and (
                source_kind(old_ext_id) in ("csv", "manual")
                or (pend_clean != pend_raw and pend_clean.lower() != auto_cleaned_pend.lower())
            )
        )

        upd_fields: Dict[str, Any] = {
            "merchant_clean": (
                pending_row["merchant_clean"]
                if (is_reviewed or has_custom_merchant)
                else (ntx.merchant_clean or pending_row["merchant_clean"] or ntx.merchant_raw)
            ),
            "category_id": pending_row["category_id"],
            "is_bill": pending_row["is_bill"],
            "bill_id": pending_row["bill_id"],
            "is_transfer": pending_row["is_transfer"],
            "transfer_account_id": pending_row["transfer_account_id"],
            "is_hidden": pending_row["is_hidden"],
            "exclude_from_budget": pending_row["exclude_from_budget"],
            "exclude_from_reports": pending_row["exclude_from_reports"],
            "include_transfer_in_budget": pending_row["include_transfer_in_budget"],
            "include_transfer_in_reports": pending_row["include_transfer_in_reports"],
            "is_reviewed": pending_row["is_reviewed"],
            "tags": pending_row["tags"] or "",
        }

        if not pending_row["category_id"] and not pending_row["bill_id"] and not is_reviewed:
            cand = {
                "account_id": account_id,
                "external_tx_id": ntx.external_tx_id,
                "pending_external_tx_id": ntx.pending_external_tx_id,
                "tx_date": ntx.tx_date,
                "amount": ntx.amount,
                "merchant_raw": ntx.merchant_raw,
                "merchant_clean": upd_fields["merchant_clean"],
                "category_id": None,
                "is_bill": pending_row["is_bill"] or 0,
                "bill_id": None,
                "is_transfer": pending_row["is_transfer"] or 0,
                "transfer_account_id": pending_row["transfer_account_id"],
                "transfer_unlinked": pending_row["transfer_unlinked"] or 0,
                "is_hidden": pending_row["is_hidden"] or 0,
                "exclude_from_budget": pending_row["exclude_from_budget"] or 0,
                "exclude_from_reports": pending_row["exclude_from_reports"] or 0,
                "include_transfer_in_budget": pending_row["include_transfer_in_budget"] or 0,
                "include_transfer_in_reports": pending_row["include_transfer_in_reports"] or 0,
                "is_reviewed": 0,
                "tags": upd_fields["tags"],
                "notes": pending_row["notes"] or "",
                "counterparty_name": ntx.counterparty_name,
                "payment_channel": ntx.payment_channel,
                "raw_payload": ntx.raw_payload,
            }
            enriched = evaluate_transaction_enrichment(
                conn,
                cand,
                rules=rules,
                bills=bills,
                category_buckets=category_buckets,
                cat_lookup=cat_lookup,
                open_accounts=open_accounts,
                learned_merchant_map=learned_merchant_map,
            )
            for k in (
                "merchant_clean",
                "category_id",
                "is_bill",
                "bill_id",
                "is_transfer",
                "transfer_account_id",
                "is_hidden",
                "exclude_from_budget",
                "exclude_from_reports",
                "include_transfer_in_budget",
                "include_transfer_in_reports",
                "is_reviewed",
                "tags",
            ):
                upd_fields[k] = enriched[k]

        conn.execute(
            """
            UPDATE transactions
            SET external_tx_id = ?,
                pending_external_tx_id = COALESCE(?, pending_external_tx_id),
                tx_date = ?,
                amount = ?,
                is_pending = ?,
                merchant_raw = ?,
                merchant_clean = ?,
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
                tags = ?,
                merchant_logo_url = COALESCE(?, merchant_logo_url),
                merchant_website = COALESCE(?, merchant_website),
                counterparty_name = COALESCE(?, counterparty_name),
                payment_channel = COALESCE(?, payment_channel),
                raw_payload = ?
            WHERE id = ?
            """,
            (
                ntx.external_tx_id,
                ntx.pending_external_tx_id,
                ntx.tx_date,
                ntx.amount,
                1 if ntx.is_pending else 0,
                ntx.merchant_raw,
                upd_fields["merchant_clean"],
                upd_fields["category_id"],
                upd_fields["is_bill"],
                upd_fields["bill_id"],
                upd_fields["is_transfer"],
                upd_fields["transfer_account_id"],
                upd_fields["is_hidden"],
                upd_fields["exclude_from_budget"],
                upd_fields["exclude_from_reports"],
                upd_fields["include_transfer_in_budget"],
                upd_fields["include_transfer_in_reports"],
                upd_fields["is_reviewed"],
                upd_fields["tags"],
                ntx.merchant_logo_url,
                ntx.merchant_website,
                ntx.counterparty_name,
                ntx.payment_channel,
                ntx.raw_payload,
                pid,
            ),
        )
        if old_ext_id and old_ext_id != ntx.external_tx_id:
            add_alias(conn, old_ext_id, pid)
        if was_pending and not ntx.is_pending:
            _record_resolved(ntx.tx_date, upd_fields["merchant_clean"], ntx.amount)
        return "modified"

    if existing:
        eid = int(existing["id"])
        active_matcher.claim(eid)
        was_pending = int(existing["is_pending"] or 0) == 1

        # If an orphaned CSV/manual pending row also exists for this now-posted transaction, merge it cleanly
        if not ntx.is_pending:
            orphan_pend = _find_smart_pending_match(
                conn, account_id, ntx, claimed_ids=active_matcher.claimed | {eid}
            )
            if orphan_pend is not None and source_kind(orphan_pend["external_tx_id"]) in ("csv", "manual"):
                active_matcher.claim(int(orphan_pend["id"]))
                merge_transactions(conn, eid, int(orphan_pend["id"]))
                _record_resolved(
                    ntx.tx_date,
                    orphan_pend["merchant_clean"] or existing["merchant_clean"] or ntx.merchant_clean,
                    ntx.amount,
                )
                existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (eid,)).fetchone() or existing

        new_is_pending = 1 if ntx.is_pending else 0
        unchanged_core = (
            existing["tx_date"] == ntx.tx_date
            and round(float(existing["amount"]), 2) == round(float(ntx.amount), 2)
            and int(existing["is_pending"] or 0) == new_is_pending
        )
        # Preserve manually reviewed date on already-posted rows while always updating pending->posted
        keep_reviewed_date = bool(int(existing["is_reviewed"] or 0)) and not was_pending
        effective_date = existing["tx_date"] if keep_reviewed_date else ntx.tx_date

        conn.execute(
            """
            UPDATE transactions
            SET tx_date = ?,
                amount = ?,
                is_pending = ?,
                merchant_raw = ?,
                merchant_logo_url = COALESCE(?, merchant_logo_url),
                merchant_website = COALESCE(?, merchant_website),
                counterparty_name = COALESCE(?, counterparty_name),
                payment_channel = COALESCE(?, payment_channel),
                raw_payload = ?
            WHERE id = ?
            """,
            (
                effective_date,
                ntx.amount,
                new_is_pending,
                ntx.merchant_raw,
                ntx.merchant_logo_url,
                ntx.merchant_website,
                ntx.counterparty_name,
                ntx.payment_channel,
                ntx.raw_payload,
                eid,
            ),
        )
        if was_pending and not ntx.is_pending:
            _record_resolved(effective_date, existing["merchant_clean"] or ntx.merchant_clean, ntx.amount)
        if quiet_unchanged and unchanged_core:
            return "unchanged"
        return "modified"

    # Cross-source fuzzy match against pre-existing CSV / manual rows in the same account
    matched_existing = active_matcher.match(
        account_id=account_id,
        tx_date=ntx.tx_date,
        amount=ntx.amount,
        merchant_texts=[ntx.merchant_clean, ntx.merchant_raw, ntx.counterparty_name],
        incoming_ext_id=ntx.external_tx_id,
    )
    if matched_existing is None and fallback_exact_amount_csv_match:
        # During cursor replay, avoid duplicating a CSV/manual row whose merchant was renamed in Simplifi/Monarch
        exact_csv_cands = [
            r
            for r in conn.execute(
                """
                SELECT *
                FROM transactions
                WHERE account_id = ?
                  AND split_parent_id IS NULL
                  AND ABS(amount - ?) < 0.005
                  AND ABS(julianday(tx_date) - julianday(?)) <= 5
                ORDER BY ABS(julianday(tx_date) - julianday(?)) ASC, id ASC
                """,
                (account_id, float(ntx.amount), ntx.tx_date, ntx.tx_date),
            ).fetchall()
            if int(r["id"]) not in active_matcher.claimed
            and source_kind(r["external_tx_id"]) in ("csv", "manual")
        ]
        if len(exact_csv_cands) == 1:
            matched_existing = dict(exact_csv_cands[0])
            active_matcher.claim(int(matched_existing["id"]))

    if matched_existing:
        mid = int(matched_existing["id"])
        prev_row = conn.execute(
            "SELECT is_pending, merchant_clean FROM transactions WHERE id = ?", (mid,)
        ).fetchone()
        was_pending = bool(prev_row and int(prev_row["is_pending"] or 0) == 1)
        old_ext_id = str(matched_existing.get("external_tx_id") or "")
        is_manual_xfer = old_ext_id.startswith("manual_xfer_")
        is_reviewed = bool(int(matched_existing.get("is_reviewed") or 0))
        if old_ext_id and old_ext_id != ntx.external_tx_id:
            add_alias(conn, old_ext_id, mid)
        conn.execute(
            """
            UPDATE transactions
            SET external_tx_id = ?,
                pending_external_tx_id = COALESCE(?, pending_external_tx_id),
                is_pending = ?,
                tx_date = CASE WHEN ? THEN ? ELSE tx_date END,
                merchant_raw = CASE
                    WHEN ? OR merchant_raw IS NULL OR TRIM(merchant_raw) = '' THEN ?
                    ELSE merchant_raw
                END,
                merchant_clean = CASE
                    WHEN (? AND NOT ?) OR merchant_clean IS NULL OR TRIM(merchant_clean) = '' THEN ?
                    ELSE merchant_clean
                END,
                merchant_logo_url = COALESCE(?, merchant_logo_url),
                merchant_website = COALESCE(?, merchant_website),
                counterparty_name = COALESCE(?, counterparty_name),
                payment_channel = COALESCE(?, payment_channel),
                raw_payload = CASE WHEN ? AND ? IS NOT NULL THEN ? ELSE COALESCE(raw_payload, ?) END
            WHERE id = ?
            """,
            (
                ntx.external_tx_id,
                ntx.pending_external_tx_id,
                1 if ntx.is_pending else 0,
                1 if (is_manual_xfer or (was_pending and not ntx.is_pending)) else 0,
                ntx.tx_date,
                1 if is_manual_xfer else 0,
                ntx.merchant_raw,
                1 if is_manual_xfer else 0,
                1 if is_reviewed else 0,
                ntx.merchant_clean or ntx.merchant_raw,
                ntx.merchant_logo_url,
                ntx.merchant_website,
                ntx.counterparty_name,
                ntx.payment_channel,
                1 if is_manual_xfer else 0,
                ntx.raw_payload,
                ntx.raw_payload,
                ntx.raw_payload,
                mid,
            ),
        )
        if was_pending and not ntx.is_pending:
            _record_resolved(
                ntx.tx_date,
                (prev_row["merchant_clean"] if prev_row else None) or ntx.merchant_clean,
                ntx.amount,
            )
        return "matched_existing"

    if suppress_insert:
        return "skipped_replay_old"

    candidate = {
        "account_id": account_id,
        "external_tx_id": ntx.external_tx_id,
        "pending_external_tx_id": ntx.pending_external_tx_id,
        "tx_date": ntx.tx_date,
        "amount": ntx.amount,
        "merchant_raw": ntx.merchant_raw,
        "merchant_clean": ntx.merchant_clean or ntx.merchant_raw,
        "category_id": None,
        "is_bill": 0,
        "bill_id": None,
        "is_transfer": 0,
        "transfer_account_id": None,
        "transfer_unlinked": 0,
        "is_hidden": 0,
        "exclude_from_budget": 0,
        "exclude_from_reports": 0,
        "include_transfer_in_budget": 0,
        "include_transfer_in_reports": 0,
        "is_reviewed": 0,
        "tags": "",
        "notes": "",
        "counterparty_name": ntx.counterparty_name,
        "payment_channel": ntx.payment_channel,
        "raw_payload": ntx.raw_payload,
    }

    enriched = evaluate_transaction_enrichment(
        conn,
        candidate,
        rules=rules,
        bills=bills,
        category_buckets=category_buckets,
        cat_lookup=cat_lookup,
        open_accounts=open_accounts,
        learned_merchant_map=learned_merchant_map,
    )
    candidate.update(
        {
            "merchant_clean": enriched["merchant_clean"],
            "category_id": enriched["category_id"],
            "is_bill": enriched["is_bill"],
            "bill_id": enriched["bill_id"],
            "is_transfer": enriched["is_transfer"],
            "transfer_account_id": enriched["transfer_account_id"],
            "is_hidden": enriched["is_hidden"],
            "exclude_from_budget": enriched["exclude_from_budget"],
            "exclude_from_reports": enriched["exclude_from_reports"],
            "include_transfer_in_budget": enriched["include_transfer_in_budget"],
            "include_transfer_in_reports": enriched["include_transfer_in_reports"],
            "is_reviewed": enriched["is_reviewed"],
            "tags": enriched["tags"],
        }
    )

    cur = conn.execute(
        """
        INSERT INTO transactions (
            account_id, external_tx_id, pending_external_tx_id, tx_date, amount,
            merchant_raw, merchant_clean, category_id,
            is_bill, bill_id, is_pending, is_reviewed,
            is_transfer, transfer_account_id, transfer_unlinked, is_hidden,
            exclude_from_budget, exclude_from_reports,
            include_transfer_in_budget, include_transfer_in_reports,
            tags, notes,
            merchant_logo_url, merchant_website, counterparty_name, payment_channel,
            raw_payload
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            account_id,
            ntx.external_tx_id,
            ntx.pending_external_tx_id,
            ntx.tx_date,
            ntx.amount,
            ntx.merchant_raw,
            candidate["merchant_clean"],
            candidate["category_id"],
            candidate["is_bill"],
            candidate["bill_id"],
            1 if ntx.is_pending else 0,
            candidate["is_reviewed"],
            candidate["is_transfer"],
            candidate["transfer_account_id"],
            candidate["transfer_unlinked"],
            candidate["is_hidden"],
            candidate["exclude_from_budget"],
            candidate["exclude_from_reports"],
            candidate["include_transfer_in_budget"],
            candidate["include_transfer_in_reports"],
            candidate["tags"],
            candidate["notes"],
            ntx.merchant_logo_url,
            ntx.merchant_website,
            ntx.counterparty_name,
            ntx.payment_channel,
            ntx.raw_payload,
        ),
    )
    active_matcher.claim(int(cur.lastrowid))
    return "added"


def backfill_transaction_plaid_metadata(conn: sqlite3.Connection) -> int:
    """
    Populates merchant_logo_url, merchant_website, counterparty_name, and payment_channel
    for existing Plaid-synced transactions from their stored raw_payload JSON ($0).
    """
    rows = conn.execute(
        """
        SELECT id, merchant_clean, raw_payload
        FROM transactions
        WHERE raw_payload LIKE '{%'
          AND merchant_logo_url IS NULL
        """
    ).fetchall()
    updated = 0
    for r in rows:
        meta = extract_plaid_tx_metadata(r["raw_payload"], merchant_clean=r["merchant_clean"])
        if any(meta.values()):
            conn.execute(
                """
                UPDATE transactions
                SET merchant_logo_url = COALESCE(?, merchant_logo_url),
                    merchant_website = COALESCE(?, merchant_website),
                    counterparty_name = COALESCE(?, counterparty_name),
                    payment_channel = COALESCE(?, payment_channel)
                WHERE id = ?
                """,
                (
                    meta["merchant_logo_url"],
                    meta["merchant_website"],
                    meta["counterparty_name"],
                    meta["payment_channel"],
                    int(r["id"]),
                ),
            )
            updated += 1
    return updated


def _cleanup_orphan_manual_institution(conn: sqlite3.Connection, inst_id: Optional[int]) -> None:
    if not inst_id:
        return
    row = conn.execute("SELECT provider FROM institutions WHERE id = ?", (int(inst_id),)).fetchone()
    if not row or row["provider"] != "manual":
        return
    still_used = conn.execute(
        "SELECT 1 FROM accounts WHERE institution_id = ? LIMIT 1",
        (int(inst_id),),
    ).fetchone()
    if not still_used:
        conn.execute("DELETE FROM institutions WHERE id = ?", (int(inst_id),))


def _default_plaid_cadence(account_type: Optional[str]) -> str:
    return "monthly" if (account_type or "").lower() in ("investment", "loan", "asset") else "daily"


def _find_unique_manual_takeover_match(
    conn: sqlite3.Connection,
    nacct: Any,
    claimed_ids: set[int],
) -> Optional[Dict[str, Any]]:
    """
    Finds an unambiguous unlinked manual account that matches an incoming Plaid account
    so pre-created manual accounts (with imported CSV history and an optional
    `sync_start_date` cutoff) are seamlessly taken over on initial Plaid link.
    Never guesses when multiple candidates match.
    """
    candidates = [
        dict(r)
        for r in conn.execute(
            """
            SELECT a.*
            FROM accounts a
            LEFT JOIN institutions i ON i.id = a.institution_id
            WHERE a.external_account_id IS NULL
              AND COALESCE(TRIM(a.zillow_zpid), '') = ''
              AND COALESCE(a.is_closed, 0) = 0
              AND (i.provider IS NULL OR i.provider = 'manual')
            ORDER BY a.id ASC
            """
        ).fetchall()
        if int(r["id"]) not in claimed_ids
    ]
    if not candidates:
        return None

    from .csv_service import normalize_account_name_key

    in_mask = (nacct.mask or "").strip()[-4:]
    in_type = (nacct.account_type or "").strip().lower()
    in_names = {
        normalize_account_name_key(n)
        for n in (nacct.name, getattr(nacct, "official_name", None))
        if n and n.strip()
    }

    # Priority 1: Exact last-4 mask + same account_type
    if in_mask:
        mask_matches = [
            c
            for c in candidates
            if (c.get("mask") or "").strip()[-4:] == in_mask
            and (c.get("account_type") or "").strip().lower() == in_type
        ]
        if len(mask_matches) == 1:
            return mask_matches[0]

    # Priority 2: Normalized account name match (with compatible mask)
    if in_names:
        name_matches = []
        for c in candidates:
            cname = normalize_account_name_key(c.get("name"))
            cmask = (c.get("mask") or "").strip()[-4:]
            if cname in in_names and (not cmask or not in_mask or cmask == in_mask):
                name_matches.append(c)
        if len(name_matches) == 1:
            return name_matches[0]

    return None


def takeover_manual_account_with_plaid(
    conn: sqlite3.Connection,
    manual_account_id: int,
    plaid_account_id: int,
    sync_start_date: Optional[str] = None,
    disconnect_old_institution: bool = False,
    provider: Optional[PlaidProvider] = None,
) -> Dict[str, Any]:
    """
    Transfers a Plaid account's live connection onto an existing manual OR Plaid account,
    preserving the target account's name, type, sort order, imported/existing transactions,
    balance history, and `sync_start_date` ("Ignore Plaid Before") cutoff, then
    removes the duplicate Plaid shell account and optionally disconnects the old Plaid
    institution (`/item/remove`) when no accounts remain on it.
    """
    import re

    if int(manual_account_id) == int(plaid_account_id):
        raise ValueError("Choose two different accounts.")

    manual_row = conn.execute(
        """
        SELECT a.*, i.provider AS institution_provider, i.name AS institution_name
        FROM accounts a
        LEFT JOIN institutions i ON i.id = a.institution_id
        WHERE a.id = ?
        """,
        (int(manual_account_id),),
    ).fetchone()
    if not manual_row:
        raise ValueError("Target account not found.")
    manual = dict(manual_row)

    if manual.get("is_closed"):
        raise ValueError(f"'{manual['name']}' is closed. Reopen it before attaching Plaid.")
    if (manual.get("zillow_zpid") or "").strip():
        raise ValueError(f"'{manual['name']}' is a Zillow property and cannot be linked to Plaid.")

    plaid_row = conn.execute(
        """
        SELECT a.*, i.provider AS institution_provider, i.name AS institution_name
        FROM accounts a
        LEFT JOIN institutions i ON i.id = a.institution_id
        WHERE a.id = ?
        """,
        (int(plaid_account_id),),
    ).fetchone()
    if not plaid_row:
        raise ValueError("Plaid account not found.")
    plaid = dict(plaid_row)

    if plaid.get("is_closed"):
        raise ValueError(f"'{plaid['name']}' is closed. Reopen it before linking.")
    if plaid.get("institution_provider") != "plaid" or not plaid.get("external_account_id"):
        raise ValueError(f"'{plaid['name']}' is not a Plaid-linked account.")

    if sync_start_date is not None:
        cleaned_cutoff = sync_start_date.strip()
        if cleaned_cutoff and not re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned_cutoff):
            raise ValueError("Ignore Plaid Before date must be YYYY-MM-DD or empty.")
        cutoff = cleaned_cutoff
    else:
        cutoff = (manual.get("sync_start_date") or "").strip()

    old_manual_inst_id = manual.get("institution_id")
    old_was_plaid = manual.get("institution_provider") == "plaid"
    plaid_ext_id = plaid["external_account_id"]
    new_cadence = (
        _default_plaid_cadence(manual.get("account_type"))
        if (manual.get("sync_cadence") or "manual") == "manual"
        else manual.get("sync_cadence")
    )
    new_mask = (manual.get("mask") or "").strip() or plaid.get("mask")
    new_official = plaid.get("official_name") or manual.get("official_name")
    months = [m for m in (manual.get("last_written_month"), plaid.get("last_written_month")) if m]
    new_last_written_month = max(months) if months else None

    # Release UNIQUE external_account_id on the Plaid shell before attaching to the manual account
    conn.execute("UPDATE accounts SET external_account_id = NULL WHERE id = ?", (int(plaid_account_id),))
    conn.execute(
        """
        UPDATE accounts
        SET institution_id = ?,
            external_account_id = ?,
            official_name = ?,
            mask = ?,
            sync_cadence = ?,
            sync_start_date = ?,
            last_written_month = ?
        WHERE id = ?
        """,
        (
            plaid["institution_id"],
            plaid_ext_id,
            new_official,
            new_mask,
            new_cadence,
            cutoff or None,
            new_last_written_month,
            int(manual_account_id),
        ),
    )

    # Migrate / deduplicate transactions from the Plaid shell onto the manual account
    tx_moved = 0
    tx_linked_existing = 0
    tx_skipped_cutoff = 0
    tx_skipped_deleted = 0
    tx_skipped_balance_only = 0

    plaid_txs = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM transactions
            WHERE account_id = ? AND split_parent_id IS NULL
            ORDER BY tx_date ASC, id ASC
            """,
            (int(plaid_account_id),),
        ).fetchall()
    ]
    matcher = TxMatcher(conn, account_ids=[int(manual_account_id)], allowed_sources={"csv", "manual"})
    provider_matcher = (
        TxMatcher(conn, account_ids=[int(manual_account_id)], allowed_sources={"provider"})
        if old_was_plaid
        else None
    )

    for ptx in plaid_txs:
        pid = int(ptx["id"])
        p_ext = ptx.get("external_tx_id")
        p_pend = ptx.get("pending_external_tx_id")

        if manual.get("tracking_mode") == "balance_only":
            conn.execute("DELETE FROM transactions WHERE id = ?", (pid,))
            tx_skipped_balance_only += 1
            continue

        if cutoff and (ptx.get("tx_date") or "") < cutoff:
            conn.execute("DELETE FROM transactions WHERE id = ?", (pid,))
            tx_skipped_cutoff += 1
            continue

        if is_deleted_provider_tx(conn, p_ext, p_pend):
            conn.execute("DELETE FROM transactions WHERE id = ?", (pid,))
            tx_skipped_deleted += 1
            continue

        # Already known on manual account via alias?
        if p_ext:
            alias_target = lookup_alias(conn, p_ext)
            if alias_target is not None:
                existing_on_manual = conn.execute(
                    "SELECT id FROM transactions WHERE id = ? AND account_id = ?",
                    (alias_target, int(manual_account_id)),
                ).fetchone()
                if existing_on_manual:
                    conn.execute("DELETE FROM transactions WHERE id = ?", (pid,))
                    tx_linked_existing += 1
                    continue

        matched_existing = None
        if not ptx.get("is_split_parent"):
            matched_existing = matcher.match(
                account_id=int(manual_account_id),
                tx_date=ptx["tx_date"],
                amount=float(ptx["amount"]),
                merchant_texts=[ptx.get("merchant_clean"), ptx.get("merchant_raw")],
                incoming_ext_id=p_ext,
            )
            if matched_existing is None and provider_matcher is not None:
                matched_existing = provider_matcher.match(
                    account_id=int(manual_account_id),
                    tx_date=ptx["tx_date"],
                    amount=float(ptx["amount"]),
                    merchant_texts=[ptx.get("merchant_clean"), ptx.get("merchant_raw")],
                    incoming_ext_id=None,
                )

        if matched_existing:
            target_id = int(matched_existing["id"])
            old_ext_id = matched_existing.get("external_tx_id")
            plaid_aliases = [
                r["alias"]
                for r in conn.execute(
                    "SELECT alias FROM transaction_aliases WHERE transaction_id = ?",
                    (pid,),
                ).fetchall()
            ]
            # Delete duplicate Plaid row first so external_tx_id UNIQUE constraint is free
            conn.execute("DELETE FROM transactions WHERE id = ?", (pid,))
            if old_ext_id and old_ext_id != p_ext:
                add_alias(conn, old_ext_id, target_id)
            if p_ext:
                is_manual_xfer = str(old_ext_id or "").startswith("manual_xfer_")
                is_reviewed = bool(int(matched_existing.get("is_reviewed") or 0))
                conn.execute(
                    """
                    UPDATE transactions
                    SET external_tx_id = ?,
                        pending_external_tx_id = COALESCE(?, pending_external_tx_id),
                        is_pending = ?,
                        tx_date = CASE WHEN ? THEN ? ELSE tx_date END,
                        merchant_raw = CASE
                            WHEN ? OR merchant_raw IS NULL OR TRIM(merchant_raw) = '' THEN ?
                            ELSE merchant_raw
                        END,
                        merchant_clean = CASE
                            WHEN (? AND NOT ?) OR merchant_clean IS NULL OR TRIM(merchant_clean) = '' THEN ?
                            ELSE merchant_clean
                        END,
                        merchant_logo_url = COALESCE(?, merchant_logo_url),
                        merchant_website = COALESCE(?, merchant_website),
                        counterparty_name = COALESCE(?, counterparty_name),
                        payment_channel = COALESCE(?, payment_channel),
                        raw_payload = CASE WHEN ? AND ? IS NOT NULL THEN ? ELSE COALESCE(raw_payload, ?) END
                    WHERE id = ?
                    """,
                    (
                        p_ext,
                        p_pend,
                        int(ptx.get("is_pending") or 0),
                        1 if is_manual_xfer else 0,
                        ptx["tx_date"],
                        1 if is_manual_xfer else 0,
                        ptx.get("merchant_raw"),
                        1 if is_manual_xfer else 0,
                        1 if is_reviewed else 0,
                        ptx.get("merchant_clean") or ptx.get("merchant_raw"),
                        ptx.get("merchant_logo_url"),
                        ptx.get("merchant_website"),
                        ptx.get("counterparty_name"),
                        ptx.get("payment_channel"),
                        1 if is_manual_xfer else 0,
                        ptx.get("raw_payload"),
                        ptx.get("raw_payload"),
                        ptx.get("raw_payload"),
                        target_id,
                    ),
                )
            for al in plaid_aliases:
                add_alias(conn, al, target_id)
            tx_linked_existing += 1
        else:
            conn.execute(
                "UPDATE transactions SET account_id = ? WHERE id = ? OR split_parent_id = ?",
                (int(manual_account_id), pid, pid),
            )
            tx_moved += 1

    # Merge balances without overwriting existing imported dates on the manual account
    balances_merged = 0
    plaid_bals = conn.execute(
        "SELECT * FROM account_balances WHERE account_id = ? ORDER BY balance_date ASC",
        (int(plaid_account_id),),
    ).fetchall()
    for b in plaid_bals:
        cur_b = conn.execute(
            """
            INSERT OR IGNORE INTO account_balances (
                account_id, balance_date, current_balance, available_balance, credit_limit, source
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                int(manual_account_id),
                b["balance_date"],
                b["current_balance"],
                b["available_balance"],
                b["credit_limit"],
                b["source"],
            ),
        )
        balances_merged += cur_b.rowcount

    # Reparent tombstones, bills, and rules pointing at the Plaid shell
    conn.execute(
        "UPDATE deleted_external_tx_ids SET account_id = ? WHERE account_id = ?",
        (int(manual_account_id), int(plaid_account_id)),
    )
    conn.execute(
        "UPDATE bills SET account_id = ? WHERE account_id = ?",
        (int(manual_account_id), int(plaid_account_id)),
    )
    conn.execute(
        "UPDATE rules SET match_account_id = ? WHERE match_account_id = ?",
        (int(manual_account_id), int(plaid_account_id)),
    )
    shell_has_holdings = conn.execute(
        "SELECT 1 FROM investment_holdings WHERE account_id = ? LIMIT 1",
        (int(plaid_account_id),),
    ).fetchone()
    if shell_has_holdings:
        conn.execute("DELETE FROM investment_holdings WHERE account_id = ?", (int(manual_account_id),))
        conn.execute(
            "UPDATE investment_holdings SET account_id = ? WHERE account_id = ?",
            (int(manual_account_id), int(plaid_account_id)),
        )

    # Remove the now-empty Plaid shell account and clean up / disconnect the old institution
    conn.execute("DELETE FROM accounts WHERE id = ?", (int(plaid_account_id),))
    old_institution_disconnected = False
    old_institution_name = manual.get("institution_name")
    old_institution_remaining_accounts: Optional[int] = None
    old_institution_disconnect_error: Optional[str] = None

    if old_was_plaid and old_manual_inst_id and int(old_manual_inst_id) != int(plaid["institution_id"]):
        remaining_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM accounts WHERE institution_id = ?",
            (int(old_manual_inst_id),),
        ).fetchone()
        old_institution_remaining_accounts = int(remaining_row["cnt"]) if remaining_row else 0
        if disconnect_old_institution and old_institution_remaining_accounts == 0:
            try:
                dres = disconnect_plaid_institution(conn, int(old_manual_inst_id), provider=provider)
                old_institution_disconnected = True
                old_institution_name = dres.get("institution_name") or old_institution_name
            except Exception as exc:
                old_institution_disconnect_error = str(exc)
    elif not old_was_plaid:
        _cleanup_orphan_manual_institution(conn, old_manual_inst_id)

    from .transfer_service import auto_link_transfers

    auto_link_transfers(conn)

    return {
        "status": "ok",
        "manual_account_id": int(manual_account_id),
        "manual_account_name": manual["name"],
        "removed_plaid_account_id": int(plaid_account_id),
        "removed_plaid_account_name": plaid["name"],
        "institution_name": plaid.get("institution_name"),
        "sync_start_date": cutoff or None,
        "sync_cadence": new_cadence,
        "tx_moved": tx_moved,
        "tx_linked_existing": tx_linked_existing,
        "tx_skipped_cutoff": tx_skipped_cutoff,
        "tx_skipped_deleted": tx_skipped_deleted,
        "tx_skipped_balance_only": tx_skipped_balance_only,
        "balances_merged": balances_merged,
        "old_institution_disconnected": old_institution_disconnected,
        "old_institution_name": old_institution_name,
        "old_institution_remaining_accounts": old_institution_remaining_accounts,
        "old_institution_disconnect_error": old_institution_disconnect_error,
    }


def record_institution_sync_exception(
    conn: sqlite3.Connection,
    institution_id: int,
    error_message: str,
    started_at: Optional[str] = None,
) -> None:
    """Persists an unexpected sync exception onto `institutions` and `sync_logs` and commits."""
    msg = (str(error_message or "Sync failed").strip() or "Sync failed")[:280]
    now_iso = utc_now_iso()
    conn.execute(
        """
        UPDATE institutions
        SET status = 'error',
            last_error = ?,
            last_error_message = ?
        WHERE id = ?
        """,
        (msg, msg, int(institution_id)),
    )
    conn.execute(
        """
        INSERT INTO sync_logs (institution_id, started_at, finished_at, status, message)
        VALUES (?, ?, ?, 'error', ?)
        """,
        (int(institution_id), started_at or now_iso, now_iso, msg),
    )
    conn.commit()


def sync_single_institution(
    conn: sqlite3.Connection,
    institution_id: int,
    provider: Optional[SyncProvider] = None,
    today: Optional[date] = None,
    force_write: bool = False,
    daily_only: bool = False,
    reset_cursor: bool = False,
    reconcile_only_recent_days: Optional[int] = None,
    unblocked_ext_ids: Optional[set[str]] = None,
) -> Dict[str, Any]:
    with _get_institution_lock(int(institution_id)):
        res = _sync_single_institution_locked(
            conn,
            institution_id,
            provider=provider,
            today=today,
            force_write=force_write,
            daily_only=daily_only,
            reset_cursor=reset_cursor,
            reconcile_only_recent_days=reconcile_only_recent_days,
            unblocked_ext_ids=unblocked_ext_ids,
        )
        # Commit while still holding the per-institution lock so any concurrent sync
        # waiting on this lock sees the committed cursor and rows immediately.
        conn.commit()
        return res


def _sync_single_institution_locked(
    conn: sqlite3.Connection,
    institution_id: int,
    provider: Optional[SyncProvider] = None,
    today: Optional[date] = None,
    force_write: bool = False,
    daily_only: bool = False,
    reset_cursor: bool = False,
    reconcile_only_recent_days: Optional[int] = None,
    unblocked_ext_ids: Optional[set[str]] = None,
) -> Dict[str, Any]:
    d = today or date.today()
    today_str = d.strftime("%Y-%m-%d")
    cur_month = d.strftime("%Y-%m")
    started = utc_now_iso()

    inst_row = conn.execute("SELECT * FROM institutions WHERE id = ?", (institution_id,)).fetchone()
    if not inst_row:
        raise ValueError(f"Institution {institution_id} not found")
    inst = dict(inst_row)

    if inst["provider"] == "manual":
        return {"institution_id": institution_id, "status": "skipped", "reason": "manual institution"}

    # Check if existing accounts under this institution are eligible to sync today
    existing_accts = [
        dict(r)
        for r in conn.execute("SELECT * FROM accounts WHERE institution_id = ?", (institution_id,)).fetchall()
    ]
    if daily_only:
        has_daily = any(
            not a.get("is_closed") and (a.get("sync_cadence") or "").lower() == "daily"
            for a in existing_accts
        )
        if not has_daily:
            return {
                "institution_id": institution_id,
                "status": "skipped_cadence",
                "reason": "Skipped non-daily institution (monthly/manual accounts are excluded from Sync All to avoid 2FA prompts).",
            }
    elif existing_accts and not force_write and not reset_cursor:
        any_due = any(should_write_account_update(a, today=d) for a in existing_accts)
        if not any_due:
            return {
                "institution_id": institution_id,
                "status": "skipped_cadence",
                "reason": "No accounts due for sync today based on sync_cadence / sync_day.",
            }

    decrypted_token = decrypt_secret(inst["encrypted_credentials"])
    if not decrypted_token:
        conn.execute(
            "UPDATE institutions SET status = 'error', last_error = ? WHERE id = ?",
            ("Missing encrypted credentials", institution_id),
        )
        return {"institution_id": institution_id, "institution_name": inst.get("name"), "status": "error", "error": "Missing encrypted credentials"}

    sync_provider = provider or PlaidProvider()
    if not (inst.get("logo_base64") or "").strip() and isinstance(sync_provider, PlaidProvider):
        ensure_institution_logo(conn, institution_id, provider=sync_provider)
    active_external_account_ids = [
        str(a["external_account_id"]).strip()
        for a in existing_accts
        if not a.get("is_closed") and (a.get("external_account_id") or "").strip()
    ]
    effective_cursor = None if reset_cursor else inst.get("sync_cursor")
    if isinstance(sync_provider, PlaidProvider):
        res = sync_provider.sync_institution(
            decrypted_credential=decrypted_token,
            sync_cursor=effective_cursor,
            product_scope=inst.get("product_scope") or "transactions",
            expected_account_ids=active_external_account_ids or None,
            plaid_institution_id=inst.get("plaid_institution_id"),
        )
    else:
        res = sync_provider.sync_institution(
            decrypted_credential=decrypted_token,
            sync_cursor=effective_cursor,
            product_scope=inst.get("product_scope") or "transactions",
        )

    if res.status != "ok":
        err_code = getattr(res, "last_error_code", None)
        err_msg = getattr(res, "last_error_message", None) or res.error_message
        err_type = getattr(res, "last_error_type", None)
        err_reason = getattr(res, "last_error_reason", None)
        err_action = getattr(res, "last_suggested_action", None)
        res_inst_id = getattr(res, "plaid_institution_id", None)
        res_update_type = getattr(res, "plaid_update_type", None)
        inst_status_fetched = bool(getattr(res, "institution_status_fetched", False))
        inst_status_payload = getattr(res, "institution_status", None)
        if inst_status_fetched:
            inst_status_json = json.dumps(inst_status_payload) if inst_status_payload else None
        else:
            inst_status_json = inst.get("plaid_institution_status_json")
        conn.execute(
            """
            UPDATE institutions
            SET status = ?,
                last_error = ?,
                last_error_code = ?,
                last_error_message = ?,
                last_error_type = ?,
                last_error_reason = ?,
                last_suggested_action = ?,
                plaid_institution_id = COALESCE(plaid_institution_id, ?),
                plaid_update_type = COALESCE(?, plaid_update_type),
                plaid_institution_status_json = ?
            WHERE id = ?
            """,
            (
                res.status,
                res.error_message,
                err_code,
                err_msg,
                err_type,
                err_reason,
                err_action,
                res_inst_id,
                res_update_type,
                inst_status_json,
                institution_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO sync_logs (institution_id, started_at, finished_at, status, message)
            VALUES (?, ?, ?, ?, ?)
            """,
            (institution_id, started, utc_now_iso(), res.status, res.error_message),
        )
        return {
            "institution_id": institution_id,
            "institution_name": inst.get("name"),
            "status": res.status,
            "error": res.error_message,
            "last_error_code": err_code,
            "last_error_message": err_msg,
            "last_error_type": err_type,
            "last_error_reason": err_reason,
            "last_suggested_action": err_action,
        }

    # Persist accounts, balances, transactions, holdings, and cursor atomically
    acct_map: Dict[str, Dict[str, Any]] = {}
    balances_written = 0
    accounts_taken_over = 0
    claimed_manual_ids: set[int] = set()
    balance_changes: List[Dict[str, Any]] = []
    account_diagnostics: List[str] = []
    balance_updated_at = utc_now_iso()

    conn.execute("SAVEPOINT sync_inst_apply")
    try:
        for nacct in res.accounts:
            row = conn.execute(
                "SELECT * FROM accounts WHERE external_account_id = ?",
                (nacct.external_account_id,),
            ).fetchone()
            if not row:
                # Check if an unambiguous unlinked manual account should be taken over
                matched_manual = _find_unique_manual_takeover_match(conn, nacct, claimed_manual_ids)
                if matched_manual:
                    acct_id = int(matched_manual["id"])
                    claimed_manual_ids.add(acct_id)
                    old_manual_inst_id = matched_manual.get("institution_id")
                    next_cadence = (
                        _default_plaid_cadence(matched_manual.get("account_type"))
                        if (matched_manual.get("sync_cadence") or "manual") == "manual"
                        else matched_manual.get("sync_cadence")
                    )
                    next_mask = (matched_manual.get("mask") or "").strip() or nacct.mask
                    conn.execute(
                        """
                        UPDATE accounts
                        SET institution_id = ?,
                            external_account_id = ?,
                            official_name = ?,
                            mask = ?,
                            sync_cadence = ?
                        WHERE id = ?
                        """,
                        (
                            institution_id,
                            nacct.external_account_id,
                            nacct.official_name or matched_manual.get("official_name"),
                            next_mask,
                            next_cadence,
                            acct_id,
                        ),
                    )
                    _cleanup_orphan_manual_institution(conn, old_manual_inst_id)
                    acct_dict = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (acct_id,)).fetchone())
                    write_allowed = True
                    accounts_taken_over += 1
                else:
                    default_mode = "balance_only" if nacct.account_type in ("investment", "loan", "asset") else "transactions"
                    cur = conn.execute(
                        """
                        INSERT INTO accounts (
                            institution_id, external_account_id, name, official_name, mask,
                            account_type, tracking_mode, sync_cadence, sync_day
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            institution_id,
                            nacct.external_account_id,
                            nacct.name,
                            nacct.official_name,
                            nacct.mask,
                            nacct.account_type,
                            default_mode,
                            _default_plaid_cadence(nacct.account_type),
                        ),
                    )
                    acct_id = int(cur.lastrowid)
                    acct_dict = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (acct_id,)).fetchone())
                    write_allowed = True
            else:
                acct_dict = dict(row)
                acct_id = int(acct_dict["id"])
                if acct_dict.get("is_closed"):
                    write_allowed = False
                elif daily_only:
                    write_allowed = (acct_dict.get("sync_cadence") or "").lower() == "daily"
                else:
                    write_allowed = force_write or should_write_account_update(acct_dict, today=d)

            acct_map[nacct.external_account_id] = acct_dict

            prev_bal_row = conn.execute(
                """
                SELECT balance_date, current_balance, available_balance, credit_limit
                FROM account_balances
                WHERE account_id = ?
                ORDER BY balance_date DESC, id DESC
                LIMIT 1
                """,
                (acct_id,),
            ).fetchone()
            prev_date = str(prev_bal_row["balance_date"]) if prev_bal_row and prev_bal_row["balance_date"] else None
            prev_current = (
                float(prev_bal_row["current_balance"])
                if prev_bal_row and prev_bal_row["current_balance"] is not None
                else None
            )
            prev_avail = (
                float(prev_bal_row["available_balance"])
                if prev_bal_row and prev_bal_row["available_balance"] is not None
                else None
            )
            prev_limit = (
                float(prev_bal_row["credit_limit"])
                if prev_bal_row and prev_bal_row["credit_limit"] is not None
                else None
            )
            acct_label = (
                f"{acct_dict.get('name') or nacct.name}"
                f"{' (··' + str(acct_dict.get('mask') or nacct.mask) + ')' if (acct_dict.get('mask') or nacct.mask) else ''}"
            )
            future_warn = f" FUTURE_DATE_ROW({prev_date}>{today_str})" if (prev_date and prev_date > today_str) else ""

            if write_allowed:
                # Never overwrite an existing numeric balance with None.
                # For depository accounts with no prior current balance, fall back to available if current is None.
                acct_type_low = (acct_dict.get("account_type") or nacct.account_type or "").lower()
                resolved_current = nacct.current_balance
                if resolved_current is None:
                    if prev_current is not None:
                        resolved_current = prev_current
                    elif acct_type_low in ("checking", "savings") and nacct.available_balance is not None:
                        resolved_current = nacct.available_balance

                resolved_avail = (
                    nacct.available_balance if nacct.available_balance is not None else prev_avail
                )
                resolved_limit = (
                    nacct.credit_limit if nacct.credit_limit is not None else prev_limit
                )

                if resolved_current is not None:
                    conn.execute(
                        """
                        INSERT INTO account_balances (
                            account_id, balance_date, current_balance, available_balance, credit_limit,
                            source, balance_updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'sync', ?)
                        ON CONFLICT(account_id, balance_date) DO UPDATE SET
                            current_balance = COALESCE(excluded.current_balance, account_balances.current_balance),
                            available_balance = COALESCE(excluded.available_balance, account_balances.available_balance),
                            credit_limit = COALESCE(excluded.credit_limit, account_balances.credit_limit),
                            source = 'sync',
                            balance_updated_at = excluded.balance_updated_at
                        """,
                        (
                            acct_id,
                            today_str,
                            resolved_current,
                            resolved_avail,
                            resolved_limit,
                            balance_updated_at,
                        ),
                    )
                    conn.execute(
                        """
                        UPDATE accounts
                        SET last_written_month = ?, last_written_date = ?, balance_updated_at = ?
                        WHERE id = ?
                        """,
                        (cur_month, today_str, balance_updated_at, acct_id),
                    )
                    balances_written += 1
                    if resolved_current != prev_current or resolved_avail != prev_avail:
                        balance_changes.append(
                            {
                                "account_id": acct_id,
                                "account_name": acct_dict.get("name") or nacct.name,
                                "mask": acct_dict.get("mask") or nacct.mask,
                                "prev_current": prev_current,
                                "new_current": resolved_current,
                                "prev_available": prev_avail,
                                "new_available": resolved_avail,
                            }
                        )
                    account_diagnostics.append(
                        f"{acct_label}: plaid_cur={nacct.current_balance} plaid_avail={nacct.available_balance} "
                        f"-> saved_cur={resolved_current} on {today_str} (prev={prev_current} on {prev_date}){future_warn}"
                    )
                else:
                    account_diagnostics.append(
                        f"{acct_label}: plaid_cur=None plaid_avail=None -> SKIPPED(no_numeric_balance){future_warn}"
                    )
            else:
                account_diagnostics.append(
                    f"{acct_label}: plaid_cur={nacct.current_balance} plaid_avail={nacct.available_balance} "
                    f"-> SKIPPED(cadence={acct_dict.get('sync_cadence')}, closed={acct_dict.get('is_closed')}, "
                    f"daily_only={daily_only}, force={force_write}, prev={prev_current} on {prev_date}){future_warn}"
                )

        # Process transactions for accounts in 'transactions' tracking_mode
        rules = [
            dict(r)
            for r in conn.execute("SELECT * FROM rules WHERE enabled = 1 ORDER BY priority ASC, id ASC").fetchall()
        ]
        bills = [
            dict(b)
            for b in conn.execute("SELECT * FROM bills WHERE is_active = 1 ORDER BY sort_order ASC, id ASC").fetchall()
        ]
        cat_rows = conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()
        cat_lookup = [dict(r) for r in cat_rows]
        category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_lookup}
        open_accounts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.name, a.account_type, a.mask, COALESCE(i.name, '') AS institution_name
                FROM accounts a
                LEFT JOIN institutions i ON i.id = a.institution_id
                WHERE COALESCE(a.is_closed, 0) = 0
                """
            ).fetchall()
        ]
        learned_merchant_map = build_learned_merchant_map(conn)

        tx_added = 0
        tx_modified = 0
        tx_matched_existing = 0
        tx_skipped_cutoff = 0
        tx_skipped_deleted = 0
        tx_removed = 0
        stale_pending_pruned = 0
        seen_plaid_pending_ids: set[str] = set()
        resolved_pending_items: List[str] = []

        replay_min_insert_date: Optional[str] = (
            (d - timedelta(days=int(reconcile_only_recent_days))).strftime("%Y-%m-%d")
            if reconcile_only_recent_days is not None
            else None
        )

        acct_ids_for_matcher = [int(a["id"]) for a in acct_map.values()]
        for a in existing_accts:
            if int(a["id"]) not in acct_ids_for_matcher:
                acct_ids_for_matcher.append(int(a["id"]))
        matcher = TxMatcher(
            conn,
            account_ids=acct_ids_for_matcher,
            allowed_sources={"csv", "manual"},
            window_days=7,
        )

        for ntx in res.added + res.modified:
            acct_dict = acct_map.get(ntx.external_account_id)
            if not acct_dict:
                row = conn.execute(
                    "SELECT * FROM accounts WHERE external_account_id = ?",
                    (ntx.external_account_id,),
                ).fetchone()
                if row:
                    acct_dict = dict(row)
                    acct_map[ntx.external_account_id] = acct_dict
            if not acct_dict:
                continue
            # Plaid's /transactions/sync cursor is per-Item, so even in `daily_only` mode
            # we must process transactions for all open `transactions`-mode accounts on this Item
            # (cadence gates institution selection & balance writes, never dropping cursor events).
            if (
                acct_dict.get("is_closed")
                or acct_dict.get("tracking_mode") == "balance_only"
                or acct_dict.get("sync_cadence") == "manual"
            ):
                continue

            if ntx.is_pending and (ntx.external_tx_id or "").strip():
                seen_plaid_pending_ids.add(str(ntx.external_tx_id).strip())

            acct_id_int = int(acct_dict["id"])

            # Never recreate a transaction that the user deliberately deleted in Sol
            if is_deleted_provider_tx(conn, ntx.external_tx_id, ntx.pending_external_tx_id):
                tx_skipped_deleted += 1
                continue

            # Respect per-account Plaid sync start date cutoff (never re-import older history),
            # EXCEPT when `ntx` updates an already-known transaction or resolves an `is_pending = 1` row!
            cutoff = (acct_dict.get("sync_start_date") or "").strip()
            if cutoff and ntx.tx_date < cutoff:
                has_known_or_pending = (
                    _lookup_tx_by_ext_or_alias(conn, ntx.external_tx_id) is not None
                    or (
                        bool(ntx.pending_external_tx_id)
                        and _lookup_tx_by_ext_or_alias(conn, ntx.pending_external_tx_id) is not None
                    )
                    or (
                        not ntx.is_pending
                        and _find_smart_pending_match(
                            conn, acct_id_int, ntx, claimed_ids=matcher.claimed
                        )
                        is not None
                    )
                )
                if not has_known_or_pending:
                    tx_skipped_cutoff += 1
                    continue

            unblocked_hit = bool(
                unblocked_ext_ids
                and (
                    ntx.external_tx_id in unblocked_ext_ids
                    or (ntx.pending_external_tx_id and ntx.pending_external_tx_id in unblocked_ext_ids)
                )
            )
            suppress_old_insert = bool(
                replay_min_insert_date is not None
                and not unblocked_hit
                and ntx.tx_date < replay_min_insert_date
            )

            outcome = _upsert_synced_transaction(
                conn,
                account_id=acct_id_int,
                ntx=ntx,
                rules=rules,
                bills=bills,
                category_buckets=category_buckets,
                matcher=matcher,
                cat_lookup=cat_lookup,
                open_accounts=open_accounts,
                learned_merchant_map=learned_merchant_map,
                quiet_unchanged=reset_cursor,
                suppress_insert=suppress_old_insert,
                fallback_exact_amount_csv_match=reset_cursor and not unblocked_hit,
                resolved_pending_out=resolved_pending_items,
            )
            if outcome == "added":
                tx_added += 1
            elif outcome == "modified":
                tx_modified += 1
            elif outcome == "matched_existing":
                tx_matched_existing += 1

        for rem_ext_id in res.removed_external_tx_ids:
            row = conn.execute(
                """
                SELECT t.id, COALESCE(a.is_closed, 0) AS acct_is_closed, a.sync_cadence AS acct_cadence
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                WHERE t.external_tx_id = ?
                """,
                (rem_ext_id,),
            ).fetchone()
            if not row or row["acct_is_closed"]:
                continue
            # If this row was originally imported via CSV, keep the user's row and restore its CSV ID
            csv_alias = conn.execute(
                "SELECT alias FROM transaction_aliases WHERE transaction_id = ? AND (alias LIKE 'csv_%' OR alias LIKE 'csvid_%') LIMIT 1",
                (row["id"],),
            ).fetchone()
            if csv_alias:
                conn.execute("DELETE FROM transaction_aliases WHERE alias = ?", (csv_alias["alias"],))
                conn.execute("UPDATE transactions SET external_tx_id = ?, is_pending = 0 WHERE id = ?", (csv_alias["alias"], row["id"]))
            else:
                cur = conn.execute("DELETE FROM transactions WHERE id = ?", (row["id"],))
                tx_removed += cur.rowcount

        # On full cursor replay (Reconcile), prune Plaid-sourced `is_pending = 1` rows that vanished
        # from Plaid's active pending set (e.g. dropped authorization holds Plaid never emitted in `removed`).
        if (
            reset_cursor
            and (inst.get("product_scope") or "transactions") == "transactions"
            and (len(res.added) + len(res.modified)) > 0
        ):
            from .dedup_service import source_kind as _source_kind

            synced_acct_ids = [
                int(a["id"])
                for a in acct_map.values()
                if not a.get("is_closed")
                and a.get("tracking_mode") != "balance_only"
                and (a.get("sync_cadence") or "").lower() != "manual"
            ]
            if synced_acct_ids:
                placeholders = ",".join("?" for _ in synced_acct_ids)
                remaining_pending = conn.execute(
                    f"""
                    SELECT id, external_tx_id
                    FROM transactions
                    WHERE account_id IN ({placeholders})
                      AND is_pending = 1
                      AND COALESCE(is_split_parent, 0) = 0
                    """,
                    synced_acct_ids,
                ).fetchall()
                for prow in remaining_pending:
                    ext_id = (prow["external_tx_id"] or "").strip()
                    if not ext_id or _source_kind(ext_id) != "provider":
                        continue
                    if ext_id in seen_plaid_pending_ids:
                        continue
                    csv_alias = conn.execute(
                        "SELECT alias FROM transaction_aliases WHERE transaction_id = ? AND (alias LIKE 'csv_%' OR alias LIKE 'csvid_%') LIMIT 1",
                        (prow["id"],),
                    ).fetchone()
                    if csv_alias:
                        conn.execute("DELETE FROM transaction_aliases WHERE alias = ?", (csv_alias["alias"],))
                        conn.execute(
                            "UPDATE transactions SET external_tx_id = ?, is_pending = 0 WHERE id = ?",
                            (csv_alias["alias"], prow["id"]),
                        )
                        stale_pending_pruned += 1
                    else:
                        cur_del = conn.execute("DELETE FROM transactions WHERE id = ?", (prow["id"],))
                        if cur_del.rowcount:
                            tx_removed += cur_del.rowcount
                            stale_pending_pruned += cur_del.rowcount

        from .transfer_service import auto_link_transfers

        auto_link_transfers(conn, since_days=None if reset_cursor else 60)

        finished = utc_now_iso()

        holdings_written = 0
        if getattr(res, "holdings", None):
            holdings_by_acct_id: Dict[int, List[Any]] = {}
            for nh in res.holdings:
                acct_dict = acct_map.get(nh.external_account_id)
                if not acct_dict or acct_dict.get("is_closed"):
                    continue
                if daily_only and (acct_dict.get("sync_cadence") or "").lower() != "daily":
                    continue
                holdings_by_acct_id.setdefault(int(acct_dict["id"]), []).append(nh)
            for aid, h_list in holdings_by_acct_id.items():
                conn.execute("DELETE FROM investment_holdings WHERE account_id = ?", (aid,))
                for nh in h_list:
                    conn.execute(
                        """
                        INSERT INTO investment_holdings (
                            account_id, security_id, ticker_symbol, security_name, security_type,
                            quantity, institution_price, institution_value, cost_basis, iso_currency_code, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            aid,
                            nh.security_id,
                            nh.ticker_symbol,
                            nh.security_name,
                            nh.security_type,
                            nh.quantity,
                            nh.institution_price,
                            nh.institution_value,
                            nh.cost_basis,
                            nh.iso_currency_code,
                            finished,
                        ),
                    )
                    holdings_written += 1

        item_err_code = getattr(res, "last_error_code", None)
        item_err_msg = getattr(res, "last_error_message", None)
        item_err_type = getattr(res, "last_error_type", None)
        item_err_reason = getattr(res, "last_error_reason", None)
        item_suggested_action = getattr(res, "last_suggested_action", None)
        item_plaid_inst_id = getattr(res, "plaid_institution_id", None)
        item_update_type = getattr(res, "plaid_update_type", None)
        item_status_fetched = bool(getattr(res, "item_status_fetched", False))
        inst_status_fetched = bool(getattr(res, "institution_status_fetched", False))
        inst_status_payload = getattr(res, "institution_status", None)

        last_ok_dt = _parse_plaid_iso_utc(res.plaid_last_update_at)
        last_fail_dt = _parse_plaid_iso_utc(res.plaid_last_failed_at)
        fail_is_newer = last_fail_dt is not None and (last_ok_dt is None or last_fail_dt > last_ok_dt)
        is_stale = is_plaid_update_stale(
            last_ok_dt,
            datetime.now(timezone.utc),
            product_scope=inst.get("product_scope") or "transactions",
        )

        if inst_status_fetched:
            inst_status_json = json.dumps(inst_status_payload) if inst_status_payload else None
        elif item_status_fetched and item_err_code is None and not fail_is_newer and not is_stale:
            inst_status_json = None
        else:
            inst_status_json = inst.get("plaid_institution_status_json")

        next_inst_status = (
            "needs_reauth"
            if item_err_code in REAUTH_ERROR_CODES
            else "ok"
        )
        if item_status_fetched:
            conn.execute(
                """
                UPDATE institutions
                SET sync_cursor = ?,
                    status = ?,
                    last_error = ?,
                    last_error_code = ?,
                    last_error_message = ?,
                    last_error_type = ?,
                    last_error_reason = ?,
                    last_suggested_action = ?,
                    last_synced_at = ?,
                    plaid_institution_id = COALESCE(plaid_institution_id, ?),
                    plaid_update_type = ?,
                    plaid_last_update_at = ?,
                    plaid_last_failed_at = ?,
                    consent_expiration_time = ?,
                    plaid_institution_status_json = ?
                WHERE id = ?
                """,
                (
                    res.next_cursor,
                    next_inst_status,
                    item_err_msg if next_inst_status != "ok" else None,
                    item_err_code,
                    item_err_msg,
                    item_err_type,
                    item_err_reason,
                    item_suggested_action,
                    finished,
                    item_plaid_inst_id,
                    item_update_type,
                    res.plaid_last_update_at,
                    res.plaid_last_failed_at,
                    res.consent_expiration_time,
                    inst_status_json,
                    institution_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE institutions
                SET sync_cursor = ?,
                    status = ?,
                    last_error = ?,
                    last_error_code = ?,
                    last_error_message = ?,
                    last_error_type = ?,
                    last_error_reason = ?,
                    last_suggested_action = ?,
                    last_synced_at = ?,
                    plaid_institution_id = COALESCE(plaid_institution_id, ?),
                    plaid_update_type = COALESCE(?, plaid_update_type),
                    plaid_last_update_at = COALESCE(?, plaid_last_update_at),
                    plaid_last_failed_at = COALESCE(?, plaid_last_failed_at),
                    consent_expiration_time = COALESCE(?, consent_expiration_time),
                    plaid_institution_status_json = ?
                WHERE id = ?
                """,
                (
                    res.next_cursor,
                    next_inst_status,
                    item_err_msg if next_inst_status != "ok" else None,
                    item_err_code,
                    item_err_msg,
                    item_err_type,
                    item_err_reason,
                    item_suggested_action,
                    finished,
                    item_plaid_inst_id,
                    item_update_type,
                    res.plaid_last_update_at,
                    res.plaid_last_failed_at,
                    res.consent_expiration_time,
                    inst_status_json,
                    institution_id,
                ),
            )
        accounts_from_sync = int(getattr(res, "accounts_from_sync", 0) or 0)
        accounts_from_get = int(getattr(res, "accounts_from_get", 0) or 0)
        pending_resolved = len(resolved_pending_items)
        msg_parts = ["Reconciled cleanly" if reset_cursor else "Synced cleanly"]
        if accounts_from_sync or accounts_from_get:
            msg_parts.append(f"accts sync={accounts_from_sync}/get={accounts_from_get}")
        if pending_resolved:
            msg_parts.append(f"resolved {pending_resolved} pending")
        if stale_pending_pruned:
            msg_parts.append(f"pruned {stale_pending_pruned} vanished pending")
        if accounts_taken_over:
            msg_parts.append(f"linked {accounts_taken_over} manual account(s)")
        if tx_matched_existing:
            msg_parts.append(f"linked {tx_matched_existing} existing")
        if tx_skipped_cutoff:
            msg_parts.append(f"skipped {tx_skipped_cutoff} before cutoff")
        if tx_skipped_deleted:
            msg_parts.append(f"skipped {tx_skipped_deleted} deleted")
        if holdings_written:
            msg_parts.append(f"{holdings_written} holding(s)")
        if balance_changes:
            msg_parts.append(f"{len(balance_changes)} balance(s) updated")
        log_msg = " · ".join(msg_parts)

        conn.execute(
            """
            INSERT INTO sync_logs (
                institution_id, started_at, finished_at, status,
                tx_added, tx_modified, tx_removed, balances_written, message
            ) VALUES (?, ?, ?, 'ok', ?, ?, ?, ?, ?)
            """,
            (institution_id, started, finished, tx_added, tx_modified, tx_removed, balances_written, log_msg),
        )
        conn.execute("RELEASE SAVEPOINT sync_inst_apply")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sync_inst_apply")
        conn.execute("RELEASE SAVEPOINT sync_inst_apply")
        raise

    still_pending_rows = conn.execute(
        """
        SELECT t.tx_date, t.merchant_clean, t.amount, t.external_tx_id, a.name AS acct_name
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        WHERE a.institution_id = ?
          AND COALESCE(a.is_closed, 0) = 0
          AND t.is_pending = 1
          AND COALESCE(t.is_split_parent, 0) = 0
        ORDER BY t.tx_date DESC, t.id DESC
        LIMIT 12
        """,
        (institution_id,),
    ).fetchall()

    change_summaries = [
        (
            f"{c['account_name']}"
            f"{' (··' + str(c['mask']) + ')' if c.get('mask') else ''}: "
            f"current {c['prev_current']}->{c['new_current']}, "
            f"available {c['prev_available']}->{c['new_available']}"
        )
        for c in balance_changes
    ]
    inst_status_desc = "none"
    if isinstance(inst_status_payload, dict) and inst_status_payload:
        ps = inst_status_payload.get("product_status") or "?"
        sv = inst_status_payload.get("success")
        pct_s = f"({round(float(sv) * 100)}%)" if sv is not None else ""
        ri = inst_status_payload.get("refresh_interval") or "?"
        inst_status_desc = f"{ps}{pct_s}/{ri}"
    logger.info(
        "Sync complete for %s (id=%s%s): tx added=%d modified=%d removed=%d pending_resolved=%d stale_pending_pruned=%d still_pending=%d | "
        "accounts from_sync=%d from_get=%d written=%d | "
        "plaid_update_type=%s plaid_last_update_at=%s inst_status=%s | balance_changes=[%s]",
        inst.get("name"),
        institution_id,
        ", cursor_replay" if reset_cursor else "",
        tx_added,
        tx_modified,
        tx_removed,
        pending_resolved,
        stale_pending_pruned,
        len(still_pending_rows),
        accounts_from_sync,
        accounts_from_get,
        balances_written,
        item_update_type,
        res.plaid_last_update_at,
        inst_status_desc,
        "; ".join(change_summaries) if change_summaries else "none",
    )
    for diag in account_diagnostics:
        logger.info("  [%s] %s", inst.get("name"), diag)
    if resolved_pending_items:
        logger.info("  [%s] Resolved pending -> posted: %s", inst.get("name"), "; ".join(resolved_pending_items[:15]))
    if still_pending_rows:
        still_desc = [
            f"{r['tx_date']} {(r['merchant_clean'] or 'Tx')[:24]} {float(r['amount']):+.2f} ({r['acct_name']}, id={str(r['external_tx_id'] or '')[:10]})"
            for r in still_pending_rows
        ]
        logger.info("  [%s] Still pending in DB: %s", inst.get("name"), "; ".join(still_desc))

    return {
        "institution_id": institution_id,
        "status": "ok",
        "accounts_taken_over": accounts_taken_over,
        "tx_added": tx_added,
        "tx_modified": tx_modified,
        "tx_matched_existing": tx_matched_existing,
        "tx_skipped_cutoff": tx_skipped_cutoff,
        "tx_skipped_deleted": tx_skipped_deleted,
        "tx_removed": tx_removed,
        "pending_resolved": pending_resolved,
        "stale_pending_pruned": stale_pending_pruned,
        "balances_written": balances_written,
        "accounts_from_sync": accounts_from_sync,
        "accounts_from_get": accounts_from_get,
        "balance_changes": balance_changes,
        "balance_updated_at": balance_updated_at if balances_written else None,
        "holdings_written": holdings_written,
        "last_synced_at": finished,
        "plaid_update_type": item_update_type,
        "plaid_last_update_at": res.plaid_last_update_at,
        "plaid_last_failed_at": res.plaid_last_failed_at,
        "consent_expiration_time": res.consent_expiration_time,
        "last_error_code": item_err_code,
        "last_error_message": item_err_msg,
        "last_error_type": item_err_type,
        "last_error_reason": item_err_reason,
        "last_suggested_action": item_suggested_action,
    }


def sync_all_institutions(
    conn: sqlite3.Connection,
    provider: Optional[SyncProvider] = None,
    today: Optional[date] = None,
    force_write: bool = False,
    daily_only: bool = False,
) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id FROM institutions WHERE provider != 'manual' ORDER BY id ASC"
    ).fetchall()
    results = []
    for r in rows:
        inst_id = int(r["id"])
        started = utc_now_iso()
        try:
            res = sync_single_institution(
                conn,
                inst_id,
                provider=provider,
                today=today,
                force_write=force_write,
                daily_only=daily_only,
            )
            results.append(res)
        except Exception as exc:
            conn.rollback()
            logger.exception("Sync failed for institution %s: %s", inst_id, exc)
            try:
                record_institution_sync_exception(conn, inst_id, str(exc), started_at=started)
            except Exception:
                pass
            results.append({"institution_id": inst_id, "status": "error", "error": str(exc)})
    return results


def _parse_utc_iso(raw_ts: Optional[str]) -> Optional[datetime]:
    val = (raw_ts or "").strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _did_sync_change_data(results: List[Dict[str, Any]]) -> bool:
    return any(
        r.get("status") == "ok"
        and (
            r.get("tx_added")
            or r.get("tx_modified")
            or r.get("tx_removed")
            or r.get("balances_written")
        )
        for r in (results or [])
    )


def sync_due_daily_institutions(
    conn: sqlite3.Connection,
    interval_minutes: int,
    now_utc: Optional[datetime] = None,
    last_attempted: Optional[Dict[int, datetime]] = None,
    provider: Optional[SyncProvider] = None,
) -> List[Dict[str, Any]]:
    """
    Syncs each open Plaid institution that has at least one `daily` account
    individually whenever `interval_minutes` have elapsed since its own
    `last_synced_at` (or last attempt), so syncing one bank never delays others.
    """
    if interval_minutes <= 0:
        return []
    now = now_utc or datetime.now(timezone.utc)
    threshold = timedelta(minutes=interval_minutes)

    rows = conn.execute(
        """
        SELECT i.id, i.last_synced_at
        FROM institutions i
        WHERE i.provider = 'plaid'
          AND EXISTS (
              SELECT 1 FROM accounts a
              WHERE a.institution_id = i.id
                AND COALESCE(a.is_closed, 0) = 0
                AND lower(COALESCE(a.sync_cadence, 'daily')) = 'daily'
          )
        ORDER BY i.id ASC
        """
    ).fetchall()

    results: List[Dict[str, Any]] = []
    for r in rows:
        inst_id = int(r["id"])
        last_dt = _parse_utc_iso(r["last_synced_at"])
        attempted_dt = last_attempted.get(inst_id) if last_attempted is not None else None
        if last_dt is not None and attempted_dt is not None:
            ref_dt: Optional[datetime] = max(last_dt, attempted_dt)
        else:
            ref_dt = last_dt or attempted_dt

        if ref_dt is not None and (now - ref_dt) < threshold:
            continue

        if last_attempted is not None:
            last_attempted[inst_id] = now

        started = utc_now_iso()
        try:
            res = sync_single_institution(
                conn,
                inst_id,
                provider=provider,
                force_write=False,
                daily_only=True,
            )
            results.append(res)
        except Exception as exc:
            conn.rollback()
            logger.exception("Hourly daily sync failed for institution %s: %s", inst_id, exc)
            try:
                record_institution_sync_exception(conn, inst_id, str(exc), started_at=started)
            except Exception:
                pass
            results.append({"institution_id": inst_id, "status": "error", "error": str(exc)})
    return results


async def nightly_sync_scheduler_loop(
    stop_event: asyncio.Event,
    on_data_changed: Optional[Callable[[], None]] = None,
) -> None:
    """
    Lightweight background asyncio loop running inside the FastAPI process.
    - Runs periodic `daily_only=True` Plaid syncs per institution every
      `daily_sync_interval_minutes` (default 60m) without touching monthly/manual 2FA items.
    - Triggers full `sync_all_institutions`, Zillow, and (when connected) the daily
      Google Drive rolling backup once per day at `SYNC_HOUR:SYNC_MINUTE` (default 03:17).
    """
    from .gdrive_service import is_connected as gdrive_is_connected
    from .gdrive_service import run_google_drive_backup
    from .zillow_service import sync_all_zillow_accounts

    last_sync_date: Optional[str] = None
    last_zillow_date: Optional[str] = None
    last_backup_date: Optional[str] = None
    last_attempted: Dict[int, datetime] = {}

    def _run_plaid_sync(daily_only: bool) -> List[Dict[str, Any]]:
        with get_db() as conn:
            inst_ids = [
                int(r["id"])
                for r in conn.execute(
                    "SELECT id FROM institutions WHERE provider != 'manual' ORDER BY id ASC"
                ).fetchall()
            ]
        results: List[Dict[str, Any]] = []
        for inst_id in inst_ids:
            started = utc_now_iso()
            try:
                with get_db() as conn:
                    results.append(
                        sync_single_institution(conn, inst_id, force_write=False, daily_only=daily_only)
                    )
            except Exception as exc:
                logger.exception("Scheduled Plaid sync failed for institution %s: %s", inst_id, exc)
                try:
                    with get_db() as err_conn:
                        record_institution_sync_exception(err_conn, inst_id, str(exc), started_at=started)
                except Exception:
                    pass
                results.append({"institution_id": inst_id, "status": "error", "error": str(exc)})
        return results

    def _run_due_daily_sync(interval_minutes: int, now_utc: datetime) -> List[Dict[str, Any]]:
        if interval_minutes <= 0:
            return []
        threshold = timedelta(minutes=interval_minutes)
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT i.id, i.last_synced_at
                FROM institutions i
                WHERE i.provider = 'plaid'
                  AND EXISTS (
                      SELECT 1 FROM accounts a
                      WHERE a.institution_id = i.id
                        AND COALESCE(a.is_closed, 0) = 0
                        AND lower(COALESCE(a.sync_cadence, 'daily')) = 'daily'
                  )
                ORDER BY i.id ASC
                """
            ).fetchall()
            due_ids: List[int] = []
            for r in rows:
                inst_id = int(r["id"])
                last_dt = _parse_utc_iso(r["last_synced_at"])
                attempted_dt = last_attempted.get(inst_id)
                ref_dt = max(last_dt, attempted_dt) if (last_dt and attempted_dt) else (last_dt or attempted_dt)
                if ref_dt is None or (now_utc - ref_dt) >= threshold:
                    due_ids.append(inst_id)

        results: List[Dict[str, Any]] = []
        for inst_id in due_ids:
            last_attempted[inst_id] = now_utc
            started = utc_now_iso()
            try:
                with get_db() as conn:
                    results.append(
                        sync_single_institution(conn, inst_id, force_write=False, daily_only=True)
                    )
            except Exception as exc:
                logger.exception("Hourly daily sync failed for institution %s: %s", inst_id, exc)
                try:
                    with get_db() as err_conn:
                        record_institution_sync_exception(err_conn, inst_id, str(exc), started_at=started)
                except Exception:
                    pass
                results.append({"institution_id": inst_id, "status": "error", "error": str(exc)})
        return results

    while not stop_event.is_set():
        try:
            settings = get_settings()
            now = datetime.now()
            today_str = now.strftime("%Y-%m-%d")
            is_scheduled_window = now.hour == settings.sync_hour and now.minute >= settings.sync_minute

            if is_scheduled_window and settings.sync_enabled and last_sync_date != today_str:
                last_sync_date = today_str
                logger.info("Starting scheduled nightly Plaid sync for %s", today_str)
                sres = await asyncio.to_thread(_run_plaid_sync, False)
                now_done = datetime.now(timezone.utc)
                for r in sres:
                    if r.get("institution_id") is not None:
                        last_attempted[int(r["institution_id"])] = now_done
                if _did_sync_change_data(sres) and on_data_changed is not None:
                    try:
                        on_data_changed()
                    except Exception:
                        pass

            now_utc = datetime.now(timezone.utc)
            interval_min = int(getattr(settings, "daily_sync_interval_minutes", 60) or 0)
            if settings.sync_enabled and interval_min > 0:
                try:
                    dres = await asyncio.to_thread(_run_due_daily_sync, interval_min, now_utc)
                    if dres:
                        logger.info("Periodic daily Plaid sync checked %d due institution(s)", len(dres))
                    if _did_sync_change_data(dres) and on_data_changed is not None:
                        try:
                            on_data_changed()
                        except Exception:
                            pass
                except Exception as dexc:
                    logger.exception("Periodic daily Plaid sync error: %s", dexc)

            if is_scheduled_window and settings.rapidapi_key and last_zillow_date != today_str:
                last_zillow_date = today_str

                def _run_zillow_sync() -> List[Dict[str, Any]]:
                    with get_db() as conn:
                        return sync_all_zillow_accounts(conn, settings=settings, force=False)

                try:
                    zres = await asyncio.to_thread(_run_zillow_sync)
                    if zres:
                        logger.info("Scheduled Zillow sync checked %d properties: %s", len(zres), zres)
                except Exception as zexc:
                    logger.exception("Scheduled Zillow sync error: %s", zexc)

            if (
                is_scheduled_window
                and settings.drive_backup_enabled
                and last_backup_date != today_str
                and gdrive_is_connected(settings)
            ):
                last_backup_date = today_str
                logger.info("Starting scheduled nightly Google Drive backup for %s", today_str)
                try:
                    res = await asyncio.to_thread(run_google_drive_backup, settings, today_str)
                    logger.info(
                        "Nightly Google Drive backup complete for %s (%d files, pruned %s)",
                        today_str,
                        len(res.get("uploaded") or []),
                        res.get("pruned_dates") or [],
                    )
                except Exception as bexc:
                    logger.exception("Nightly Google Drive backup error: %s", bexc)
        except Exception as exc:
            logger.exception("Nightly sync scheduler error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=45.0)
        except asyncio.TimeoutError:
            continue
