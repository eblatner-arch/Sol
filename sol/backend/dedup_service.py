"""
Cross-source duplicate detection & merging.

The same real-world transaction can reach Sol from several sources with different IDs:
  * Plaid / provider sync  -> external_tx_id = provider transaction_id
  * CSV import             -> external_tx_id = 'csvid_<acct>_<csv Id>' or 'csv_<hash>'
  * Manual entry           -> external_tx_id = 'man_<hash>' (or NULL)

Exact-ID dedup can't connect these, so we fuzzy match on:
  same account + identical amount (to the cent) + dates within a few days,
  preferring the closest date and a similar merchant name, strictly one-to-one.

Whenever two records are tied together we remember the "other" ID in `transaction_aliases`
so re-importing the same CSV or re-syncing Plaid recognises the row instantly.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

DEFAULT_WINDOW_DAYS = 4
STRICT_DAYS_WITHOUT_MERCHANT = 2

_STOPWORDS = {
    "the", "and", "inc", "llc", "com", "www", "pos", "debit", "credit", "card", "purchase",
    "payment", "online", "transfer", "from", "des", "ach", "pmt", "recurring", "with",
}

MERGE_FIELDS = (
    "merchant_clean",
    "category_id",
    "is_bill",
    "bill_id",
    "is_transfer",
    "tags",
    "notes",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def source_kind(external_tx_id: Optional[str]) -> str:
    ext = (external_tx_id or "").strip()
    if not ext or ext.startswith("man_") or ext.startswith("manual_xfer_"):
        return "manual"
    if ext.startswith("csvid_") or ext.startswith("csv_"):
        return "csv"
    if ext.startswith("demo_"):
        return "demo"
    return "provider"


def _csv_family(external_tx_id: Optional[str]) -> str:
    ext = external_tx_id or ""
    if "_force_" in ext:
        return "forced"
    return "csvid" if ext.startswith("csvid_") else "csvhash"


def _day_diff(a: str, b: str) -> int:
    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)
    except ValueError:
        return 999


def _tokens(*texts: Optional[str]) -> Set[str]:
    out: Set[str] = set()
    for t in texts:
        for tok in re.findall(r"[a-z0-9]+", (t or "").lower()):
            if len(tok) >= 3 and tok not in _STOPWORDS and not tok.isdigit():
                out.add(tok)
    return out


def merchants_similar(a_texts: Iterable[Optional[str]], b_texts: Iterable[Optional[str]]) -> bool:
    ta = _tokens(*a_texts)
    tb = _tokens(*b_texts)
    if not ta or not tb:
        return False
    if ta & tb:
        return True
    # Prefix overlap: "amzn" vs "amazon", "starbucks" vs "starbuck"
    for x in ta:
        for y in tb:
            if len(x) >= 4 and len(y) >= 4 and (x.startswith(y[:4]) or y.startswith(x[:4])):
                return True
    return False


def _cents(amount: float) -> int:
    return int(round(float(amount) * 100))


def pair_allowed(
    ext_a: Optional[str],
    ext_b: Optional[str],
    allow_same_csv: bool = False,
) -> bool:
    ka, kb = source_kind(ext_a), source_kind(ext_b)
    if ka == kb == "provider":
        return False  # two distinct provider IDs = two real bank transactions
    if ka == kb == "demo":
        return False
    if ka == kb == "csv":
        fa, fb = _csv_family(ext_a), _csv_family(ext_b)
        if fa == "forced" or fb == "forced":
            return True
        if fa == fb == "csvid":
            return False  # two distinct Monarch/CSV IDs = two distinct real transactions
        if fa == fb and not allow_same_csv:
            return False
    return True


def _score(diff: int, similar: bool) -> Optional[float]:
    if diff > STRICT_DAYS_WITHOUT_MERCHANT and not similar:
        return None
    return diff - (2.5 if similar else 0.0)


# ---------------------------------------------------------------------------
# Aliases & Deleted-Provider Tombstones
# ---------------------------------------------------------------------------
def add_alias(conn: sqlite3.Connection, alias: Optional[str], tx_id: int) -> None:
    if not alias:
        return
    conn.execute(
        "INSERT OR REPLACE INTO transaction_aliases (alias, transaction_id) VALUES (?, ?)",
        (alias, int(tx_id)),
    )


def lookup_alias(conn: sqlite3.Connection, alias: str) -> Optional[int]:
    row = conn.execute("SELECT transaction_id FROM transaction_aliases WHERE alias = ?", (alias,)).fetchone()
    return int(row["transaction_id"]) if row else None


def record_deleted_tombstones(conn: sqlite3.Connection, tx_ids: Iterable[int]) -> int:
    """
    Records provider/Plaid external IDs before deleting transactions so future Plaid syncs
    never recreate transactions that the user deliberately deleted.
    CSV/manual IDs are intentionally NOT tombstoned so the user can delete and re-import CSVs freely.
    """
    ids = [int(x) for x in tx_ids]
    if not ids:
        return 0
    recorded = 0
    for i in range(0, len(ids), 400):
        chunk = ids[i : i + 400]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT id, account_id, external_tx_id, pending_external_tx_id FROM transactions WHERE id IN ({ph})",
            chunk,
        ).fetchall()
        acct_by_tx = {int(r["id"]): int(r["account_id"]) for r in rows}
        for r in rows:
            for col in ("external_tx_id", "pending_external_tx_id"):
                ext = (r[col] or "").strip()
                if ext and source_kind(ext) == "provider":
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO deleted_external_tx_ids (external_tx_id, account_id) VALUES (?, ?)",
                        (ext, int(r["account_id"])),
                    )
                    recorded += cur.rowcount
        alias_rows = conn.execute(
            f"SELECT alias, transaction_id FROM transaction_aliases WHERE transaction_id IN ({ph})",
            chunk,
        ).fetchall()
        for ar in alias_rows:
            ext = (ar["alias"] or "").strip()
            if ext and source_kind(ext) == "provider":
                cur = conn.execute(
                    "INSERT OR IGNORE INTO deleted_external_tx_ids (external_tx_id, account_id) VALUES (?, ?)",
                    (ext, acct_by_tx.get(int(ar["transaction_id"]))),
                )
                recorded += cur.rowcount
    return recorded


def is_deleted_provider_tx(
    conn: sqlite3.Connection,
    external_tx_id: Optional[str],
    pending_external_tx_id: Optional[str] = None,
) -> bool:
    for ext in (external_tx_id, pending_external_tx_id):
        if ext:
            row = conn.execute(
                "SELECT 1 FROM deleted_external_tx_ids WHERE external_tx_id = ?",
                (ext,),
            ).fetchone()
            if row:
                return True
    return False


def clear_deleted_tombstones(conn: sqlite3.Connection, account_id: Optional[int] = None) -> int:
    if account_id is not None:
        cur = conn.execute("DELETE FROM deleted_external_tx_ids WHERE account_id = ?", (int(account_id),))
    else:
        cur = conn.execute("DELETE FROM deleted_external_tx_ids")
    return cur.rowcount


def load_known_ids_by_account(conn: sqlite3.Connection) -> Dict[int, Dict[str, int]]:
    """account_id -> {external_id_or_alias: transaction_id}"""
    out: Dict[int, Dict[str, int]] = {}
    for r in conn.execute(
        "SELECT id, account_id, external_tx_id FROM transactions WHERE external_tx_id IS NOT NULL"
    ).fetchall():
        out.setdefault(int(r["account_id"]), {})[r["external_tx_id"]] = int(r["id"])
    for r in conn.execute(
        """
        SELECT ta.alias, ta.transaction_id, t.account_id
        FROM transaction_aliases ta
        JOIN transactions t ON t.id = ta.transaction_id
        """
    ).fetchall():
        out.setdefault(int(r["account_id"]), {}).setdefault(r["alias"], int(r["transaction_id"]))
    return out


# ---------------------------------------------------------------------------
# In-memory matcher for incoming rows (CSV import / provider sync)
# ---------------------------------------------------------------------------
class TxMatcher:
    def __init__(
        self,
        conn: sqlite3.Connection,
        account_ids: Optional[Iterable[int]] = None,
        allowed_sources: Optional[Set[str]] = None,
        window_days: int = DEFAULT_WINDOW_DAYS,
    ) -> None:
        self.window_days = window_days
        self.allowed_sources = allowed_sources
        self.claimed: Set[int] = set()
        self._idx: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}

        sql = """
            SELECT id, account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                   category_id, notes, tags, is_reviewed
            FROM transactions
            WHERE split_parent_id IS NULL
        """
        params: List[Any] = []
        ids = list(account_ids) if account_ids is not None else None
        if ids is not None:
            if not ids:
                return
            sql += f" AND account_id IN ({','.join('?' for _ in ids)})"
            params.extend(ids)
        for r in conn.execute(sql, params).fetchall():
            d = dict(r)
            if self.allowed_sources is not None and source_kind(d["external_tx_id"]) not in self.allowed_sources:
                continue
            self._idx.setdefault((int(d["account_id"]), _cents(d["amount"])), []).append(d)

    def claim(self, tx_id: Optional[int]) -> None:
        if tx_id is not None:
            self.claimed.add(int(tx_id))

    def match(
        self,
        account_id: int,
        tx_date: str,
        amount: float,
        merchant_texts: Iterable[Optional[str]],
        incoming_ext_id: Optional[str] = None,
        allow_same_csv: bool = False,
    ) -> Optional[Dict[str, Any]]:
        merchants = list(merchant_texts)
        best: Optional[Tuple[float, int, Dict[str, Any]]] = None
        for cand in self._idx.get((int(account_id), _cents(amount)), []):
            cid = int(cand["id"])
            if cid in self.claimed:
                continue
            if incoming_ext_id is not None and not pair_allowed(
                incoming_ext_id, cand["external_tx_id"], allow_same_csv=allow_same_csv
            ):
                continue
            diff = _day_diff(tx_date, cand["tx_date"])
            if diff > self.window_days:
                continue
            cand_ext = str(cand.get("external_tx_id") or "")
            is_manual_xfer = cand_ext.startswith("manual_xfer_")
            similar = True if is_manual_xfer else merchants_similar(merchants, [cand["merchant_raw"], cand["merchant_clean"]])
            sc = _score(diff, similar)
            if sc is None:
                continue
            if best is None or (sc, cid) < (best[0], best[1]):
                best = (sc, cid, cand)
        if best is None:
            return None
        self.claimed.add(best[1])
        return best[2]


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------
def _meaningful(v: Any) -> bool:
    return v is not None and v != "" and v != 0


def apply_incoming_details(
    conn: sqlite3.Connection,
    existing: Dict[str, Any],
    incoming: Dict[str, Any],
    mode: str = "smart",
) -> bool:
    """
    Copy user-meaningful details (category, merchant name, notes, tags, review state) from an
    incoming duplicate (e.g. a Monarch CSV row) onto an existing transaction.

    mode:
      'smart'     -> overwrite with incoming details unless the existing row was already reviewed
                     in Sol, in which case only fill blanks
      'overwrite' -> incoming non-empty values always win
      'fill'      -> only fill blank fields on the existing row
      'skip'      -> change nothing
    """
    if mode == "skip":
        return False
    full = conn.execute("SELECT * FROM transactions WHERE id = ?", (existing["id"],)).fetchone()
    if not full:
        return False
    cur = dict(full)
    overwrite = mode == "overwrite" or (mode == "smart" and not int(cur.get("is_reviewed") or 0))

    updates: Dict[str, Any] = {}
    for f in MERGE_FIELDS:
        if f not in incoming:
            continue
        new_v = incoming.get(f)
        if not _meaningful(new_v):
            continue
        old_v = cur.get(f)
        if overwrite or not _meaningful(old_v):
            if new_v != old_v:
                updates[f] = new_v
    if int(incoming.get("is_reviewed") or 0) and not int(cur.get("is_reviewed") or 0):
        updates["is_reviewed"] = 1
    if not updates:
        return False
    cols = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(f"UPDATE transactions SET {cols} WHERE id = ?", [*updates.values(), cur["id"]])
    return True


def merge_transactions(conn: sqlite3.Connection, keep_id: int, remove_id: int, mode: str = "smart") -> Dict[str, Any]:
    keep_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (keep_id,)).fetchone()
    rem_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (remove_id,)).fetchone()
    if not keep_row or not rem_row or keep_id == remove_id:
        return {"merged": False, "reason": "not found"}
    keep, rem = dict(keep_row), dict(rem_row)

    # Never delete a split parent (its children cascade-delete); keep it instead.
    if int(rem.get("is_split_parent") or 0) and not int(keep.get("is_split_parent") or 0):
        keep, rem = rem, keep

    # Details flow from the non-provider record (CSV / manual = user-curated) onto the kept record.
    if source_kind(rem["external_tx_id"]) != "provider":
        apply_incoming_details(conn, keep, rem, mode=mode)
    else:
        apply_incoming_details(conn, keep, rem, mode="fill")

    for flag in ("exclude_from_budget", "exclude_from_reports", "is_hidden"):
        if int(rem.get(flag) or 0) and not int(keep.get(flag) or 0) and source_kind(rem["external_tx_id"]) != "provider":
            conn.execute(f"UPDATE transactions SET {flag} = 1 WHERE id = ?", (keep["id"],))

    if int(keep.get("is_pending") or 0) and not int(rem.get("is_pending") or 0):
        conn.execute(
            "UPDATE transactions SET is_pending = 0, tx_date = ? WHERE id = ?",
            (rem["tx_date"], keep["id"]),
        )
    conn.execute(
        """
        UPDATE transactions
        SET merchant_logo_url = COALESCE(merchant_logo_url, ?),
            merchant_website = COALESCE(merchant_website, ?),
            counterparty_name = COALESCE(counterparty_name, ?),
            payment_channel = COALESCE(payment_channel, ?),
            raw_payload = COALESCE(raw_payload, ?)
        WHERE id = ?
        """,
        (
            rem.get("merchant_logo_url"),
            rem.get("merchant_website"),
            rem.get("counterparty_name"),
            rem.get("payment_channel"),
            rem.get("raw_payload"),
            keep["id"],
        ),
    )

    if rem.get("transfer_peer_tx_id") and not keep.get("transfer_peer_tx_id"):
        conn.execute(
            "UPDATE transactions SET transfer_peer_tx_id = ?, is_transfer = 1 WHERE id = ?",
            (rem["transfer_peer_tx_id"], keep["id"]),
        )
    conn.execute(
        "UPDATE transactions SET transfer_peer_tx_id = ? WHERE transfer_peer_tx_id = ?",
        (keep["id"], rem["id"]),
    )
    conn.execute(
        "UPDATE transaction_aliases SET transaction_id = ? WHERE transaction_id = ?",
        (keep["id"], rem["id"]),
    )
    add_alias(conn, rem.get("external_tx_id"), keep["id"])
    conn.execute("DELETE FROM transactions WHERE id = ?", (rem["id"],))
    return {"merged": True, "kept_id": keep["id"], "removed_id": rem["id"]}


# ---------------------------------------------------------------------------
# Scan existing ledger for duplicates
# ---------------------------------------------------------------------------
def _keep_preference(r: Dict[str, Any]) -> Tuple[int, int, int]:
    kind = source_kind(r["external_tx_id"])
    rank = {"provider": 0, "demo": 1, "csv": 2, "manual": 3}.get(kind, 4)
    return (0 if int(r.get("is_split_parent") or 0) else 1, rank, int(r["id"]))


def find_duplicate_pairs(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    include_same_source_csv: bool = True,
) -> List[Dict[str, Any]]:
    sql = """
        SELECT t.id, t.account_id, a.name AS account_name, t.external_tx_id, t.tx_date, t.amount,
               t.merchant_raw, t.merchant_clean, t.category_id, c.name AS category_name,
               t.notes, t.tags, t.is_reviewed, t.is_split_parent
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        WHERE t.split_parent_id IS NULL
    """
    params: List[Any] = []
    if account_id is not None:
        sql += " AND t.account_id = ?"
        params.append(account_id)

    buckets: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for r in conn.execute(sql, params).fetchall():
        d = dict(r)
        buckets.setdefault((int(d["account_id"]), _cents(d["amount"])), []).append(d)

    # Track which transactions already have a distinct csvid_ alias (i.e. already matched to a CSV row)
    csvid_aliases_by_tx: Dict[int, Set[str]] = {}
    for ar in conn.execute("SELECT transaction_id, alias FROM transaction_aliases WHERE alias LIKE 'csvid_%'").fetchall():
        csvid_aliases_by_tx.setdefault(int(ar["transaction_id"]), set()).add(ar["alias"])

    candidates: List[Tuple[float, int, int, Dict[str, Any], Dict[str, Any]]] = []
    for rows in buckets.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda x: x["tx_date"])
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                a, b = rows[i], rows[j]
                diff = _day_diff(a["tx_date"], b["tx_date"])
                if diff > window_days:
                    break
                # If one side already has a csvid_ alias and the other side is a distinct non-forced csvid_,
                # they represent two separate real transactions from the same CSV export.
                a_csvids = set(csvid_aliases_by_tx.get(int(a["id"]), set()))
                b_csvids = set(csvid_aliases_by_tx.get(int(b["id"]), set()))
                if _csv_family(a["external_tx_id"]) == "csvid":
                    a_csvids.add(a["external_tx_id"])
                if _csv_family(b["external_tx_id"]) == "csvid":
                    b_csvids.add(b["external_tx_id"])
                if a_csvids and b_csvids and not (a_csvids & b_csvids):
                    continue
                same_csv_fam = (
                    source_kind(a["external_tx_id"]) == "csv"
                    and source_kind(b["external_tx_id"]) == "csv"
                    and _csv_family(a["external_tx_id"]) == _csv_family(b["external_tx_id"])
                )
                if not pair_allowed(
                    a["external_tx_id"],
                    b["external_tx_id"],
                    allow_same_csv=include_same_source_csv,
                ):
                    continue
                similar = merchants_similar(
                    [a["merchant_raw"], a["merchant_clean"]], [b["merchant_raw"], b["merchant_clean"]]
                )
                if same_csv_fam and (diff > 1 or not similar):
                    continue
                sc = _score(diff, similar)
                if sc is None:
                    continue
                candidates.append((sc, min(a["id"], b["id"]), max(a["id"], b["id"]), a, b))

    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    used: Set[int] = set()
    pairs: List[Dict[str, Any]] = []
    for sc, _, _, a, b in candidates:
        if a["id"] in used or b["id"] in used:
            continue
        used.update((a["id"], b["id"]))
        keep, rem = sorted([a, b], key=_keep_preference)
        for r in (keep, rem):
            r["source"] = source_kind(r["external_tx_id"])
        pairs.append(
            {
                "keep": keep,
                "remove": rem,
                "day_diff": _day_diff(a["tx_date"], b["tx_date"]),
                "confidence": "high" if sc <= 0 else ("medium" if sc <= 1.5 else "low"),
            }
        )
    pairs.sort(key=lambda p: p["keep"]["tx_date"], reverse=True)
    return pairs


def merge_all_duplicates(
    conn: sqlite3.Connection,
    account_id: Optional[int] = None,
    mode: str = "smart",
) -> Dict[str, Any]:
    pairs = find_duplicate_pairs(conn, account_id=account_id)
    merged = 0
    for p in pairs:
        res = merge_transactions(conn, p["keep"]["id"], p["remove"]["id"], mode=mode)
        if res.get("merged"):
            merged += 1
    return {"merged": merged}
