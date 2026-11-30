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


def _apply_default_transfer_category(conn: sqlite3.Connection, tx_ids: List[int]) -> Optional[int]:
    """
    Defaults `category_id` on linked transfer transactions to the Transfer category whenever
    a transaction is uncategorized or currently assigned a non-transfer category (e.g. Other Income).
    Preserves any category that is already in the transfer bucket (e.g. Credit Card Payment).
    """
    if not tx_ids:
        return None
    transfer_cat_id = get_default_transfer_category_id(conn)
    if transfer_cat_id is None:
        return None

    placeholders = ",".join("?" for _ in tx_ids)
    rows = conn.execute(
        f"""
        SELECT t.id, t.category_id, c.budget_bucket
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.id IN ({placeholders})
        """,
        [int(tid) for tid in tx_ids],
    ).fetchall()

    for r in rows:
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


def auto_link_transfers(conn: sqlite3.Connection, max_day_gap: int = 5) -> Dict[str, int]:
    """
    Automatically detects and links matching opposite-sign transfer pairs across distinct accounts
    (e.g., -$1,350.00 from Joint Checking and +$1,350.00 on Sapphire Credit Card within 5 days).
    Defaults both linked transactions' category to Transfer, and respects `transfer_unlinked = 1`
    so manually unlinked pairs are never re-linked automatically!
    """
    candidates = [
        dict(r)
        for r in conn.execute(
            """
            SELECT t.id, t.account_id, a.account_type, t.tx_date, t.amount, t.merchant_raw, t.merchant_clean,
                   t.is_transfer, t.is_bill, t.bill_id, t.transfer_peer_tx_id, COALESCE(t.transfer_unlinked, 0) AS unlinked
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE COALESCE(t.is_split_parent, 0) = 0
              AND t.is_hidden = 0
              AND t.transfer_peer_tx_id IS NULL
              AND COALESCE(t.transfer_unlinked, 0) = 0
              AND COALESCE(t.is_bill, 0) = 0
              AND t.bill_id IS NULL
              AND t.amount != 0
            ORDER BY t.tx_date DESC, t.id DESC
            """
        ).fetchall()
    ]

    outflows = [t for t in candidates if float(t["amount"]) < 0]
    inflows = [t for t in candidates if float(t["amount"]) > 0]

    used_ids = set()
    linked_pairs = 0

    transfer_keywords = (
        "payment", "autopay", "pymt", "transfer", "xfer", "online banking transfer",
        "thank you", "ach pmt", "crd autopay", "zelle", "epayment", "venmo cashout",
    )

    for out_tx in outflows:
        if out_tx["id"] in used_ids:
            continue
        target_abs = round(abs(float(out_tx["amount"])), 2)

        best_match = None
        best_score = 999

        for in_tx in inflows:
            if in_tx["id"] in used_ids:
                continue
            if int(in_tx["account_id"]) == int(out_tx["account_id"]):
                continue
            if abs(round(float(in_tx["amount"]), 2) - target_abs) > 0.009:
                continue

            gap = _days_between(out_tx["tx_date"], in_tx["tx_date"])
            if gap > max_day_gap:
                continue

            combined_text = (
                f"{out_tx['merchant_raw'] or ''} {out_tx['merchant_clean'] or ''} "
                f"{in_tx['merchant_raw'] or ''} {in_tx['merchant_clean'] or ''}"
            ).lower()
            cross_acct_transfer_shape = (
                out_tx["account_type"] in ("checking", "savings")
                and in_tx["account_type"] in ("credit", "savings", "investment", "loan", "checking")
                and target_abs >= 25.0
            )
            has_hint = (
                bool(out_tx["is_transfer"])
                or bool(in_tx["is_transfer"])
                or any(kw in combined_text for kw in transfer_keywords)
                or cross_acct_transfer_shape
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
                "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ? WHERE id = ?",
                (iid, oid),
            )
            conn.execute(
                "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ? WHERE id = ?",
                (oid, iid),
            )
            _apply_default_transfer_category(conn, [oid, iid])
            linked_pairs += 1

    # Also ensure any already-linked pairs missing a transfer category default cleanly
    normalize_linked_transfer_categories(conn)

    return {"linked_pairs": linked_pairs}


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
                "UPDATE transactions SET transfer_peer_tx_id = NULL WHERE id = ?",
                (old_peer,),
            )

    conn.execute(
        "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_unlinked = 0 WHERE id = ?",
        (peer_tx_id, tx_id),
    )
    conn.execute(
        "UPDATE transactions SET is_transfer = 1, transfer_peer_tx_id = ?, transfer_unlinked = 0 WHERE id = ?",
        (tx_id, peer_tx_id),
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
        "UPDATE transactions SET is_transfer = 0, transfer_peer_tx_id = NULL, transfer_unlinked = 1 WHERE id = ?",
        (tx_id,),
    )
    if peer_id is not None:
        conn.execute(
            "UPDATE transactions SET is_transfer = 0, transfer_peer_tx_id = NULL, transfer_unlinked = 1 WHERE id = ?",
            (int(peer_id),),
        )
        unlinked_ids.append(int(peer_id))

    return {"unlinked_ids": unlinked_ids}
