import asyncio
import logging
import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from .config import get_settings
from .crypto import decrypt_secret, encrypt_secret
from .db import get_db
from .providers.base import NormalizedTransaction, SyncProvider
from .providers.plaid_provider import PlaidProvider
from .rules import evaluate_transaction_enrichment

logger = logging.getLogger("sol.sync")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def should_write_account_update(account: Dict[str, Any], today: Optional[date] = None) -> bool:
    """
    Determines whether an account should write a synced update on `today`.
    Monthly catch-up rule (Spec Section 4):
      For sync_cadence == 'monthly', write whenever today.day >= sync_day
      AND last_written_month != current_month ('YYYY-MM') so a temporary hiccup
      on the 1st automatically catches up on the 2nd!
    """
    d = today or date.today()
    cadence = (account.get("sync_cadence") or "daily").lower()
    if cadence == "manual":
        return False
    if cadence == "daily":
        return True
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
    cap = settings.plaid_trial_item_cap
    return {
        "used_items": used,
        "trial_cap": cap,
        "remaining_slots": max(0, cap - used),
        "at_or_near_cap": used >= max(1, cap - 2),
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
    Blocks accidental duplicate links to protect the 10-Item Lifetime Trial cap!
    """
    if not force_duplicate:
        dup = check_duplicate_plaid_institution(
            conn,
            plaid_institution_id=plaid_institution_id,
            institution_name=institution_name,
            product_scope=product_scope,
        )
        if dup:
            raise ValueError(
                f"'{institution_name}' ({product_scope}) is already linked (Institution #{dup['id']}). "
                "Use Update Mode to re-authenticate instead of creating a duplicate Item — "
                "duplicate Items permanently consume a Plaid Trial slot!"
            )

    slot_info = get_plaid_trial_slot_status(conn)
    if slot_info["used_items"] >= slot_info["trial_cap"] and not force_duplicate:
        raise ValueError(
            f"Plaid Trial Item cap reached ({slot_info['used_items']}/{slot_info['trial_cap']} Items). "
            "Pass force_duplicate=true only if your Plaid account is on Pay-As-You-Go."
        )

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
    sync_summary = sync_single_institution(conn, inst_id, provider=plaid, force_write=True)
    return {"institution_id": inst_id, "item_id": exchanged["item_id"], "initial_sync": sync_summary}


def _upsert_synced_transaction(
    conn: sqlite3.Connection,
    account_id: int,
    ntx: NormalizedTransaction,
    rules: List[Dict[str, Any]],
    bills: List[Dict[str, Any]],
    category_buckets: Dict[int, str],
) -> str:
    """
    Inserts or updates a provider transaction, preserving user edits when pending transactions post.
    Returns 'added' | 'modified' | 'unchanged'.
    """
    inherited: Dict[str, Any] = {}
    if ntx.pending_external_tx_id:
        pending_row = conn.execute(
            "SELECT * FROM transactions WHERE external_tx_id = ?",
            (ntx.pending_external_tx_id,),
        ).fetchone()
        if pending_row:
            inherited = {
                "merchant_clean": pending_row["merchant_clean"],
                "category_id": pending_row["category_id"],
                "is_bill": pending_row["is_bill"],
                "bill_id": pending_row["bill_id"],
                "is_transfer": pending_row["is_transfer"],
                "is_hidden": pending_row["is_hidden"],
                "notes": pending_row["notes"],
            }
            conn.execute("DELETE FROM transactions WHERE id = ?", (pending_row["id"],))

    existing = conn.execute(
        "SELECT * FROM transactions WHERE external_tx_id = ?",
        (ntx.external_tx_id,),
    ).fetchone()

    if existing:
        # Update date, amount, pending flag, raw_payload without clobbering user category/notes edits
        conn.execute(
            """
            UPDATE transactions
            SET tx_date = ?,
                amount = ?,
                is_pending = ?,
                merchant_raw = ?,
                raw_payload = ?
            WHERE id = ?
            """,
            (
                ntx.tx_date,
                ntx.amount,
                1 if ntx.is_pending else 0,
                ntx.merchant_raw,
                ntx.raw_payload,
                existing["id"],
            ),
        )
        return "modified"

    candidate = {
        "account_id": account_id,
        "external_tx_id": ntx.external_tx_id,
        "pending_external_tx_id": ntx.pending_external_tx_id,
        "tx_date": ntx.tx_date,
        "amount": ntx.amount,
        "merchant_raw": ntx.merchant_raw,
        "merchant_clean": inherited.get("merchant_clean") or ntx.merchant_clean or ntx.merchant_raw,
        "category_id": inherited.get("category_id"),
        "is_bill": inherited.get("is_bill", 0),
        "bill_id": inherited.get("bill_id"),
        "is_transfer": inherited.get("is_transfer", 0),
        "is_hidden": inherited.get("is_hidden", 0),
        "notes": inherited.get("notes") or "",
    }

    if not inherited.get("category_id") and not inherited.get("bill_id"):
        enriched = evaluate_transaction_enrichment(
            conn,
            candidate,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
        )
        candidate.update(
            {
                "merchant_clean": enriched["merchant_clean"],
                "category_id": enriched["category_id"],
                "is_bill": enriched["is_bill"],
                "bill_id": enriched["bill_id"],
                "is_transfer": enriched["is_transfer"],
                "is_hidden": enriched["is_hidden"],
            }
        )

    conn.execute(
        """
        INSERT INTO transactions (
            account_id, external_tx_id, pending_external_tx_id, tx_date, amount,
            merchant_raw, merchant_clean, category_id,
            is_bill, bill_id, is_pending, is_transfer, is_hidden,
            notes, raw_payload
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            candidate["is_transfer"],
            candidate["is_hidden"],
            candidate["notes"],
            ntx.raw_payload,
        ),
    )
    return "added"


def sync_single_institution(
    conn: sqlite3.Connection,
    institution_id: int,
    provider: Optional[SyncProvider] = None,
    today: Optional[date] = None,
    force_write: bool = False,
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
    if existing_accts and not force_write:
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
        return {"institution_id": institution_id, "status": "error", "error": "Missing encrypted credentials"}

    sync_provider = provider or PlaidProvider()
    res = sync_provider.sync_institution(
        decrypted_credential=decrypted_token,
        sync_cursor=inst.get("sync_cursor"),
        product_scope=inst.get("product_scope") or "transactions",
    )

    if res.status != "ok":
        conn.execute(
            "UPDATE institutions SET status = ?, last_error = ? WHERE id = ?",
            (res.status, res.error_message, institution_id),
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
            "status": res.status,
            "error": res.error_message,
        }

    # Ensure accounts exist & record balance snapshots per cadence rules
    acct_map: Dict[str, Dict[str, Any]] = {}
    balances_written = 0

    for nacct in res.accounts:
        row = conn.execute(
            "SELECT * FROM accounts WHERE external_account_id = ?",
            (nacct.external_account_id,),
        ).fetchone()
        if not row:
            default_mode = "balance_only" if nacct.account_type in ("investment", "loan", "asset") else "transactions"
            cur = conn.execute(
                """
                INSERT INTO accounts (
                    institution_id, external_account_id, name, official_name, mask,
                    account_type, tracking_mode, sync_cadence, sync_day
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'daily', 1)
                """,
                (
                    institution_id,
                    nacct.external_account_id,
                    nacct.name,
                    nacct.official_name,
                    nacct.mask,
                    nacct.account_type,
                    default_mode,
                ),
            )
            acct_id = int(cur.lastrowid)
            acct_dict = dict(conn.execute("SELECT * FROM accounts WHERE id = ?", (acct_id,)).fetchone())
            write_allowed = True
        else:
            acct_dict = dict(row)
            acct_id = int(acct_dict["id"])
            write_allowed = force_write or should_write_account_update(acct_dict, today=d)

        acct_map[nacct.external_account_id] = acct_dict

        if write_allowed:
            conn.execute(
                """
                INSERT INTO account_balances (
                    account_id, balance_date, current_balance, available_balance, credit_limit, source
                ) VALUES (?, ?, ?, ?, ?, 'sync')
                ON CONFLICT(account_id, balance_date) DO UPDATE SET
                    current_balance = excluded.current_balance,
                    available_balance = excluded.available_balance,
                    credit_limit = excluded.credit_limit,
                    source = 'sync'
                """,
                (
                    acct_id,
                    today_str,
                    nacct.current_balance,
                    nacct.available_balance,
                    nacct.credit_limit,
                ),
            )
            conn.execute(
                "UPDATE accounts SET last_written_month = ? WHERE id = ?",
                (cur_month, acct_id),
            )
            balances_written += 1

    # Process transactions for accounts in 'transactions' tracking_mode
    rules = [
        dict(r)
        for r in conn.execute("SELECT * FROM rules WHERE enabled = 1 ORDER BY priority ASC, id ASC").fetchall()
    ]
    bills = [
        dict(b)
        for b in conn.execute("SELECT * FROM bills WHERE is_active = 1 ORDER BY sort_order ASC, id ASC").fetchall()
    ]
    cat_rows = conn.execute("SELECT id, budget_bucket FROM categories").fetchall()
    category_buckets = {int(r["id"]): r["budget_bucket"] for r in cat_rows}

    tx_added = 0
    tx_modified = 0
    tx_removed = 0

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
        if acct_dict.get("tracking_mode") == "balance_only" or acct_dict.get("sync_cadence") == "manual":
            continue

        outcome = _upsert_synced_transaction(
            conn,
            account_id=int(acct_dict["id"]),
            ntx=ntx,
            rules=rules,
            bills=bills,
            category_buckets=category_buckets,
        )
        if outcome == "added":
            tx_added += 1
        elif outcome == "modified":
            tx_modified += 1

    for rem_ext_id in res.removed_external_tx_ids:
        cur = conn.execute("DELETE FROM transactions WHERE external_tx_id = ?", (rem_ext_id,))
        tx_removed += cur.rowcount

    from .transfer_service import auto_link_transfers

    auto_link_transfers(conn)

    finished = utc_now_iso()
    conn.execute(
        """
        UPDATE institutions
        SET sync_cursor = ?,
            status = 'ok',
            last_error = NULL,
            last_synced_at = ?
        WHERE id = ?
        """,
        (res.next_cursor, finished, institution_id),
    )
    conn.execute(
        """
        INSERT INTO sync_logs (
            institution_id, started_at, finished_at, status,
            tx_added, tx_modified, tx_removed, balances_written, message
        ) VALUES (?, ?, ?, 'ok', ?, ?, ?, ?, 'Synced cleanly')
        """,
        (institution_id, started, finished, tx_added, tx_modified, tx_removed, balances_written),
    )

    return {
        "institution_id": institution_id,
        "status": "ok",
        "tx_added": tx_added,
        "tx_modified": tx_modified,
        "tx_removed": tx_removed,
        "balances_written": balances_written,
        "last_synced_at": finished,
    }


def sync_all_institutions(
    conn: sqlite3.Connection,
    provider: Optional[SyncProvider] = None,
    today: Optional[date] = None,
    force_write: bool = False,
) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id FROM institutions WHERE provider != 'manual' ORDER BY id ASC"
    ).fetchall()
    results = []
    for r in rows:
        results.append(
            sync_single_institution(
                conn,
                int(r["id"]),
                provider=provider,
                today=today,
                force_write=force_write,
            )
        )
    return results


async def nightly_sync_scheduler_loop(stop_event: asyncio.Event) -> None:
    """
    Lightweight background asyncio loop running inside the FastAPI process.
    Triggers `sync_all_institutions` once per day at `SYNC_HOUR:SYNC_MINUTE` (default 03:17).
    """
    last_run_date: Optional[str] = None
    while not stop_event.is_set():
        try:
            settings = get_settings()
            if settings.sync_enabled:
                now = datetime.now()
                today_str = now.strftime("%Y-%m-%d")
                if (
                    last_run_date != today_str
                    and now.hour == settings.sync_hour
                    and now.minute >= settings.sync_minute
                ):
                    last_run_date = today_str
                    logger.info("Starting scheduled nightly sync for %s", today_str)
                    with get_db() as conn:
                        sync_all_institutions(conn, force_write=False)
        except Exception as exc:
            logger.exception("Nightly sync scheduler error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=45.0)
        except asyncio.TimeoutError:
            continue
