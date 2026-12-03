import calendar
import json
import sqlite3
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple


def current_month_str() -> str:
    return date.today().strftime("%Y-%m")


def parse_custom_dates(raw: Any) -> List[str]:
    if not raw:
        return []
    items: List[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                items = parsed
            else:
                items = [s]
        except Exception:
            items = [part.strip() for part in s.split(",") if part.strip()]
    out = set()
    for val in items:
        try:
            d = date.fromisoformat(str(val).strip()[:10])
            out.add(d.isoformat())
        except ValueError:
            continue
    return sorted(out)


def _clamped_day(year: int, month: int, day: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, max(1, min(day, last_day)))


def _anchor_date_for_bill(bill: Dict[str, Any], fallback_year: int, fallback_month: int) -> date:
    raw_anchor = (bill.get("anchor_date") or "").strip()
    if raw_anchor:
        try:
            return date.fromisoformat(raw_anchor[:10])
        except ValueError:
            pass
    due_day = int(bill.get("due_day") or 1)
    return _clamped_day(fallback_year, fallback_month, due_day)


def parse_monthly_days(raw: Any) -> List[int]:
    """Parses JSON/list of day-of-month integers (1..31), returning sorted unique ints."""
    items: List[Any] = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                items = parsed
        except Exception:
            items = [part.strip() for part in raw.split(",") if part.strip()]
    out: List[int] = []
    for item in items:
        try:
            d = int(item)
            if 1 <= d <= 31:
                out.append(d)
        except (TypeError, ValueError):
            continue
    return sorted(set(out))


def normalize_custom_dates_repeat(raw: Any) -> str:
    val = (str(raw or "none")).strip().lower()
    if val in ("yearly", "monthly"):
        return val
    return "none"


def _apply_bill_date_bounds(bill: Dict[str, Any], occs: List[str]) -> List[str]:
    start_d = (bill.get("start_date") or "").strip()[:10]
    end_d = (bill.get("end_date") or "").strip()[:10]
    if not start_d and not end_d:
        return occs
    out: List[str] = []
    for d in occs:
        if start_d and d < start_d:
            continue
        if end_d and d > end_d:
            continue
        out.append(d)
    return out


def _shift_month_str(month_str: str, delta_months: int) -> str:
    y = int(month_str[:4])
    m = int(month_str[5:7]) + delta_months
    while m < 1:
        m += 12
        y -= 1
    while m > 12:
        m -= 12
        y += 1
    return f"{y:04d}-{m:02d}"


def assign_tx_to_nearest_bill_occurrence(
    bill: Dict[str, Any],
    tx_date: str,
    window_days: int = 7,
) -> Optional[str]:
    """
    Finds the nearest scheduled occurrence of `bill` within ±`window_days` of `tx_date`,
    crossing month boundaries cleanly (e.g. a Nov 29 paycheck maps to its Dec 1 due date).
    Returns the occurrence ISO date ('YYYY-MM-DD') or None if no occurrence falls within the window.
    """
    clean_d = (tx_date or "").strip()[:10]
    if len(clean_d) != 10:
        return None
    try:
        tx_dt = date.fromisoformat(clean_d)
    except ValueError:
        return None
    base_month = clean_d[:7]
    cand_occs: List[str] = []
    for delta in (-1, 0, 1):
        cand_occs.extend(get_bill_occurrences_in_month(bill, _shift_month_str(base_month, delta)))
    best_occ: Optional[str] = None
    best_dist = window_days + 1
    for occ in cand_occs:
        try:
            occ_dt = date.fromisoformat(occ[:10])
        except ValueError:
            continue
        dist = abs((tx_dt - occ_dt).days)
        if dist <= window_days and dist < best_dist:
            best_dist = dist
            best_occ = occ[:10]
    return best_occ


def get_bill_occurrences_in_month(bill: Dict[str, Any], month_str: str) -> List[str]:
    """
    Returns sorted ISO date strings ('YYYY-MM-DD') on which `bill` occurs during `month_str` ('YYYY-MM').
    Respects optional `start_date` and `end_date` bounds on the bill.
    Supports:
      - frequency='weekly'       (every `interval_count` week(s) from anchor_date)
      - frequency='monthly'      (every `interval_count` month(s) on `monthly_days` or single `due_day`, clamping days > month length to last day)
      - frequency='yearly'       (every `interval_count` year(s) on anchor_date month/day)
      - frequency='custom_dates' (exact picked calendar dates, or repeating yearly/monthly with end-of-month clamping)
    """
    try:
        year = int(month_str[:4])
        month = int(month_str[5:7])
    except (ValueError, IndexError):
        today = date.today()
        year, month = today.year, today.month

    freq = (bill.get("frequency") or "monthly").strip().lower()
    interval = max(1, int(bill.get("interval_count") or 1))
    m_start = date(year, month, 1)
    m_end = date(year, month, calendar.monthrange(year, month)[1])

    if freq == "custom_dates":
        dates = parse_custom_dates(bill.get("custom_dates"))
        repeat = normalize_custom_dates_repeat(bill.get("custom_dates_repeat"))
        if repeat == "yearly":
            md_pairs = sorted({(int(d[5:7]), int(d[8:10])) for d in dates})
            occs = sorted(
                {
                    _clamped_day(year, month, day_num).isoformat()
                    for (m_num, day_num) in md_pairs
                    if m_num == month
                }
            )
            return _apply_bill_date_bounds(bill, occs)
        if repeat == "monthly":
            day_nums = sorted({int(d[8:10]) for d in dates})
            occs = sorted({_clamped_day(year, month, day_num).isoformat() for day_num in day_nums})
            return _apply_bill_date_bounds(bill, occs)
        return _apply_bill_date_bounds(bill, [d for d in dates if d[:7] == f"{year:04d}-{month:02d}"])

    if freq == "weekly":
        anchor = _anchor_date_for_bill(bill, year, month)
        step = interval * 7
        delta = (m_start - anchor).days
        if delta >= 0:
            rem = delta % step
            first = m_start if rem == 0 else m_start + timedelta(days=step - rem)
        else:
            if (bill.get("anchor_date") or "").strip():
                first = anchor
            else:
                rem = (-delta) % step
                first = m_start + timedelta(days=rem)
        dates: List[str] = []
        cur = first
        while cur <= m_end:
            if cur >= m_start:
                dates.append(cur.isoformat())
            cur += timedelta(days=step)
        return _apply_bill_date_bounds(bill, dates)

    if freq == "yearly":
        raw_anchor = (bill.get("anchor_date") or "").strip()
        if raw_anchor:
            anchor = _anchor_date_for_bill(bill, year, month)
        else:
            # Legacy rows without anchor_date fall back to start_date or created_at month (never every month!)
            fallback_src = (bill.get("start_date") or bill.get("created_at") or "").strip()[:10]
            try:
                fb_dt = date.fromisoformat(fallback_src) if len(fallback_src) == 10 else None
            except ValueError:
                fb_dt = None
            if fb_dt is not None:
                anchor = _clamped_day(fb_dt.year, fb_dt.month, int(bill.get("due_day") or fb_dt.day))
            else:
                anchor = _clamped_day(year, 1, int(bill.get("due_day") or 1))
        if month != anchor.month:
            return []
        if raw_anchor and year < anchor.year:
            return []
        if (year - anchor.year) % interval != 0:
            return []
        return _apply_bill_date_bounds(bill, [_clamped_day(year, month, anchor.day).isoformat()])

    # Default: monthly (every `interval` month(s), supporting 1 or many days of month)
    due_day = int(bill.get("due_day") or 1)
    m_days = parse_monthly_days(bill.get("monthly_days"))
    raw_anchor = (bill.get("anchor_date") or "").strip()

    if interval == 1:
        if raw_anchor:
            try:
                anc = date.fromisoformat(raw_anchor[:10])
                if (year, month) < (anc.year, anc.month):
                    return []
                if not m_days and not bill.get("due_day"):
                    due_day = anc.day
            except ValueError:
                pass
        target_days = m_days if m_days else [due_day]
        return _apply_bill_date_bounds(bill, sorted({_clamped_day(year, month, d).isoformat() for d in target_days}))

    anchor = _anchor_date_for_bill(bill, year, 1)
    month_diff = (year - anchor.year) * 12 + (month - anchor.month)
    if raw_anchor and month_diff < 0:
        return []
    if month_diff % interval != 0:
        return []
    target_days = m_days if m_days else [anchor.day if raw_anchor else due_day]
    return _apply_bill_date_bounds(bill, sorted({_clamped_day(year, month, d).isoformat() for d in target_days}))


def get_next_occurrence_date(bill: Dict[str, Any], today: Optional[date] = None) -> Optional[str]:
    ref = today or date.today()
    ref_iso = ref.isoformat()
    end_d = (bill.get("end_date") or "").strip()[:10]
    if end_d and ref_iso > end_d:
        return None
    freq = (bill.get("frequency") or "monthly").strip().lower()
    if freq == "custom_dates" and normalize_custom_dates_repeat(bill.get("custom_dates_repeat")) == "none":
        for d in _apply_bill_date_bounds(bill, parse_custom_dates(bill.get("custom_dates"))):
            if d >= ref_iso:
                return d
        return None
    # Scan up to 36 months ahead for the first occurrence >= ref
    y, m = ref.year, ref.month
    for _ in range(36):
        if end_d and f"{y:04d}-{m:02d}" > end_d[:7]:
            break
        occs = get_bill_occurrences_in_month(bill, f"{y:04d}-{m:02d}")
        for d in occs:
            if d >= ref_iso:
                return d
        m += 1
        if m > 12:
            m = 1
            y += 1
    return None


def compute_monthly_equivalent(bill: Dict[str, Any]) -> float:
    amt = abs(float(bill.get("expected_amount") or 0.0))
    freq = (bill.get("frequency") or "monthly").strip().lower()
    interval = max(1, int(bill.get("interval_count") or 1))
    if freq == "weekly":
        return round(amt * (52.0 / (interval * 12.0)), 2)
    if freq == "yearly":
        return round(amt / (interval * 12.0), 2)
    if freq == "custom_dates":
        dates = parse_custom_dates(bill.get("custom_dates"))
        if not dates:
            return 0.0
        repeat = normalize_custom_dates_repeat(bill.get("custom_dates_repeat"))
        if repeat == "yearly":
            unique_md = {(d[5:7], d[8:10]) for d in dates}
            return round((amt * len(unique_md)) / 12.0, 2)
        if repeat == "monthly":
            unique_days = {int(d[8:10]) for d in dates}
            return round(amt * len(unique_days), 2)
        years = {d[:4] for d in dates}
        return round((amt * len(dates)) / (max(1, len(years)) * 12.0), 2)
    m_days = parse_monthly_days(bill.get("monthly_days"))
    per_period = max(1, len(m_days))
    return round((amt * per_period) / interval, 2)


def format_occurrence_label(bill: Dict[str, Any]) -> str:
    freq = (bill.get("frequency") or "monthly").strip().lower()
    interval = max(1, int(bill.get("interval_count") or 1))
    if freq == "custom_dates":
        dates = parse_custom_dates(bill.get("custom_dates"))
        if not dates:
            return "Custom dates"
        repeat = normalize_custom_dates_repeat(bill.get("custom_dates_repeat"))
        if repeat == "yearly":
            unique_md = sorted({(int(d[5:7]), int(d[8:10])) for d in dates})
            if len(unique_md) <= 3:
                md_str = ", ".join(f"{calendar.month_abbr[m]} {day}" for m, day in unique_md)
                return f"Yearly · {md_str}"
            return f"{len(unique_md)} dates · Yearly"
        if repeat == "monthly":
            unique_days = sorted({int(d[8:10]) for d in dates})
            if len(unique_days) == 1:
                return f"Monthly · Day {unique_days[0]}"
            days_str = ", ".join(str(x) for x in unique_days)
            return f"{len(unique_days)}×/mo · Days {days_str}"
        return f"{len(dates)} custom date{'s' if len(dates) != 1 else ''}"
    if freq == "weekly":
        if interval == 1:
            return "Every week"
        if interval == 2:
            return "Every 2 weeks"
        return f"Every {interval} weeks"
    if freq == "yearly":
        if interval == 1:
            return "Yearly"
        return f"Every {interval} years"
    m_days = parse_monthly_days(bill.get("monthly_days"))
    due_day = m_days[0] if m_days else int(bill.get("due_day") or 1)
    if len(m_days) > 1:
        days_str = ", ".join(str(d) for d in m_days)
        if interval == 1:
            return f"{len(m_days)}×/mo · Days {days_str}"
        return f"Every {interval} mo · Days {days_str}"
    if interval == 1:
        return f"Monthly · Day {due_day}"
    if interval == 3:
        return "Quarterly"
    if interval == 6:
        return "Every 6 months"
    return f"Every {interval} months"


def enrich_bill_metadata(bill: Dict[str, Any], today: Optional[date] = None) -> Dict[str, Any]:
    out = dict(bill)
    out["frequency"] = (out.get("frequency") or "monthly").strip().lower()
    out["interval_count"] = max(1, int(out.get("interval_count") or 1))
    out["custom_dates"] = parse_custom_dates(out.get("custom_dates"))
    out["custom_dates_repeat"] = normalize_custom_dates_repeat(out.get("custom_dates_repeat"))
    out["monthly_days"] = parse_monthly_days(out.get("monthly_days"))
    out["occurrence_label"] = format_occurrence_label(out)
    out["next_due_date"] = get_next_occurrence_date(out, today=today)
    out["monthly_equivalent"] = compute_monthly_equivalent(out)
    return out


def _resolve_budget_targets(conn: sqlite3.Connection, month: str) -> Dict[Tuple[str, int, int, int, str], float]:
    rows = conn.execute(
        """
        SELECT month, scope_type, COALESCE(category_id, 0) AS cid,
               COALESCE(group_id, 0) AS gid, COALESCE(bill_id, 0) AS bid,
               COALESCE(bucket_name, '') AS bname, planned_amount
        FROM monthly_budgets
        WHERE month <= ?
        ORDER BY month ASC, id ASC
        """,
        (month,),
    ).fetchall()

    targets: Dict[Tuple[str, int, int, int, str], float] = {}
    for r in rows:
        key = (r["scope_type"], int(r["cid"]), int(r["gid"]), int(r["bid"]), r["bname"])
        targets[key] = float(r["planned_amount"])
    return targets


def upsert_monthly_budget(
    conn: sqlite3.Connection,
    month: str,
    scope_type: str,
    planned_amount: float,
    category_id: Optional[int] = None,
    group_id: Optional[int] = None,
    bill_id: Optional[int] = None,
    bucket_name: Optional[str] = None,
) -> Dict[str, Any]:
    cid = category_id if category_id else None
    gid = group_id if group_id else None
    bid = bill_id if bill_id else None
    bname = bucket_name if bucket_name else None

    existing = conn.execute(
        """
        SELECT id FROM monthly_budgets
        WHERE month = ?
          AND scope_type = ?
          AND COALESCE(category_id, 0) = COALESCE(?, 0)
          AND COALESCE(group_id, 0) = COALESCE(?, 0)
          AND COALESCE(bill_id, 0) = COALESCE(?, 0)
          AND COALESCE(bucket_name, '') = COALESCE(?, '')
        """,
        (month, scope_type, cid, gid, bid, bname),
    ).fetchone()

    if existing:
        conn.execute(
            "UPDATE monthly_budgets SET planned_amount = ? WHERE id = ?",
            (round(float(planned_amount), 2), existing["id"]),
        )
        row_id = existing["id"]
    else:
        cur = conn.execute(
            """
            INSERT INTO monthly_budgets (month, scope_type, category_id, group_id, bill_id, bucket_name, planned_amount)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (month, scope_type, cid, gid, bid, bname, round(float(planned_amount), 2)),
        )
        row_id = cur.lastrowid

    return {"id": row_id, "month": month, "scope_type": scope_type, "planned_amount": round(float(planned_amount), 2)}


def _split_tiles(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Expand recurring items with multiple occurrences this month into one tile per date."""
    out: List[Dict[str, Any]] = []
    for item in items:
        occ = sorted(item.get("occurrences_in_month") or [])
        matched = sorted(item.get("_matched") or [], key=lambda t: (t["tx_date"], t["id"]))
        if len(occ) <= 1:
            tile = {k: v for k, v in item.items() if k != "_matched"}
            tile["occurrence_date"] = occ[0] if occ else None
            tile["tile_key"] = f"{item['id']}-{tile['occurrence_date'] or 'x'}"
            out.append(tile)
            continue
        is_income = item.get("flow_type") == "income"
        n = len(occ)
        per_planned = round(float(item.get("planned_amount") or 0) / n, 2)
        # Assign each matched tx to its nearest occurrence tile by date
        occ_dates = [date.fromisoformat(d) for d in occ]
        buckets: List[List[Dict[str, Any]]] = [[] for _ in range(n)]
        for t in matched:
            try:
                td = date.fromisoformat(str(t["tx_date"])[:10])
                best_idx = min(range(n), key=lambda k: abs((td - occ_dates[k]).days))
            except ValueError:
                best_idx = n - 1
            buckets[best_idx].append(t)
        for idx, d in enumerate(occ):
            ms = buckets[idx]
            paid = sum(t["amount"] for t in ms if t["amount"] > 0) if is_income else sum(-t["amount"] for t in ms)
            tile = {k: v for k, v in item.items() if k != "_matched"}
            tile.update(
                {
                    "occurrence_date": d,
                    "occurrence_index": idx + 1,
                    "occurrence_total": n,
                    "tile_key": f"{item['id']}-{d}",
                    "planned_amount": per_planned,
                    "actual_paid": round(max(0.0, paid), 2),
                    "is_paid": len(ms) > 0,
                    "paid_date": ms[0]["tx_date"] if ms else None,
                    "matched_tx_count": len(ms),
                    "occurrences_in_month": [d],
                }
            )
            out.append(tile)
    return out


def get_monthly_budget_view(conn: sqlite3.Connection, month: Optional[str] = None) -> Dict[str, Any]:
    target_month = month or current_month_str()
    targets = _resolve_budget_targets(conn, target_month)

    try:
        t_year = int(target_month[:4])
        t_mon = int(target_month[5:7])
    except (ValueError, IndexError):
        td = date.today()
        t_year, t_mon = td.year, td.month
    m_start_dt = date(t_year, t_mon, 1)
    m_end_dt = date(t_year, t_mon, calendar.monthrange(t_year, t_mon)[1])
    buf_start_iso = (m_start_dt - timedelta(days=7)).isoformat()
    buf_end_iso = (m_end_dt + timedelta(days=7)).isoformat()

    # Preload active bills so cross-month bill/paycheck transactions (e.g. Nov 29 for Dec 1 due date)
    # are assigned to their nearest occurrence within ±7 days instead of strict calendar-month bucketing.
    bill_rows = conn.execute(
        """
        SELECT b.*, c.name AS category_name, c.icon AS category_icon, c.group_name AS category_group_name,
               c.budget_bucket AS category_bucket, a.name AS account_name,
               ta.name AS transfer_account_name
        FROM bills b
        LEFT JOIN categories c ON c.id = b.category_id
        LEFT JOIN accounts a ON a.id = b.account_id
        LEFT JOIN accounts ta ON ta.id = b.transfer_account_id
        WHERE b.is_active = 1
        ORDER BY b.due_day ASC, b.sort_order ASC, b.id ASC
        """
    ).fetchall()
    bills_by_id: Dict[int, Dict[str, Any]] = {int(r["id"]): dict(r) for r in bill_rows}

    tx_rows = conn.execute(
        """
        SELECT
            t.*,
            a.name AS account_name,
            c.name AS category_name,
            c.icon AS category_icon,
            c.group_id AS category_group_id,
            c.group_name AS category_group_name,
            c.budget_bucket AS category_bucket,
            cg.section AS group_section
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN category_groups cg ON cg.id = c.group_id
        WHERE (
            strftime('%Y-%m', t.tx_date) = ?
            OR (t.bill_id IS NOT NULL AND t.tx_date >= ? AND t.tx_date <= ?)
        )
          AND t.is_hidden = 0
          AND COALESCE(t.is_split_parent, 0) = 0
          AND a.is_hidden = 0
          AND COALESCE(c.budget_bucket, '') != 'ignored'
        ORDER BY t.tx_date DESC, t.id DESC
        """,
        (target_month, buf_start_iso, buf_end_iso),
    ).fetchall()

    actual_income = 0.0
    income_txs: List[Dict[str, Any]] = []
    bill_txs_by_bill_id: Dict[int, List[Dict[str, Any]]] = {}
    unlinked_bill_txs: List[Dict[str, Any]] = []
    non_bill_spent_by_cat: Dict[int, float] = {}
    uncategorized_non_bill_spent = 0.0
    uncategorized_count = 0

    for row in tx_rows:
        tx = dict(row)
        amt = float(tx["amount"])
        tx_cal_month = str(tx["tx_date"])[:7]
        is_bill_tx = bool(tx.get("is_bill")) or (tx.get("bill_id") is not None)
        cat_bucket = tx.get("category_bucket")
        grp_section = tx.get("group_section")
        is_xfer = bool(tx.get("is_transfer")) or (cat_bucket == "transfer")
        excluded_budget = bool(tx.get("exclude_from_budget"))
        opted_in_xfer_budget = bool(tx.get("include_transfer_in_budget"))

        # Linked recurring transactions ALWAYS count toward Paid status on their nearest occurrence's month (±7d)
        # (even if marked as a transfer). For transfers, only match the outflow side (amt < 0).
        if tx.get("bill_id") is not None:
            bid = int(tx["bill_id"])
            b_def = bills_by_id.get(bid)
            if b_def is not None:
                nearest_occ = assign_tx_to_nearest_bill_occurrence(b_def, tx["tx_date"], window_days=7)
                assigned_month = nearest_occ[:7] if nearest_occ else tx_cal_month
            else:
                assigned_month = tx_cal_month
            if assigned_month == target_month and ((not is_xfer) or amt < 0):
                bill_txs_by_bill_id.setdefault(bid, []).append(tx)
            continue

        if tx_cal_month != target_month:
            continue

        if excluded_budget:
            continue
        if is_xfer and not opted_in_xfer_budget:
            continue

        if cat_bucket == "income" or grp_section == "income" or (amt > 0 and tx.get("category_id") is None and not is_bill_tx and not is_xfer):
            actual_income += amt
            income_txs.append(tx)
            continue

        if is_bill_tx:
            unlinked_bill_txs.append(tx)
            continue

        net_spend = -amt
        cid = tx.get("category_id")
        if cid is None or cat_bucket == "transfer":
            if net_spend > 0:
                uncategorized_non_bill_spent += net_spend
                uncategorized_count += 1
        else:
            non_bill_spent_by_cat[int(cid)] = non_bill_spent_by_cat.get(int(cid), 0.0) + net_spend

    actual_income = round(actual_income, 2)
    planned_income = round(targets.get(("income", 0, 0, 0, "income"), 0.0), 2)
    income_basis = planned_income if planned_income > 0 else actual_income

    # bill_rows already loaded above for cross-month occurrence assignment

    try:
        skipped_bill_ids = {
            int(r["bill_id"])
            for r in conn.execute("SELECT bill_id FROM bill_skips WHERE month = ?", (target_month,)).fetchall()
        }
    except sqlite3.OperationalError:
        skipped_bill_ids = set()

    bills_checklist: List[Dict[str, Any]] = []
    recurring_income_items: List[Dict[str, Any]] = []
    all_recurring: List[Dict[str, Any]] = []
    planned_bills_total = 0.0
    actual_bills_paid = 0.0
    remaining_unpaid_bills = 0.0
    monthly_avg_recurring = 0.0
    planned_recurring_income = 0.0
    actual_recurring_income = 0.0
    remaining_recurring_income = 0.0

    for b_row in bill_rows:
        b = enrich_bill_metadata(dict(b_row))
        bid = int(b["id"])
        is_skipped = bid in skipped_bill_ids
        flow_type = (b.get("flow_type") or "expense").strip().lower()
        is_income_bill = flow_type == "income"
        occurrences = get_bill_occurrences_in_month(b, target_month)
        occurs_this_month = len(occurrences) > 0
        override_amt = targets.get(("bill", 0, 0, bid, ""))
        if override_amt is not None:
            planned_amt = round(override_amt, 2)
        else:
            planned_amt = round(float(b["expected_amount"]) * len(occurrences), 2)

        matched = bill_txs_by_bill_id.get(bid, [])
        if is_income_bill:
            paid_amt = round(max(0.0, sum(float(t["amount"]) for t in matched if float(t["amount"]) > 0)), 2)
        else:
            paid_amt = round(max(0.0, sum(-float(t["amount"]) for t in matched)), 2)
        is_paid = (len(matched) >= len(occurrences)) if occurs_this_month else (len(matched) > 0)

        bill_exclude_budget = bool(b.get("exclude_from_budget"))
        bill_exclude_reports = bool(b.get("exclude_from_reports"))
        bill_include_xfer_budget = bool(b.get("include_transfer_in_budget"))
        bill_include_xfer_reports = bool(b.get("include_transfer_in_reports"))

        is_transfer_bill = (not is_income_bill) and (
            b.get("transfer_account_id") is not None
            or (b.get("category_bucket") == "transfer")
            or (
                len(matched) > 0
                and all(bool(t.get("is_transfer")) or t.get("category_bucket") == "transfer" for t in matched)
            )
        )
        tx_opted_in_budget = any(bool(t.get("include_transfer_in_budget")) for t in matched)
        counts_in_budget = (not bill_exclude_budget) and (
            (not is_transfer_bill) or bill_include_xfer_budget or tx_opted_in_budget
        )

        if counts_in_budget and not is_income_bill:
            monthly_avg_recurring += float(b["monthly_equivalent"])

        item = {
            "id": bid,
            "name": b["name"],
            "flow_type": "income" if is_income_bill else "expense",
            "expected_amount": float(b["expected_amount"]),
            "planned_amount": planned_amt,
            "actual_paid": paid_amt,
            "is_paid": is_paid,
            "is_skipped": is_skipped,
            "paid_date": matched[0]["tx_date"] if matched else None,
            "due_day": b["due_day"],
            "frequency": b["frequency"],
            "interval_count": b["interval_count"],
            "anchor_date": b.get("anchor_date"),
            "start_date": b.get("start_date"),
            "end_date": b.get("end_date"),
            "custom_dates": b["custom_dates"],
            "custom_dates_repeat": b["custom_dates_repeat"],
            "monthly_days": b["monthly_days"],
            "occurrence_label": b["occurrence_label"],
            "occurrences_in_month": occurrences,
            "occurs_this_month": occurs_this_month,
            "next_due_date": b["next_due_date"],
            "monthly_equivalent": b["monthly_equivalent"],
            "category_id": b["category_id"],
            "category_name": b["category_name"],
            "category_icon": b["category_icon"],
            "category_group_name": b["category_group_name"],
            "account_id": b["account_id"],
            "account_name": b["account_name"],
            "transfer_account_id": b.get("transfer_account_id"),
            "transfer_account_name": b.get("transfer_account_name"),
            "match_merchant_regex": b["match_merchant_regex"],
            "is_autopay": bool(b["is_autopay"]),
            "is_subscription": bool(b["is_subscription"]),
            "exclude_from_budget": bill_exclude_budget,
            "exclude_from_reports": bill_exclude_reports,
            "include_transfer_in_budget": bill_include_xfer_budget,
            "include_transfer_in_reports": bill_include_xfer_reports,
            "is_transfer_bill": is_transfer_bill,
            "counts_in_budget": counts_in_budget,
            "matched_tx_count": len(matched),
            "_matched": [
                {"id": t["id"], "tx_date": t["tx_date"], "amount": float(t["amount"])} for t in matched
            ],
        }
        all_recurring.append(item)

        n_occs = len(occurrences)
        unpaid_slots = max(0, n_occs - len(matched)) if n_occs > 0 else 0
        per_occ_planned = round(planned_amt / n_occs, 2) if n_occs > 0 else 0.0
        item_remaining = round(per_occ_planned * unpaid_slots, 2) if not is_skipped else 0.0

        if is_income_bill:
            if (occurs_this_month or len(matched) > 0) and counts_in_budget:
                if is_skipped:
                    if paid_amt > 0:
                        planned_recurring_income += paid_amt
                        actual_recurring_income += paid_amt
                        recurring_income_items.append(item)
                else:
                    planned_recurring_income += planned_amt
                    actual_recurring_income += paid_amt
                    remaining_recurring_income += item_remaining
                    recurring_income_items.append(item)
        elif (occurs_this_month or len(matched) > 0) and counts_in_budget:
            if is_skipped:
                if paid_amt > 0:
                    planned_bills_total += paid_amt
                    actual_bills_paid += paid_amt
                    bills_checklist.append(item)
            else:
                planned_bills_total += planned_amt
                actual_bills_paid += paid_amt
                remaining_unpaid_bills += item_remaining
                bills_checklist.append(item)

    # Fold received recurring income into actual_income, and use actual + remaining expected recurring income as basis if no manual override
    planned_recurring_income = round(planned_recurring_income, 2)
    actual_recurring_income = round(actual_recurring_income, 2)
    remaining_recurring_income = round(remaining_recurring_income, 2)
    effective_recurring_income = round(actual_recurring_income + remaining_recurring_income, 2)
    actual_income = round(actual_income + actual_recurring_income, 2)
    effective_total_income = round(actual_income + remaining_recurring_income, 2)
    if planned_income > 0:
        income_basis = round(max(planned_income, actual_income), 2)
    elif effective_total_income > 0:
        income_basis = effective_total_income
    else:
        income_basis = actual_income

    adhoc_bills_paid = round(max(0.0, sum(-float(t["amount"]) for t in unlinked_bill_txs)), 2)
    if adhoc_bills_paid > 0:
        planned_bills_total += adhoc_bills_paid
        actual_bills_paid += adhoc_bills_paid

    planned_bills_total = round(planned_bills_total, 2)
    actual_bills_paid = round(actual_bills_paid, 2)
    remaining_unpaid_bills = round(remaining_unpaid_bills, 2)
    effective_bills_total = round(actual_bills_paid + remaining_unpaid_bills, 2)
    available_after_bills = round(income_basis - effective_bills_total, 2)

    group_rows = conn.execute(
        """
        SELECT * FROM category_groups
        WHERE section = 'expense'
        ORDER BY sort_order ASC, id ASC
        """
    ).fetchall()
    cat_rows = conn.execute(
        """
        SELECT * FROM categories
        ORDER BY sort_order ASC, id ASC
        """
    ).fetchall()
    cats_by_group: Dict[int, List[Dict[str, Any]]] = {}
    for cr in cat_rows:
        if cr["group_id"] is not None:
            cats_by_group.setdefault(int(cr["group_id"]), []).append(dict(cr))

    expense_groups: List[Dict[str, Any]] = []
    other_unplanned_items: List[Dict[str, Any]] = []
    other_unplanned_spent = 0.0
    total_expense_categories_count = 0
    excluded_expense_categories_count = 0

    fixed_categories_planned = 0.0
    fixed_categories_spent = 0.0
    flex_categories_planned = 0.0
    flex_categories_spent = 0.0

    for gr in group_rows:
        g = dict(gr)
        gid = int(g["id"])
        mode = g["budget_mode"]
        group_in_budget = bool(int(g.get("include_in_budget") if g.get("include_in_budget") is not None else 1))
        group_bucket = g["budget_bucket"] if g["budget_bucket"] in ("fixed", "flex") else "flex"
        subcats_raw = cats_by_group.get(gid, [])

        subcategories_out: List[Dict[str, Any]] = []
        group_spent = 0.0
        subcat_planned_sum = 0.0

        for sc in subcats_raw:
            if sc.get("budget_bucket") in ("income", "transfer", "ignored"):
                continue
            total_expense_categories_count += 1
            cid = int(sc["id"])
            sc_in_budget = group_in_budget and bool(
                int(sc.get("include_in_budget") if sc.get("include_in_budget") is not None else 1)
            )
            sc_bucket = sc["budget_bucket"] if sc["budget_bucket"] in ("fixed", "flex") else group_bucket
            sc_spent = round(max(0.0, non_bill_spent_by_cat.get(cid, 0.0)), 2)

            if not sc_in_budget:
                excluded_expense_categories_count += 1
                if sc_spent > 0:
                    other_unplanned_spent += sc_spent
                    other_unplanned_items.append(
                        {
                            "id": cid,
                            "group_id": gid,
                            "group_name": g["name"],
                            "name": sc["name"],
                            "icon": sc.get("icon"),
                            "actual_spent": sc_spent,
                        }
                    )
                continue

            sc_planned = round(targets.get(("category", cid, 0, 0, ""), 0.0), 2)
            group_spent += sc_spent
            subcat_planned_sum += sc_planned

            if mode == "subcategory":
                if sc_bucket == "fixed":
                    fixed_categories_planned += sc_planned
                    fixed_categories_spent += sc_spent
                else:
                    flex_categories_planned += sc_planned
                    flex_categories_spent += sc_spent

            subcategories_out.append(
                {
                    "id": cid,
                    "group_id": gid,
                    "name": sc["name"],
                    "icon": sc.get("icon"),
                    "budget_bucket": sc_bucket,
                    "include_in_budget": 1,
                    "planned_amount": sc_planned,
                    "actual_spent": sc_spent,
                    "remaining": round(sc_planned - sc_spent, 2),
                }
            )

        # Skip groups that are excluded from Spending Plan (or have all subcategories excluded in subcategory mode)
        if not group_in_budget or (len(subcats_raw) > 0 and len(subcategories_out) == 0):
            continue

        group_spent = round(group_spent, 2)
        if mode == "group":
            group_planned = round(targets.get(("group", 0, gid, 0, ""), 0.0), 2)
            if group_bucket == "fixed":
                fixed_categories_planned += group_planned
                fixed_categories_spent += group_spent
            else:
                flex_categories_planned += group_planned
                flex_categories_spent += group_spent
        else:
            group_planned = round(subcat_planned_sum, 2)

        expense_groups.append(
            {
                "id": gid,
                "name": g["name"],
                "icon": g.get("icon"),
                "budget_mode": mode,
                "budget_bucket": group_bucket,
                "include_in_budget": 1,
                "planned_amount": group_planned,
                "actual_spent": group_spent,
                "remaining": round(group_planned - group_spent, 2),
                "subcategories": subcategories_out,
            }
        )

    other_unplanned_spent = round(other_unplanned_spent, 2)
    other_unplanned_items.sort(key=lambda x: -x["actual_spent"])

    fixed_categories_planned = round(fixed_categories_planned, 2)
    fixed_categories_spent = round(fixed_categories_spent, 2)
    flex_categories_planned = round(flex_categories_planned, 2)
    flex_categories_spent = round(flex_categories_spent + uncategorized_non_bill_spent, 2)
    uncategorized_non_bill_spent = round(uncategorized_non_bill_spent, 2)

    # Always compute Budgeted directly from the budgeted categories/groups in the spending plan below
    flex_pool_planned = flex_categories_planned
    total_category_planned = round(fixed_categories_planned + flex_categories_planned, 2)
    total_category_spent = round(fixed_categories_spent + flex_categories_spent, 2)
    total_non_recurring_spent = round(total_category_spent + other_unplanned_spent, 2)
    total_all_spent = round(actual_bills_paid + total_non_recurring_spent, 2)
    left_to_budget = round(available_after_bills - total_category_planned, 2)
    net_cash_flow_actual = round(actual_income - total_all_spent, 2)

    return {
        "month": target_month,
        "waterfall": {
            "planned_income": planned_income,
            "actual_income": actual_income,
            "planned_recurring_income": planned_recurring_income,
            "actual_recurring_income": actual_recurring_income,
            "remaining_recurring_income": remaining_recurring_income,
            "effective_recurring_income": effective_recurring_income,
            "income_basis": round(income_basis, 2),
            "planned_bills_total": planned_bills_total,
            "actual_bills_paid": actual_bills_paid,
            "remaining_unpaid_bills": remaining_unpaid_bills,
            "effective_bills_total": effective_bills_total,
            "available_after_bills": available_after_bills,
            "fixed_categories_planned": fixed_categories_planned,
            "fixed_categories_spent": fixed_categories_spent,
            "flex_pool_planned": flex_pool_planned,
            "flex_categories_planned": flex_categories_planned,
            "flex_categories_spent": flex_categories_spent,
            "other_unplanned_spent": other_unplanned_spent,
            "uncategorized_spent": uncategorized_non_bill_spent,
            "uncategorized_count": uncategorized_count,
            "total_category_planned": total_category_planned,
            "total_category_spent": total_category_spent,
            "total_non_recurring_spent": total_non_recurring_spent,
            "total_all_spent": total_all_spent,
            "left_to_budget": left_to_budget,
            "net_cash_flow_actual": net_cash_flow_actual,
            "total_expense_categories_count": total_expense_categories_count,
            "excluded_expense_categories_count": excluded_expense_categories_count,
        },
        "income_section": {
            "items": _split_tiles(recurring_income_items),
            "planned_total": planned_recurring_income,
            "actual_received": actual_recurring_income,
            "remaining_expected": remaining_recurring_income,
            "effective_total": effective_recurring_income,
        },
        "bills_section": {
            "items": _split_tiles(bills_checklist),
            "all_recurring": [{k: v for k, v in r.items() if k != "_matched"} for r in all_recurring],
            "all_recurring_tiles": _split_tiles(all_recurring),
            "monthly_average_total": round(monthly_avg_recurring, 2),
            "adhoc_bill_transactions": unlinked_bill_txs,
            "adhoc_bills_paid": adhoc_bills_paid,
        },
        "expense_groups": expense_groups,
        "other_unplanned_spending": {
            "total_spent": other_unplanned_spent,
            "categories": other_unplanned_items,
        },
    }


def get_reports_view(
    conn: sqlite3.Connection,
    start_month: Optional[str] = None,
    end_month: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    spending_filter: str = "all",  # 'all' | 'non_bills' | 'bills_only'
    search: Optional[str] = None,
    account_id: Optional[int] = None,
    group_id: Optional[int] = None,
    category_id: Optional[int] = None,
    group_ids: Optional[List[int]] = None,
    category_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """
    Searchable, multi-filter Reports Explorer:
    - INCLUDES Bills & Subscriptions (such as Netflix under Entertainment) in Category Group & Subcategory totals!
    - Supports live search across merchants, raw bank descriptions, categories, groups, notes, and tags!
    - Supports filtering by one or multiple categories and/or category groups!
    - Returns matching drill-down transactions so users can inspect & inline-edit rows directly inside Reports.
    """
    cur_m = current_month_str()
    s_month = start_month or cur_m
    e_month = end_month or cur_m
    s_date = start_date.strip() or None if isinstance(start_date, str) else None
    e_date = end_date.strip() or None if isinstance(end_date, str) else None

    eff_group_ids: List[int] = list(
        dict.fromkeys([int(x) for x in (group_ids or []) if x is not None] + ([int(group_id)] if group_id is not None else []))
    )
    eff_category_ids: List[int] = list(
        dict.fromkeys([int(x) for x in (category_ids or []) if x is not None] + ([int(category_id)] if category_id is not None else []))
    )

    def _append_common_filters(clause_list: List[str], param_list: List[Any]) -> None:
        if account_id is not None:
            clause_list.append("t.account_id = ?")
            param_list.append(account_id)
        if eff_group_ids and eff_category_ids:
            g_ph = ",".join("?" for _ in eff_group_ids)
            c_ph = ",".join("?" for _ in eff_category_ids)
            clause_list.append(f"(c.group_id IN ({g_ph}) OR t.category_id IN ({c_ph}))")
            param_list.extend(eff_group_ids)
            param_list.extend(eff_category_ids)
        elif eff_group_ids:
            g_ph = ",".join("?" for _ in eff_group_ids)
            clause_list.append(f"c.group_id IN ({g_ph})")
            param_list.extend(eff_group_ids)
        elif eff_category_ids:
            c_ph = ",".join("?" for _ in eff_category_ids)
            clause_list.append(f"t.category_id IN ({c_ph})")
            param_list.extend(eff_category_ids)
        if search and search.strip():
            q = f"%{search.strip()}%"
            clause_list.append(
                "(t.merchant_clean LIKE ? OR t.merchant_raw LIKE ? OR t.notes LIKE ? OR COALESCE(t.tags, '') LIKE ? OR c.name LIKE ? OR cg.name LIKE ?)"
            )
            param_list.extend([q, q, q, q, q, q])

    clauses = [
        "t.is_hidden = 0",
        "COALESCE(t.exclude_from_reports, 0) = 0",
        "COALESCE(b.exclude_from_reports, 0) = 0",
        "COALESCE(t.is_split_parent, 0) = 0",
        "a.is_hidden = 0",
        "COALESCE(c.budget_bucket, '') != 'ignored'",
        "((t.is_transfer = 0 AND COALESCE(c.budget_bucket, '') != 'transfer') OR ((COALESCE(t.include_transfer_in_reports, 0) = 1 OR COALESCE(b.include_transfer_in_reports, 0) = 1) AND (t.bill_id IS NULL OR t.amount < 0)))",
    ]
    params: List[Any] = []
    if s_date or e_date:
        if s_date:
            clauses.append("t.tx_date >= ?")
            params.append(s_date)
        if e_date:
            clauses.append("t.tx_date <= ?")
            params.append(e_date)
    else:
        clauses.append("strftime('%Y-%m', t.tx_date) >= ?")
        clauses.append("strftime('%Y-%m', t.tx_date) <= ?")
        params.extend([s_month, e_month])

    _append_common_filters(clauses, params)

    where_sql = " AND ".join(clauses)

    tx_rows = conn.execute(
        f"""
        SELECT
            t.*,
            a.name AS account_name,
            c.id AS cat_id,
            c.name AS category_name,
            c.icon AS category_icon,
            c.group_id AS category_group_id,
            cg.id AS grp_id,
            COALESCE(cg.name, c.group_name, 'Uncategorized') AS group_name,
            cg.icon AS group_icon,
            COALESCE(cg.section, 'expense') AS group_section,
            COALESCE(c.budget_bucket, 'flex') AS category_bucket,
            b.name AS bill_name
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN category_groups cg ON cg.id = c.group_id
        LEFT JOIN bills b ON b.id = t.bill_id
        WHERE {where_sql}
        ORDER BY t.tx_date DESC, t.id DESC
        """,
        params,
    ).fetchall()

    groups_acc: Dict[str, Dict[str, Any]] = {}
    merchants_acc: Dict[str, Dict[str, Any]] = {}
    matching_transactions: List[Dict[str, Any]] = []
    total_income = 0.0
    total_spending = 0.0
    total_bills_spending = 0.0
    total_non_bill_spending = 0.0
    expense_tx_count = 0

    for row in tx_rows:
        tx = dict(row)
        tx["category_group_name"] = tx["group_name"]
        amt = float(tx["amount"])
        is_bill_tx = bool(tx.get("is_bill")) or (tx.get("bill_id") is not None)
        cat_bucket = tx.get("category_bucket")
        grp_section = tx.get("group_section")

        if cat_bucket == "income" or grp_section == "income" or (amt > 0 and tx.get("cat_id") is None and not is_bill_tx):
            total_income += amt
            if spending_filter == "all" and (search or account_id or eff_group_ids or eff_category_ids):
                matching_transactions.append(tx)
            continue

        net_spend = -amt
        if is_bill_tx:
            total_bills_spending += net_spend
        else:
            total_non_bill_spending += net_spend

        if spending_filter == "non_bills" and is_bill_tx:
            continue
        if spending_filter == "bills_only" and not is_bill_tx:
            continue

        total_spending += net_spend
        expense_tx_count += 1
        matching_transactions.append(tx)

        gname = tx["group_name"] or "Uncategorized"
        cname = tx["category_name"] or "Uncategorized"
        g_entry = groups_acc.setdefault(
            gname,
            {
                "group_id": tx["grp_id"],
                "group_name": gname,
                "group_icon": tx.get("group_icon"),
                "total_spent": 0.0,
                "bills_spent": 0.0,
                "non_bill_spent": 0.0,
                "tx_count": 0,
                "subcategories": {},
            },
        )
        g_entry["total_spent"] += net_spend
        g_entry["tx_count"] += 1
        if is_bill_tx:
            g_entry["bills_spent"] += net_spend
        else:
            g_entry["non_bill_spent"] += net_spend

        sc_entry = g_entry["subcategories"].setdefault(
            cname,
            {
                "category_id": tx["cat_id"],
                "name": cname,
                "icon": tx.get("category_icon"),
                "total_spent": 0.0,
                "bills_spent": 0.0,
                "non_bill_spent": 0.0,
                "tx_count": 0,
            },
        )
        sc_entry["total_spent"] += net_spend
        sc_entry["tx_count"] += 1
        if is_bill_tx:
            sc_entry["bills_spent"] += net_spend
        else:
            sc_entry["non_bill_spent"] += net_spend

        m_name = (tx.get("merchant_clean") or tx.get("merchant_raw") or "Unknown").strip()
        m_entry = merchants_acc.setdefault(
            m_name,
            {"merchant": m_name, "total_spent": 0.0, "tx_count": 0, "category_name": cname, "is_bill": is_bill_tx},
        )
        m_entry["total_spent"] += net_spend
        m_entry["tx_count"] += 1

    total_spending = round(max(0.0, total_spending), 2)
    category_groups_report = []
    for g in sorted(groups_acc.values(), key=lambda x: x["total_spent"], reverse=True):
        if round(g["total_spent"], 2) <= 0:
            continue
        subcats_sorted = sorted(
            [
                {
                    **sc,
                    "total_spent": round(sc["total_spent"], 2),
                    "bills_spent": round(sc["bills_spent"], 2),
                    "non_bill_spent": round(sc["non_bill_spent"], 2),
                }
                for sc in g["subcategories"].values()
                if round(sc["total_spent"], 2) > 0
            ],
            key=lambda x: x["total_spent"],
            reverse=True,
        )
        g_tot = round(g["total_spent"], 2)
        category_groups_report.append(
            {
                "group_id": g["group_id"],
                "group_name": g["group_name"],
                "group_icon": g["group_icon"],
                "total_spent": g_tot,
                "bills_spent": round(g["bills_spent"], 2),
                "non_bill_spent": round(g["non_bill_spent"], 2),
                "tx_count": g["tx_count"],
                "share_pct": round((g_tot / total_spending) * 100, 1) if total_spending > 0 else 0.0,
                "subcategories": subcats_sorted,
            }
        )

    top_merchants = [
        {
            **m,
            "total_spent": round(m["total_spent"], 2),
            "avg_spent": round(m["total_spent"] / max(1, m["tx_count"]), 2),
        }
        for m in sorted(merchants_acc.values(), key=lambda x: x["total_spent"], reverse=True)
        if round(m["total_spent"], 2) > 0
    ][:20]

    # Monthly Cash Flow History (respecting active search / account / category filters!)
    trend_clauses = [
        "t.is_hidden = 0",
        "COALESCE(t.exclude_from_reports, 0) = 0",
        "COALESCE(b.exclude_from_reports, 0) = 0",
        "COALESCE(t.is_split_parent, 0) = 0",
        "a.is_hidden = 0",
        "COALESCE(c.budget_bucket, '') != 'ignored'",
        "((t.is_transfer = 0 AND COALESCE(c.budget_bucket, '') != 'transfer') OR ((COALESCE(t.include_transfer_in_reports, 0) = 1 OR COALESCE(b.include_transfer_in_reports, 0) = 1) AND (t.bill_id IS NULL OR t.amount < 0)))",
    ]
    trend_params: List[Any] = []
    _append_common_filters(trend_clauses, trend_params)

    monthly_rows = conn.execute(
        f"""
        SELECT
            strftime('%Y-%m', t.tx_date) AS month,
            t.amount,
            t.is_bill,
            t.bill_id,
            t.category_id,
            COALESCE(c.budget_bucket, 'flex') AS category_bucket,
            COALESCE(cg.section, 'expense') AS group_section
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        LEFT JOIN categories c ON c.id = t.category_id
        LEFT JOIN category_groups cg ON cg.id = c.group_id
        LEFT JOIN bills b ON b.id = t.bill_id
        WHERE {' AND '.join(trend_clauses)}
        ORDER BY month ASC
        """,
        trend_params,
    ).fetchall()

    monthly_map: Dict[str, Dict[str, float]] = {}
    for r in monthly_rows:
        m = r["month"]
        if not m:
            continue
        bucket = monthly_map.setdefault(
            m,
            {"income": 0.0, "bills": 0.0, "fixed_categories": 0.0, "flex_categories": 0.0},
        )
        amt = float(r["amount"])
        is_bill_tx = bool(r["is_bill"]) or (r["bill_id"] is not None)
        if r["category_bucket"] == "income" or r["group_section"] == "income" or (amt > 0 and r["category_id"] is None and not is_bill_tx):
            bucket["income"] += amt
        elif is_bill_tx:
            if spending_filter != "non_bills":
                bucket["bills"] += -amt
        elif r["category_bucket"] == "fixed":
            if spending_filter != "bills_only":
                bucket["fixed_categories"] += -amt
        else:
            if spending_filter != "bills_only":
                bucket["flex_categories"] += -amt

    monthly_trend = []
    for m in sorted(monthly_map.keys())[-12:]:
        vals = monthly_map[m]
        inc = round(vals["income"], 2)
        bills_v = round(max(0.0, vals["bills"]), 2)
        fixed_v = round(max(0.0, vals["fixed_categories"]), 2)
        flex_v = round(max(0.0, vals["flex_categories"]), 2)
        exp = round(bills_v + fixed_v + flex_v, 2)
        net = round(inc - exp, 2)
        monthly_trend.append(
            {
                "month": m,
                "income": inc,
                "bills": bills_v,
                "fixed_categories": fixed_v,
                "flex_categories": flex_v,
                "expenses": exp,
                "net": net,
                "savings_rate_pct": round((net / inc) * 100, 1) if inc > 0 else 0.0,
            }
        )

    avg_tx = round(total_spending / expense_tx_count, 2) if expense_tx_count > 0 else 0.0

    return {
        "start_month": s_month,
        "end_month": e_month,
        "start_date": s_date,
        "end_date": e_date,
        "spending_filter": spending_filter,
        "summary": {
            "total_income": round(total_income, 2),
            "total_spending": total_spending,
            "total_bills_spending": round(max(0.0, total_bills_spending), 2),
            "total_non_bill_spending": round(max(0.0, total_non_bill_spending), 2),
            "net_savings": round(total_income - (max(0.0, total_bills_spending) + max(0.0, total_non_bill_spending)), 2),
            "tx_count": expense_tx_count,
            "avg_transaction": avg_tx,
        },
        "category_groups": category_groups_report,
        "top_merchants": top_merchants,
        "monthly_trend": monthly_trend,
        "matching_transactions": matching_transactions[:200],
    }


def get_net_worth_history(conn: sqlite3.Connection) -> Dict[str, Any]:
    accounts = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, account_type, is_hidden FROM accounts WHERE is_hidden = 0 ORDER BY id ASC"
        ).fetchall()
    ]
    if not accounts:
        return {"points": [], "current_assets": 0.0, "current_liabilities": 0.0, "current_net_worth": 0.0}

    acct_ids = {int(a["id"]) for a in accounts}
    depository_ids = {
        int(a["id"])
        for a in accounts
        if (a.get("account_type") or "").lower() in ("checking", "savings")
    }
    bal_rows = conn.execute(
        """
        SELECT account_id, balance_date, current_balance, available_balance
        FROM account_balances
        ORDER BY balance_date ASC, id ASC
        """
    ).fetchall()

    dates_sorted = sorted({r["balance_date"] for r in bal_rows if int(r["account_id"]) in acct_ids})
    if not dates_sorted:
        return {"points": [], "current_assets": 0.0, "current_liabilities": 0.0, "current_net_worth": 0.0}

    updates_by_date: Dict[str, List[Tuple[int, float]]] = {}
    for r in bal_rows:
        aid = int(r["account_id"])
        if aid in acct_ids:
            eff_bal = (
                float(r["available_balance"])
                if (aid in depository_ids and r["available_balance"] is not None)
                else float(r["current_balance"])
            )
            updates_by_date.setdefault(r["balance_date"], []).append((aid, eff_bal))

    running_balances: Dict[int, float] = {}
    points = []
    for d in dates_sorted:
        for aid, bal in updates_by_date.get(d, []):
            running_balances[aid] = bal

        assets = round(sum(v for v in running_balances.values() if v >= 0), 2)
        liabilities = round(sum(v for v in running_balances.values() if v < 0), 2)
        net_worth = round(assets + liabilities, 2)
        points.append(
            {
                "date": d,
                "assets": assets,
                "liabilities": liabilities,
                "net_worth": net_worth,
            }
        )

    latest = points[-1]
    return {
        "points": points,
        "current_assets": latest["assets"],
        "current_liabilities": latest["liabilities"],
        "current_net_worth": latest["net_worth"],
    }


def get_balance_history(
    conn: sqlite3.Connection,
    account_ids: Optional[List[int]] = None,
    group: Optional[str] = None,
    include_closed: bool = False,
) -> Dict[str, Any]:
    """
    Returns chronological balance history (with forward-fill across dates) for
    either a single account or a combined set of accounts (e.g., all investments
    or all Zillow / real estate properties), plus individual recorded snapshots
    and summary metrics.
    """
    from .zillow_service import parse_property_meta

    rows = conn.execute(
        """
        SELECT
            a.*,
            i.name AS institution_name,
            i.provider AS institution_provider,
            i.logo_base64 AS institution_logo,
            i.primary_color AS institution_color,
            CASE
                WHEN lower(a.account_type) IN ('checking', 'savings')
                    THEN COALESCE(ab.available_balance, ab.current_balance)
                ELSE ab.current_balance
            END AS current_balance,
            ab.available_balance AS available_balance,
            ab.credit_limit AS credit_limit,
            ab.balance_date AS latest_balance_date,
            ab.source AS latest_balance_source,
            (SELECT COUNT(*) FROM account_balances ab_c WHERE ab_c.account_id = a.id) AS snapshot_count
        FROM accounts a
        LEFT JOIN institutions i ON i.id = a.institution_id
        LEFT JOIN account_balances ab ON ab.id = (
            SELECT ab2.id
            FROM account_balances ab2
            WHERE ab2.account_id = a.id
            ORDER BY ab2.balance_date DESC, ab2.id DESC
            LIMIT 1
        )
        ORDER BY COALESCE(a.is_closed, 0) ASC, a.sort_order ASC, a.name ASC
        """
    ).fetchall()

    all_accounts: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["property_meta"] = parse_property_meta(item.get("property_meta"))
        all_accounts.append(item)

    selected: List[Dict[str, Any]] = []
    if account_ids:
        wanted = {int(aid) for aid in account_ids}
        selected = [a for a in all_accounts if int(a["id"]) in wanted]
    else:
        g = (group or "all").strip().lower()
        for a in all_accounts:
            if a.get("is_hidden"):
                continue
            if not include_closed and a.get("is_closed"):
                continue
            atype = (a.get("account_type") or "").lower()
            has_zillow = bool((a.get("zillow_zpid") or "").strip())
            if g in ("investments", "investment"):
                if atype == "investment":
                    selected.append(a)
            elif g in ("zillow", "properties", "real_estate", "property"):
                if has_zillow or atype == "asset":
                    selected.append(a)
            elif g in ("real_estate_and_loans", "property_and_loans"):
                if has_zillow or atype in ("asset", "loan"):
                    selected.append(a)
            elif g in ("loans", "loan"):
                if atype == "loan":
                    selected.append(a)
            elif g in ("cash", "banking"):
                if atype in ("checking", "savings"):
                    selected.append(a)
            elif g in ("credit", "credit_cards"):
                if atype == "credit":
                    selected.append(a)
            else:
                selected.append(a)

    mode = "single" if (account_ids and len(account_ids) == 1) else "combined"
    if not selected:
        return {
            "mode": mode,
            "accounts": [],
            "points": [],
            "snapshots": [],
            "holdings": [],
            "summary": {
                "current_value": 0.0,
                "start_value": 0.0,
                "change_amount": 0.0,
                "change_pct": 0.0,
                "high_value": 0.0,
                "high_date": None,
                "low_value": 0.0,
                "low_date": None,
                "latest_date": None,
                "snapshot_count": 0,
            },
        }

    sel_ids = [int(a["id"]) for a in selected]
    acct_name_map = {int(a["id"]): a["name"] for a in selected}
    depository_sel_ids = {
        int(a["id"])
        for a in selected
        if (a.get("account_type") or "").lower() in ("checking", "savings")
    }
    placeholders = ",".join("?" for _ in sel_ids)
    bal_rows = conn.execute(
        f"""
        SELECT id, account_id, balance_date, current_balance, available_balance, source
        FROM account_balances
        WHERE account_id IN ({placeholders})
        ORDER BY balance_date ASC, id ASC
        """,
        sel_ids,
    ).fetchall()

    dates_sorted = sorted({r["balance_date"] for r in bal_rows})
    updates_by_date: Dict[str, List[Tuple[int, float]]] = {}
    snapshots: List[Dict[str, Any]] = []
    for r in bal_rows:
        aid = int(r["account_id"])
        eff_val = (
            float(r["available_balance"])
            if (aid in depository_sel_ids and r["available_balance"] is not None)
            else float(r["current_balance"])
        )
        bal = round(eff_val, 2)
        updates_by_date.setdefault(r["balance_date"], []).append((aid, bal))
        snapshots.append(
            {
                "id": int(r["id"]),
                "account_id": aid,
                "account_name": acct_name_map.get(aid, "Account"),
                "balance_date": r["balance_date"],
                "current_balance": bal,
                "source": r["source"] or "sync",
            }
        )

    running: Dict[int, float] = {}
    points: List[Dict[str, Any]] = []
    for d in dates_sorted:
        for aid, bal in updates_by_date.get(d, []):
            running[aid] = bal
        total = round(sum(running.values()), 2)
        points.append(
            {
                "date": d,
                "total": total,
                "by_account": {str(aid): round(val, 2) for aid, val in running.items()},
            }
        )

    if points:
        start_val = points[0]["total"]
        cur_val = points[-1]["total"]
        change_amt = round(cur_val - start_val, 2)
        change_pct = round((change_amt / abs(start_val)) * 100, 2) if start_val != 0 else 0.0
        high_pt = max(points, key=lambda p: p["total"])
        low_pt = min(points, key=lambda p: p["total"])
        summary = {
            "current_value": cur_val,
            "start_value": start_val,
            "change_amount": change_amt,
            "change_pct": change_pct,
            "high_value": high_pt["total"],
            "high_date": high_pt["date"],
            "low_value": low_pt["total"],
            "low_date": low_pt["date"],
            "latest_date": points[-1]["date"],
            "snapshot_count": len(snapshots),
        }
    else:
        summary = {
            "current_value": 0.0,
            "start_value": 0.0,
            "change_amount": 0.0,
            "change_pct": 0.0,
            "high_value": 0.0,
            "high_date": None,
            "low_value": 0.0,
            "low_date": None,
            "latest_date": None,
            "snapshot_count": 0,
        }

    snapshots.reverse()

    holding_rows = conn.execute(
        f"""
        SELECT id, account_id, security_id, ticker_symbol, security_name, security_type,
               quantity, institution_price, institution_value, cost_basis, iso_currency_code, updated_at
        FROM investment_holdings
        WHERE account_id IN ({placeholders})
        ORDER BY institution_value DESC, security_name ASC
        """,
        sel_ids,
    ).fetchall()
    total_holdings_val = sum(float(hr["institution_value"] or 0.0) for hr in holding_rows)
    holdings: List[Dict[str, Any]] = []
    for hr in holding_rows:
        hval = round(float(hr["institution_value"] or 0.0), 2)
        cb = float(hr["cost_basis"]) if hr["cost_basis"] is not None else None
        gain_loss = round(hval - cb, 2) if (cb is not None and cb > 0) else None
        gain_loss_pct = round((gain_loss / cb) * 100.0, 2) if (gain_loss is not None and cb and cb > 0) else None
        portfolio_pct = round((hval / total_holdings_val) * 100.0, 1) if total_holdings_val > 0 else 0.0
        holdings.append(
            {
                "id": int(hr["id"]),
                "account_id": int(hr["account_id"]),
                "account_name": acct_name_map.get(int(hr["account_id"]), "Account"),
                "security_id": hr["security_id"],
                "ticker_symbol": hr["ticker_symbol"],
                "security_name": hr["security_name"],
                "security_type": hr["security_type"],
                "quantity": float(hr["quantity"] or 0.0),
                "institution_price": float(hr["institution_price"]) if hr["institution_price"] is not None else None,
                "institution_value": hval,
                "cost_basis": round(cb, 2) if cb is not None else None,
                "gain_loss": gain_loss,
                "gain_loss_pct": gain_loss_pct,
                "portfolio_pct": portfolio_pct,
                "iso_currency_code": hr["iso_currency_code"] or "USD",
                "updated_at": hr["updated_at"],
            }
        )

    return {
        "mode": mode,
        "accounts": selected,
        "points": points,
        "snapshots": snapshots[:400],
        "holdings": holdings,
        "summary": summary,
    }
