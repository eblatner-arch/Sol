import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional


def _days_between(d1: str, d2: str) -> int:
    try:
        dt1 = datetime.strptime(d1[:10], "%Y-%m-%d")
        dt2 = datetime.strptime(d2[:10], "%Y-%m-%d")
        return abs((dt1 - dt2).days)
    except Exception:
        return 999


def get_default_transfer_category_id(conn: sqlite3.Connection) -> Optional[int]:
    """
    Returns the household's default Transfer category ID, preferring exact 'Transfer',
    then any category with budget_bucket = 'transfer' or group_name containing 'transfer'.
    """
    row = conn.execute(
        """
        SELECT id
        FROM categories
        WHERE lower(trim(name)) = 'transfer'
           OR lower(COALESCE(budget_bucket, '')) = 'transfer'
           OR lower(COALESCE(group_name, '')) LIKE '%transfer%'
        ORDER BY
            CASE
                WHEN lower(trim(name)) = 'transfer' THEN 0
                WHEN lower(COALESCE(budget_bucket, '')) = 'transfer' AND lower(trim(name)) NOT LIKE '%credit card%' THEN 1
                WHEN lower(COALESCE(budget_bucket, '')) = 'transfer' THEN 2
                ELSE 3
            END,
            sort_order ASC,
            id ASC
        LIMIT 1
        """
    ).fetchone()
    return int(row["id"]) if row else None


def _apply_default_transfer_category(
    conn: sqlite3.Connection,
    tx_ids: List[int],
    respect_reviewed: bool = True,
) -> Optional[int]:
    """
    Defaults `category_id` on linked transfer transactions to the Transfer category whenever
    a transaction is uncategorized or currently assigned a non-transfer category (e.g. Other Income).
    Preserves any category that is already in the transfer bucket (e.g. Credit Card Payment),
    and when `respect_reviewed=True` never overwrites an existing category on a reviewed row.
    """
    if not tx_ids:
        return None
    transfer_cat_id = get_default_transfer_category_id(conn)
    if transfer_cat_id is None:
        return None

    placeholders = ",".join("?" for _ in tx_ids)
    rows = conn.execute(
        f"""
        SELECT t.id, t.category_id, COALESCE(t.is_reviewed, 0) AS is_reviewed, c.budget_bucket
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.id IN ({placeholders})
        """,
        [int(tid) for tid in tx_ids],
    ).fetchall()

    for r in rows:
        if respect_reviewed and int(r["is_reviewed"] or 0) == 1 and r["category_id"] is not None:
            continue
        is_already_transfer_cat = (
            r["category_id"] is not None
            and (r["budget_bucket"] or "").lower() == "transfer"
        )
        if not is_already_transfer_cat:
            conn.execute(
                "UPDATE transactions SET category_id = ? WHERE id = ?",
                (transfer_cat_id, int(r["id"])),
            )
    return transfer_cat_id


def normalize_linked_transfer_categories(conn: sqlite3.Connection) -> int:
    """
    Backfills any already-linked transfer pairs whose category is missing or non-transfer
    so both sides default cleanly to the Transfer category.
    """
    transfer_cat_id = get_default_transfer_category_id(conn)
    if transfer_cat_id is None:
        return 0
    rows = conn.execute(
        """
        SELECT t.id
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.transfer_peer_tx_id IS NOT NULL
          AND COALESCE(t.is_transfer, 0) = 1
          AND (t.category_id IS NULL OR lower(COALESCE(c.budget_bucket, '')) != 'transfer')
        """
    ).fetchall()
    if not rows:
        return 0
    ids = [int(r["id"]) for r in rows]
    _apply_default_transfer_category(conn, ids)
    return len(ids)


def auto_link_transfers(
    conn: sqlite3.Connection,
    max_day_gap: int = 5,
    since_days: Optional[int] = None,
) -> Dict[str, int]:
    """
    Automatically detects and links matching opposite-sign transfer pairs across distinct accounts
    (e.g., -$1,350.00 from Joint Checking and +$1,350.00 on Sapphire Credit Card within 5 days).
    Defaults both linked transactions' category to Transfer (preserving reviewed categories),
    and respects `transfer_unlinked = 1` so manually unlinked pairs are never re-linked automatically.
    Pass `since_days` (e.g. 60) on routine syncs to bound the scan window.
    """
    from datetime import date as _date, timedelta as _timedelta

    date_clause = ""
    params: List[Any] = []
    if since_days is not None and since_days > 0:
        cutoff_iso = (_date.today() - _timedelta(days=int(since_days))).isoformat()
        date_clause = "AND t.tx_date >= ?"
        params.append(cutoff_iso)

    candidates = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT t.id, t.account_id, a.account_type, a.name AS account_name, a.mask AS account_mask,
                   COALESCE(i.name, '') AS institution_name,
                   t.tx_date, t.amount, t.merchant_raw, t.merchant_clean,
                   t.is_transfer, t.transfer_account_id, t.is_bill, t.bill_id,
                   b.transfer_account_id AS bill_transfer_account_id,
                   t.transfer_peer_tx_id, COALESCE(t.transfer_unlinked, 0) AS unlinked
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN institutions i ON i.id = a.institution_id
            LEFT JOIN bills b ON b.id = t.bill_id
            WHERE COALESCE(t.is_split_parent, 0) = 0
              AND t.is_hidden = 0
              AND t.transfer_peer_tx_id IS NULL
              AND COALESCE(t.transfer_unlinked, 0) = 0
              AND (
                  (COALESCE(t.is_bill, 0) = 0 AND t.bill_id IS NULL)
                  OR (t.amount < 0 AND (COALESCE(t.is_transfer, 0) = 1 OR b.transfer_account_id IS NOT NULL))
              )
              AND t.amount != 0
              {date_clause}
            ORDER BY t.tx_date DESC, t.id DESC
            """,
            params,
        ).fetchall()
    ]

    outflows = [t for t in candidates if float(t["amount"]) < 0]
    inflows_by_amt: Dict[float, List[Dict[str, Any]]] = {}
    for t in candidates:
        if float(t["amount"]) > 0:
            key = round(abs(float(t["amount"])), 2)
            inflows_by_amt.setdefault(key, []).append(t)

    used_ids = set()
    linked_pairs = 0

    transfer_keywords = (
        "payment", "autopay", "pymt", "transfer", "xfer", "online banking transfer",
        "thank you", "ach pmt", "crd autopay", "zelle", "epayment", "venmo cashout",
        "online banking", "ach transfer", "internal", "savings", "checking",
    )

    for out_tx in outflows:
        if out_tx["id"] in used_ids:
            continue
        target_abs = round(abs(float(out_tx["amount"])), 2)
        preferred_acct = out_tx.get("transfer_account_id") or out_tx.get("bill_transfer_account_id")

        best_match = None
        best_score = 999

        for in_tx in inflows_by_amt.get(target_abs, []):
            if in_tx["id"] in used_ids:
                continue
            if int(in_tx["account_id"]) == int(out_tx["account_id"]):
                continue
            if preferred_acct is not None and int(in_tx["account_id"]) != int(preferred_acct):
                continue

            gap = _days_between(out_tx["tx_date"], in_tx["tx_date"])
            if gap > max_day_gap:
                continue

            combined_text = (
                f"{out_tx['merchant_raw'] or ''} {out_tx['merchant_clean'] or ''} "
                f"{in_tx['merchant_raw'] or ''} {in_tx['merchant_clean'] or ''}"
            ).lower()
            # Require a transfer keyword, explicit transfer flag/target, peer bank mention,
            # or depository -> investment/loan (do not blindly link checking -> credit without a hint,
            # since a $100 debit purchase + $100 credit-card refund would false-link as a transfer).
            cross_acct_transfer_shape = (
                out_tx["account_type"] in ("checking", "savings")
                and in_tx["account_type"] in ("investment", "loan")
                and target_abs >= 25.0
            )
            in_inst = (in_tx.get("institution_name") or "").strip().lower()
            out_inst = (out_tx.get("institution_name") or "").strip().lower()
            mentions_peer_bank = (
                (len(in_inst) >= 4 and in_inst in combined_text)
                or (len(out_inst) >= 4 and out_inst in combined_text)
            )
            has_hint = (
                bool(out_tx["is_transfer"])
                or bool(in_tx["is_transfer"])
                or preferred_acct is not None
                or any(kw in combined_text for kw in transfer_keywords)
                or cross_acct_transfer_shape
                or mentions_peer_bank
            )
            if not has_hint:
                continue

            if gap < best_score:
                best_score = gap
                best_match = in_tx

        if best_match is not None:
            oid = int(out_tx["id"])
            iid = int(best_match["id"])
            used_ids.add(oid)
            used_ids.add(iid)
            conn.execute(
                "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ? WHERE id = ?",
                (iid, int(best_match["account_id"]), oid),
            )
            conn.execute(
                "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ? WHERE id = ?",
                (oid, int(out_tx["account_id"]), iid),
            )
            _apply_default_transfer_category(conn, [oid, iid])
            linked_pairs += 1

    # Also ensure any already-linked pairs missing a transfer category or transfer_account_id default cleanly
    norm_cats = normalize_linked_transfer_categories(conn)
    backfilled = backfill_linked_transfer_accounts(conn)

    return {"linked_pairs": linked_pairs, "normalized_categories": norm_cats, "backfilled_rows": backfilled}


def backfill_linked_transfer_accounts(conn: sqlite3.Connection) -> int:
    """
    Ensures every already-linked transfer transaction has `transfer_account_id` set
    to its peer's `account_id` so it displays as `Transfer - <Peer Account>`.
    """
    rows = conn.execute(
        """
        SELECT t.id, peer.account_id AS peer_account_id
        FROM transactions t
        JOIN transactions peer ON peer.id = t.transfer_peer_tx_id
        WHERE t.transfer_peer_tx_id IS NOT NULL
          AND (t.transfer_account_id IS NULL OR t.transfer_account_id != peer.account_id)
        """
    ).fetchall()
    for r in rows:
        conn.execute(
            "UPDATE transactions SET transfer_account_id = ?, is_transfer = 1 WHERE id = ?",
            (int(r["peer_account_id"]), int(r["id"])),
        )
    return len(rows)


def sync_all_linked_transfers(conn: sqlite3.Connection) -> Dict[str, int]:
    """
    One-click Maintenance action (Settings): runs auto-linking, normalizes categories
    to Transfer, and backfills `transfer_account_id` on all already-linked transfer pairs.
    """
    res = auto_link_transfers(conn)
    norm_cats = int(res.get("normalized_categories", 0)) + normalize_linked_transfer_categories(conn)
    backfilled = int(res.get("backfilled_rows", 0)) + backfill_linked_transfer_accounts(conn)
    return {
        "linked_pairs": int(res.get("linked_pairs", 0)),
        "normalized_categories": norm_cats,
        "backfilled_rows": backfilled,
    }


def apply_transfer_to_account(
    conn: sqlite3.Connection,
    tx_id: int,
    target_account_id: int,
    max_day_gap: int = 5,
) -> Dict[str, Any]:
    """
    Simplifi-style Linked Transfer by Target Account:
    1. Marks `tx_id` as `Transfer - <Target Account>` (`transfer_account_id = target_account_id`, `is_transfer = 1`).
    2. Looks for an existing unlinked opposite-sign transaction in `target_account_id` (±max_day_gap days, exact amount).
       - If found: links both sides mutually (`Transfer - <Peer Account>`).
       - If not found: creates a manual counterpart transaction (`manual_xfer_*`) in `target_account_id`
         so future Plaid syncs automatically attach to it without duplicating!
    """
    import time as _time

    tx = conn.execute(
        """
        SELECT t.*, a.name AS account_name
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        WHERE t.id = ?
        """,
        (tx_id,),
    ).fetchone()
    if not tx:
        raise ValueError("Transaction not found.")

    src_acct_id = int(tx["account_id"])
    tgt_acct_id = int(target_account_id)
    if src_acct_id == tgt_acct_id:
        raise ValueError("Transfer target account must be different from the transaction's account.")

    tgt_acct = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (tgt_acct_id,)).fetchone()
    if not tgt_acct:
        raise ValueError("Target account not found.")

    # If already linked to a peer in the SAME target account, just keep it cleanly synced
    existing_peer_id = tx["transfer_peer_tx_id"]
    if existing_peer_id is not None:
        existing_peer = conn.execute("SELECT id, account_id FROM transactions WHERE id = ?", (int(existing_peer_id),)).fetchone()
        if existing_peer and int(existing_peer["account_id"]) == tgt_acct_id:
            conn.execute(
                "UPDATE transactions SET is_transfer = 1, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
                (tgt_acct_id, tx_id),
            )
            conn.execute(
                "UPDATE transactions SET is_transfer = 1, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
                (src_acct_id, int(existing_peer_id)),
            )
            _apply_default_transfer_category(conn, [int(tx_id), int(existing_peer_id)])
            return {"action": "kept", "peer_tx_id": int(existing_peer_id), "created": False}
        # Otherwise detach old peer (and if old peer was an auto-created manual_xfer placeholder, remove it)
        if existing_peer:
            old_row = conn.execute("SELECT external_tx_id FROM transactions WHERE id = ?", (int(existing_peer_id),)).fetchone()
            if old_row and str(old_row["external_tx_id"] or "").startswith("manual_xfer_"):
                conn.execute("DELETE FROM transactions WHERE id = ?", (int(existing_peer_id),))
            else:
                conn.execute(
                    "UPDATE transactions SET transfer_peer_tx_id = NULL, transfer_account_id = NULL WHERE id = ?",
                    (int(existing_peer_id),),
                )

    target_signed = round(-float(tx["amount"]), 2)
    cands = conn.execute(
        """
        SELECT id, tx_date, amount, transfer_peer_tx_id
        FROM transactions
        WHERE account_id = ?
          AND id != ?
          AND COALESCE(is_split_parent, 0) = 0
          AND is_hidden = 0
          AND transfer_peer_tx_id IS NULL
          AND ABS(amount - ?) < 0.02
        ORDER BY ABS(julianday(tx_date) - julianday(?)) ASC
        LIMIT 10
        """,
        (tgt_acct_id, tx_id, target_signed, tx["tx_date"]),
    ).fetchall()

    best_peer = None
    for c in cands:
        if _days_between(tx["tx_date"], c["tx_date"]) <= max_day_gap:
            best_peer = c
            break

    default_cat_id = get_default_transfer_category_id(conn)

    if best_peer is not None:
        peer_id = int(best_peer["id"])
        conn.execute(
            "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
            (peer_id, tgt_acct_id, tx_id),
        )
        conn.execute(
            "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
            (tx_id, src_acct_id, peer_id),
        )
        _apply_default_transfer_category(conn, [int(tx_id), peer_id])
        return {"action": "linked", "peer_tx_id": peer_id, "created": False}

    # No matching tx in target account yet -> create manual counterpart that Plaid will attach to later
    direction_label = f"Transfer from {tx['account_name']}" if target_signed > 0 else f"Transfer to {tx['account_name']}"
    merchant_clean = (tx["merchant_clean"] or "").strip() or direction_label
    ext_id = f"manual_xfer_{tx_id}_{tgt_acct_id}_{int(_time.time() * 1000)}"
    cur = conn.execute(
        """
        INSERT INTO transactions (
            account_id, external_tx_id, tx_date, amount,
            merchant_raw, merchant_clean, category_id,
            is_bill, bill_id, is_pending, is_reviewed,
            is_transfer, transfer_peer_tx_id, transfer_account_id, transfer_unlinked,
            is_hidden, exclude_from_budget, exclude_from_reports,
            include_transfer_in_budget, include_transfer_in_reports,
            tags, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, 0, 0, 1, ?, ?, 0, 0, 0, 0, 0, 0, ?, ?)
        """,
        (
            tgt_acct_id,
            ext_id,
            tx["tx_date"],
            target_signed,
            direction_label,
            merchant_clean,
            default_cat_id,
            tx_id,
            src_acct_id,
            tx["tags"] or "",
            tx["notes"] or "",
        ),
    )
    new_peer_id = int(cur.lastrowid)
    conn.execute(
        "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
        (new_peer_id, tgt_acct_id, tx_id),
    )
    _apply_default_transfer_category(conn, [int(tx_id), new_peer_id])
    return {"action": "created", "peer_tx_id": new_peer_id, "created": True}


def find_transfer_candidates(conn: sqlite3.Connection, tx_id: int, max_day_gap: int = 10) -> List[Dict[str, Any]]:
    """Returns opposite-sign transactions on other accounts near `tx_id` for 1-tap manual linking."""
    tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not tx:
        return []

    target_signed = round(-float(tx["amount"]), 2)
    rows = conn.execute(
        """
        SELECT t.id, t.account_id, a.name AS account_name, t.tx_date, t.amount,
               t.merchant_clean, t.merchant_raw, t.transfer_peer_tx_id
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        WHERE t.id != ?
          AND t.account_id != ?
          AND COALESCE(t.is_split_parent, 0) = 0
          AND ABS(t.amount - ?) < 0.02
        ORDER BY ABS(julianday(t.tx_date) - julianday(?)) ASC
        LIMIT 10
        """,
        (tx_id, tx["account_id"], target_signed, tx["tx_date"]),
    ).fetchall()

    out = []
    for r in rows:
        d = dict(r)
        if _days_between(tx["tx_date"], d["tx_date"]) <= max_day_gap:
            out.append(d)
    return out


def link_transfer_pair(conn: sqlite3.Connection, tx_id: int, peer_tx_id: int) -> Dict[str, Any]:
    tx1 = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    tx2 = conn.execute("SELECT * FROM transactions WHERE id = ?", (peer_tx_id,)).fetchone()
    if not tx1 or not tx2:
        raise ValueError("Both transactions must exist to link a transfer.")
    if int(tx1["account_id"]) == int(tx2["account_id"]):
        raise ValueError("Linked transfers must be between two different accounts.")

    # Unlink any previous peers cleanly first
    for old_peer in (tx1["transfer_peer_tx_id"], tx2["transfer_peer_tx_id"]):
        if old_peer:
            conn.execute(
                "UPDATE transactions SET transfer_peer_tx_id = NULL, transfer_account_id = NULL WHERE id = ?",
                (old_peer,),
            )

    conn.execute(
        "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
        (peer_tx_id, int(tx2["account_id"]), tx_id),
    )
    conn.execute(
        "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_account_id = ?, transfer_unlinked = 0 WHERE id = ?",
        (tx_id, int(tx1["account_id"]), peer_tx_id),
    )
    transfer_cat_id = _apply_default_transfer_category(conn, [int(tx_id), int(peer_tx_id)])
    return {"linked": [tx_id, peer_tx_id], "category_id": transfer_cat_id}


def unlink_transfer_pair(conn: sqlite3.Connection, tx_id: int) -> Dict[str, Any]:
    """
    Unlinks a transfer pair and marks `transfer_unlinked = 1` on both rows so future syncs
    or auto-match runs never re-link them automatically!
    """
    tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if not tx:
        raise ValueError("Transaction not found.")

    peer_id = tx["transfer_peer_tx_id"]
    unlinked_ids = [tx_id]

    conn.execute(
        "UPDATE transactions SET is_transfer = 0, transfer_peer_tx_id = NULL, transfer_account_id = NULL, transfer_unlinked = 1 WHERE id = ?",
        (tx_id,),
    )
    if peer_id is not None:
        conn.execute(
            "UPDATE transactions SET is_transfer = 0, transfer_peer_tx_id = NULL, transfer_account_id = NULL, transfer_unlinked = 1 WHERE id = ?",
            (int(peer_id),),
        )
        unlinked_ids.append(int(peer_id))

    return {"unlinked_ids": unlinked_ids}
