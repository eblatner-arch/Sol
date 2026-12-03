"""
Household Financial Continuity & Family Guide generator.

Produces human-readable, zero-jargon documents and spreadsheets so a spouse or family
member can immediately understand every account (and where it is held), every recurring
bill/subscription (autopay vs manual, schedule, payment account), the household spending
plan, and exact step-by-step instructions to continue in Monarch Money, Quicken Simplifi,
or Sol.
"""

from __future__ import annotations

import csv
import html
import io
import json
import sqlite3
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from .budget_service import current_month_str, enrich_bill_metadata

ACCOUNT_TYPE_LABELS: Dict[str, str] = {
    "checking": "Checking",
    "savings": "Savings",
    "credit": "Credit Card",
    "investment": "Investment / Retirement",
    "loan": "Loan / Mortgage",
    "asset": "Real Estate / Asset",
}

ACCOUNT_GROUP_ORDER: List[tuple[str, set[str]]] = [
    ("Cash & Banking", {"checking", "savings"}),
    ("Credit Cards", {"credit"}),
    ("Investments & Retirement", {"investment"}),
    ("Real Estate & Other Assets", {"asset"}),
    ("Loans & Mortgages", {"loan"}),
]


def _fmt_money(value: Optional[float], signed: bool = False) -> str:
    if value is None:
        return "—"
    v = float(value)
    abs_str = f"${abs(v):,.2f}"
    if v < 0:
        return f"-{abs_str}"
    if signed and v > 0:
        return f"+{abs_str}"
    return abs_str


def _parse_meta(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _load_accounts_directory(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            a.*,
            i.name AS institution_name,
            i.provider AS institution_provider,
            CASE
                WHEN lower(a.account_type) IN ('checking', 'savings')
                    THEN COALESCE(ab.available_balance, ab.current_balance)
                ELSE ab.current_balance
            END AS current_balance,
            ab.available_balance AS available_balance,
            ab.credit_limit AS credit_limit,
            ab.balance_date AS latest_balance_date,
            ab.source AS latest_balance_source
        FROM accounts a
        LEFT JOIN institutions i ON i.id = a.institution_id
        LEFT JOIN account_balances ab ON ab.id = (
            SELECT ab2.id
            FROM account_balances ab2
            WHERE ab2.account_id = a.id
            ORDER BY ab2.balance_date DESC, ab2.id DESC
            LIMIT 1
        )
        WHERE COALESCE(a.is_closed, 0) = 0
        ORDER BY a.is_hidden ASC, a.sort_order ASC, a.account_type ASC, a.name ASC
        """
    ).fetchall()

    out: List[Dict[str, Any]] = []
    for idx, r in enumerate(rows, start=1):
        d = dict(r)
        meta = _parse_meta(d.get("property_meta"))
        d["property_meta"] = meta
        d["display_order"] = idx
        inst_name = (d.get("institution_name") or "").strip()
        if not inst_name:
            inst_name = "Zillow" if d.get("zillow_zpid") else "Manual / Self-Tracked"
        d["where_held"] = inst_name
        if d.get("zillow_zpid"):
            d["sync_source"] = "Zillow (RapidAPI)"
        elif d.get("institution_provider") == "plaid":
            d["sync_source"] = "Plaid Bank Sync"
        else:
            d["sync_source"] = "Manual / CSV"

        cadence = d.get("sync_cadence") or "manual"
        if cadence == "monthly":
            d["schedule_label"] = f"Monthly (Day {d.get('sync_day') or 1})"
        elif cadence == "daily":
            d["schedule_label"] = "Daily"
        else:
            d["schedule_label"] = "Manual"

        notes_parts: List[str] = []
        if meta.get("address"):
            notes_parts.append(str(meta["address"]))
        if meta.get("rent_zestimate") is not None:
            notes_parts.append(f"Rent Zestimate: {_fmt_money(meta['rent_zestimate'])}/mo")
        if meta.get("last_sold_price") is not None:
            notes_parts.append(f"Last Sold: {_fmt_money(meta['last_sold_price'])}")
        d["details_note"] = " · ".join(notes_parts)
        out.append(d)
    return out


def _load_recurring_directory(conn: sqlite3.Connection, ref_date: Optional[date] = None) -> List[Dict[str, Any]]:
    d = ref_date or date.today()
    month_str = d.strftime("%Y-%m")
    rows = conn.execute(
        """
        SELECT
            b.*,
            c.name AS category_name,
            c.group_name AS category_group_name,
            a.name AS account_name,
            a.mask AS account_mask,
            i.name AS account_institution
        FROM bills b
        LEFT JOIN categories c ON c.id = b.category_id
        LEFT JOIN accounts a ON a.id = b.account_id
        LEFT JOIN institutions i ON i.id = a.institution_id
        WHERE COALESCE(lower(b.flow_type), 'expense') != 'income'
        ORDER BY b.is_active DESC, b.sort_order ASC, b.due_day ASC, b.name ASC
        """
    ).fetchall()

    out: List[Dict[str, Any]] = []
    for r in rows:
        item = enrich_bill_metadata(dict(r), today=d)
        monthly_eq = float(item.get("monthly_equivalent") or 0.0)
        item["annual_equivalent"] = round(monthly_eq * 12.0, 2)
        acct_label = (item.get("account_name") or "").strip()
        if acct_label and item.get("account_mask"):
            acct_label = f"{acct_label} (••{item['account_mask']})"
        item["payment_account_label"] = acct_label or "Not specified"
        item["payment_institution"] = (item.get("account_institution") or "").strip() or "—"
        out.append(item)
    return out


def export_accounts_directory_csv(conn: sqlite3.Connection) -> str:
    accounts = _load_accounts_directory(conn)
    buf = io.StringIO()
    fieldnames = [
        "Order",
        "Account Name",
        "Institution (Where Held)",
        "Last 4",
        "Account Type",
        "Owner",
        "Current Balance",
        "Last Updated",
        "Sync Source",
        "Refresh Schedule",
        "Tracking Mode",
        "Status",
        "Zillow URL",
        "Details",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for a in accounts:
        bal = a.get("current_balance")
        writer.writerow(
            {
                "Order": a["display_order"],
                "Account Name": a["name"],
                "Institution (Where Held)": a["where_held"],
                "Last 4": a.get("mask") or "",
                "Account Type": ACCOUNT_TYPE_LABELS.get(a.get("account_type") or "", a.get("account_type") or ""),
                "Owner": a.get("owner") or "Joint",
                "Current Balance": f"{float(bal):.2f}" if bal is not None else "",
                "Last Updated": a.get("latest_balance_date") or "",
                "Sync Source": a["sync_source"],
                "Refresh Schedule": a["schedule_label"],
                "Tracking Mode": "Balance Only" if a.get("tracking_mode") == "balance_only" else "Transactions + Balance",
                "Status": "Hidden" if a.get("is_hidden") else "Active",
                "Zillow URL": a.get("zillow_url") or "",
                "Details": a.get("details_note") or "",
            }
        )
    return buf.getvalue()


def export_recurring_csv(conn: sqlite3.Connection, ref_date: Optional[date] = None) -> str:
    bills = _load_recurring_directory(conn, ref_date=ref_date)
    buf = io.StringIO()
    fieldnames = [
        "Name",
        "Kind",
        "Expected Amount",
        "Schedule",
        "Next Due Date",
        "Est. Monthly Cost",
        "Est. Annual Cost",
        "Autopay",
        "Payment Account",
        "Institution",
        "Category",
        "Status",
    ]
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for b in bills:
        writer.writerow(
            {
                "Name": b["name"],
                "Kind": "Subscription" if b.get("is_subscription") else "Bill",
                "Expected Amount": f"{float(b.get('expected_amount') or 0):.2f}",
                "Schedule": b.get("occurrence_label") or "",
                "Next Due Date": b.get("next_due_date") or "",
                "Est. Monthly Cost": f"{float(b.get('monthly_equivalent') or 0):.2f}",
                "Est. Annual Cost": f"{float(b.get('annual_equivalent') or 0):.2f}",
                "Autopay": "Yes (Autopay)" if b.get("is_autopay") else "No (Manual Pay)",
                "Payment Account": b["payment_account_label"],
                "Institution": b["payment_institution"],
                "Category": b.get("category_name") or "Uncategorized",
                "Status": "Active" if b.get("is_active") else "Paused",
            }
        )
    return buf.getvalue()


def build_family_financial_guide_html(
    conn: sqlite3.Connection,
    backup_date: Optional[str] = None,
    use_latest_filenames: bool = False,
) -> str:
    """
    Generates a warm, print-ready, self-contained HTML continuity packet designed so a
    spouse or family member can understand every account, every recurring bill/subscription,
    monthly budget categories, and exact steps to continue in Monarch Money or Quicken Simplifi.
    """
    today_d = date.fromisoformat(backup_date) if backup_date else date.today()
    day_str = today_d.isoformat()
    generated_pretty = datetime.now().strftime("%B %d, %Y at %I:%M %p")

    acct_csv_name = "Accounts-Directory-Latest.csv" if use_latest_filenames else f"Accounts-Directory-{day_str}.csv"
    rec_csv_name = "Recurring-Bills-and-Subscriptions-Latest.csv" if use_latest_filenames else f"Recurring-Bills-and-Subscriptions-{day_str}.csv"
    monarch_zip_name = "Monarch-Money-Export-Latest.zip" if use_latest_filenames else f"sol-monarch-{day_str}.zip"
    simplifi_zip_name = "Quicken-Simplifi-Export-Latest.zip" if use_latest_filenames else f"sol-simplifi-{day_str}.zip"
    sol_backup_name = "Sol-Full-Backup-Latest.backup" if use_latest_filenames else f"sol-{day_str}.backup"

    all_accounts = _load_accounts_directory(conn)
    active_accounts = [a for a in all_accounts if not a.get("is_hidden")]
    hidden_accounts = [a for a in all_accounts if a.get("is_hidden")]

    total_assets = round(
        sum(float(a["current_balance"]) for a in active_accounts if a.get("current_balance") is not None and float(a["current_balance"]) > 0),
        2,
    )
    total_liabilities = round(
        sum(abs(float(a["current_balance"])) for a in active_accounts if a.get("current_balance") is not None and float(a["current_balance"]) < 0),
        2,
    )
    net_worth = round(total_assets - total_liabilities, 2)

    all_bills = _load_recurring_directory(conn, ref_date=today_d)
    active_bills = [b for b in all_bills if b.get("is_active")]
    manual_pay_bills = [b for b in active_bills if not b.get("is_autopay")]
    monthly_recurring_total = round(sum(float(b.get("monthly_equivalent") or 0) for b in active_bills), 2)
    annual_recurring_total = round(monthly_recurring_total * 12.0, 2)

    # Current month budget categories snapshot
    cur_month = today_d.strftime("%Y-%m")
    cat_rows = conn.execute(
        """
        SELECT
            c.group_name,
            c.name,
            c.include_in_budget,
            mb.planned_amount
        FROM categories c
        LEFT JOIN monthly_budgets mb
            ON mb.scope_type = 'category' AND mb.category_id = c.id AND mb.month = ?
        WHERE c.budget_bucket NOT IN ('transfer', 'ignored')
        ORDER BY c.include_in_budget DESC, c.group_name ASC, c.sort_order ASC, c.name ASC
        """,
        (cur_month,),
    ).fetchall()

    e = html.escape

    # Build grouped Accounts HTML sections
    account_sections_html: List[str] = []
    seen_ids: set[int] = set()
    for group_title, type_set in ACCOUNT_GROUP_ORDER:
        grp_accts = [a for a in active_accounts if (a.get("account_type") or "") in type_set]
        if not grp_accts:
            continue
        for a in grp_accts:
            seen_ids.add(int(a["id"]))
        grp_sum = sum(float(a["current_balance"] or 0.0) for a in grp_accts)
        rows_html = []
        for a in grp_accts:
            mask_html = f' <span class="muted mono">••{e(str(a["mask"]))}</span>' if a.get("mask") else ""
            zlink = (
                f' · <a href="{e(a["zillow_url"])}" target="_blank" rel="noreferrer">View on Zillow ↗</a>'
                if a.get("zillow_url")
                else ""
            )
            detail_line = (
                f'<div class="sub">{e(a["details_note"])}{zlink}</div>'
                if (a.get("details_note") or zlink)
                else ""
            )
            bal_val = a.get("current_balance")
            bal_cls = "pos" if (bal_val is not None and float(bal_val) > 0) else ("neg" if (bal_val is not None and float(bal_val) < 0) else "")
            rows_html.append(
                f"""
                <tr>
                  <td>
                    <div class="strong">{e(a["name"])}{mask_html}</div>
                    {detail_line}
                  </td>
                  <td>
                    <div class="strong">{e(a["where_held"])}</div>
                    <div class="sub">{e(a["sync_source"])} · {e(a["schedule_label"])}</div>
                  </td>
                  <td>{e(ACCOUNT_TYPE_LABELS.get(a.get("account_type") or "", a.get("account_type") or ""))}</td>
                  <td>{e(a.get("owner") or "Joint")}</td>
                  <td class="num right {bal_cls}">{e(_fmt_money(bal_val))}</td>
                  <td class="mono muted right">{e(a.get("latest_balance_date") or "—")}</td>
                </tr>
                """
            )
        account_sections_html.append(
            f"""
            <div class="group-block">
              <div class="group-bar">
                <span>{e(group_title)} ({len(grp_accts)})</span>
                <span class="num">{e(_fmt_money(grp_sum))}</span>
              </div>
              <table>
                <thead>
                  <tr>
                    <th>Account</th>
                    <th>Where It Is Held</th>
                    <th>Type</th>
                    <th>Owner</th>
                    <th class="right">Balance</th>
                    <th class="right">Updated</th>
                  </tr>
                </thead>
                <tbody>
                  {''.join(rows_html)}
                </tbody>
              </table>
            </div>
            """
        )

    other_accts = [a for a in active_accounts if int(a["id"]) not in seen_ids]
    if other_accts:
        rows_html = []
        for a in other_accts:
            rows_html.append(
                f"""
                <tr>
                  <td class="strong">{e(a["name"])}</td>
                  <td>{e(a["where_held"])}</td>
                  <td>{e(a.get("account_type") or "Other")}</td>
                  <td>{e(a.get("owner") or "Joint")}</td>
                  <td class="num right">{e(_fmt_money(a.get("current_balance")))}</td>
                  <td class="mono muted right">{e(a.get("latest_balance_date") or "—")}</td>
                </tr>
                """
            )
        account_sections_html.append(
            f"""
            <div class="group-block">
              <div class="group-bar"><span>Other Accounts ({len(other_accts)})</span><span></span></div>
              <table>
                <thead><tr><th>Account</th><th>Where It Is Held</th><th>Type</th><th>Owner</th><th class="right">Balance</th><th class="right">Updated</th></tr></thead>
                <tbody>{''.join(rows_html)}</tbody>
              </table>
            </div>
            """
        )

    hidden_note_html = ""
    if hidden_accounts:
        h_items = ", ".join(f"{e(a['name'])} ({e(a['where_held'])})" for a in hidden_accounts)
        hidden_note_html = f'<p class="muted" style="margin-top:10px;font-size:12.5px;"><strong>Hidden accounts archived in CSVs:</strong> {h_items}</p>'

    # Build Recurring Bills & Subscriptions table
    recurring_rows_html: List[str] = []
    for b in active_bills:
        pay_badge = (
            '<span class="pill pill-ok">Autopay</span>'
            if b.get("is_autopay")
            else '<span class="pill pill-warn">Manual Pay</span>'
        )
        kind_label = "Subscription" if b.get("is_subscription") else "Bill"
        next_due = b.get("next_due_date") or "—"
        recurring_rows_html.append(
            f"""
            <tr>
              <td>
                <div class="strong">{e(b["name"])}</div>
                <div class="sub">{kind_label} · {e(b.get("category_name") or "Uncategorized")}</div>
              </td>
              <td>
                <div>{e(b.get("occurrence_label") or "Monthly")}</div>
                <div class="sub">Next due: <span class="mono">{e(next_due)}</span></div>
              </td>
              <td>{pay_badge}</td>
              <td>
                <div>{e(b["payment_account_label"])}</div>
                <div class="sub">{e(b["payment_institution"])}</div>
              </td>
              <td class="num right strong">{e(_fmt_money(b.get("expected_amount")))}</td>
              <td class="num right muted">{e(_fmt_money(b.get("monthly_equivalent")))}/mo</td>
            </tr>
            """
        )

    manual_callout_html = ""
    if manual_pay_bills:
        m_names = ", ".join(f"<strong>{e(b['name'])}</strong> ({e(b.get('occurrence_label') or 'Monthly')})" for b in manual_pay_bills)
        manual_callout_html = f"""
        <div class="callout warn">
          <strong>Action Needed — Bills NOT on Autopay ({len(manual_pay_bills)}):</strong><br/>
          {m_names}
        </div>
        """

    # Build Budget Categories summary
    budget_cat_items = []
    for cr in cat_rows:
        planned = cr["planned_amount"]
        planned_txt = f" · {_fmt_money(planned)}/mo" if planned is not None and float(planned) > 0 else ""
        budget_cat_items.append(
            f'<span class="cat-chip"><strong>{e(cr["group_name"])}:</strong> {e(cr["name"])}{e(planned_txt)}</span>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Household Financial Guide — {e(day_str)}</title>
  <style>
    :root {{
      --bg: #f6f4f0;
      --surface: #ffffff;
      --ink: #1c1b18;
      --ink-2: #524f49;
      --muted: #78746c;
      --border: #e5e1d8;
      --accent: #1d5b4c;
      --pos: #157347;
      --neg: #b42318;
      --warn-bg: #fff7ed;
      --warn-ink: #9a3412;
      --ok-bg: #ecfdf3;
      --ok-ink: #067647;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 28px 18px 56px;
      background: var(--bg);
      color: var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.5;
      font-size: 14px;
    }}
    .wrap {{ max-width: 960px; margin: 0 auto; }}
    header {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 24px 26px;
      margin-bottom: 18px;
    }}
    h1 {{ margin: 0 0 6px; font-size: 24px; letter-spacing: -0.02em; }}
    h2 {{ margin: 0 0 10px; font-size: 17px; letter-spacing: -0.01em; }}
    h3 {{ margin: 14px 0 6px; font-size: 14.5px; }}
    p {{ margin: 0 0 10px; }}
    a {{ color: var(--accent); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .lead {{ color: var(--ink-2); font-size: 14px; margin-bottom: 14px; }}
    .meta {{ font-size: 12px; color: var(--muted); }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-top: 16px;
    }}
    .kpi {{
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 14px;
    }}
    .kpi-label {{ font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); font-weight: 700; }}
    .kpi-val {{ font-size: 22px; font-weight: 800; margin-top: 4px; font-variant-numeric: tabular-nums; }}
    section {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 22px 24px;
      margin-bottom: 18px;
    }}
    .group-block {{ margin-top: 14px; border: 1px solid var(--border); border-radius: 12px; overflow: hidden; }}
    .group-bar {{
      display: flex; justify-content: space-between; align-items: center;
      background: var(--bg); padding: 9px 14px; font-weight: 700; font-size: 13px;
      border-bottom: 1px solid var(--border);
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{
      text-align: left; padding: 8px 12px; font-size: 11px; text-transform: uppercase;
      letter-spacing: 0.04em; color: var(--muted); border-bottom: 1px solid var(--border);
      background: #faf9f6;
    }}
    td {{ padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    tr:last-child td {{ border-bottom: none; }}
    .right {{ text-align: right; }}
    .num {{ font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
    .strong {{ font-weight: 700; }}
    .muted {{ color: var(--muted); }}
    .sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
    .pos {{ color: var(--pos); font-weight: 700; }}
    .neg {{ color: var(--neg); font-weight: 700; }}
    .pill {{
      display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 700; white-space: nowrap;
    }}
    .pill-ok {{ background: var(--ok-bg); color: var(--ok-ink); }}
    .pill-warn {{ background: var(--warn-bg); color: var(--warn-ink); }}
    .callout {{
      padding: 12px 14px; border-radius: 10px; font-size: 13px; margin: 12px 0;
      border: 1px solid var(--border); background: var(--bg);
    }}
    .callout.warn {{ background: var(--warn-bg); color: var(--warn-ink); border-color: #fed7aa; }}
    .steps {{ padding-left: 20px; margin: 8px 0 12px; }}
    .steps li {{ margin-bottom: 6px; }}
    .cat-list {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }}
    .cat-chip {{
      font-size: 12px; padding: 4px 10px; border-radius: 999px;
      background: var(--bg); border: 1px solid var(--border);
    }}
    .print-btn {{
      float: right; padding: 7px 14px; border-radius: 8px; border: 1px solid var(--border);
      background: var(--surface); cursor: pointer; font-weight: 600; font-size: 12.5px;
    }}
    @media print {{
      body {{ background: #fff; padding: 0; font-size: 12px; }}
      section, header {{ border: none; border-bottom: 1px solid #ddd; border-radius: 0; padding: 14px 0; page-break-inside: avoid; }}
      .print-btn {{ display: none; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <button class="print-btn" onclick="window.print()">Print / Save PDF</button>
      <h1>Household Financial Guide</h1>
      <p class="lead">
        Everything you need in one place: every financial account and where it is held, every recurring bill &amp; subscription, our monthly budget categories, and step-by-step instructions to continue tracking our finances in <strong>Monarch Money</strong> or <strong>Quicken Simplifi</strong>.
      </p>
      <div class="meta">Snapshot date: <strong>{e(day_str)}</strong> · Generated {e(generated_pretty)} by Sol Household Budget</div>
      <div class="kpi-grid">
        <div class="kpi">
          <div class="kpi-label">Net Worth</div>
          <div class="kpi-val {'pos' if net_worth >= 0 else 'neg'}">{e(_fmt_money(net_worth))}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Total Assets</div>
          <div class="kpi-val pos">{e(_fmt_money(total_assets))}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Total Liabilities</div>
          <div class="kpi-val neg">{e(_fmt_money(-total_liabilities if total_liabilities else 0.0))}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Recurring Bills / Mo</div>
          <div class="kpi-val">{e(_fmt_money(monthly_recurring_total))}</div>
        </div>
      </div>
    </header>

    <section>
      <h2>1. All Accounts &amp; Where They Are Held ({len(active_accounts)} Active)</h2>
      <p class="muted">
        Every bank, credit card, investment, loan, and property account in our household. A spreadsheet version is also saved alongside this file as <span class="mono">{e(acct_csv_name)}</span>.
      </p>
      {''.join(account_sections_html) if account_sections_html else '<p class="muted">No accounts recorded yet.</p>'}
      {hidden_note_html}
    </section>

    <section>
      <h2>2. All Recurring Bills &amp; Subscriptions ({len(active_bills)} Active)</h2>
      <p class="muted">
        Estimated total: <strong>{e(_fmt_money(monthly_recurring_total))}/month</strong> ({e(_fmt_money(annual_recurring_total))}/year). A spreadsheet copy is saved as <span class="mono">{e(rec_csv_name)}</span>.
      </p>
      {manual_callout_html}
      {f'''
      <div class="group-block">
        <table>
          <thead>
            <tr>
              <th>Bill / Subscription</th>
              <th>Schedule &amp; Next Due</th>
              <th>Payment</th>
              <th>Paid From</th>
              <th class="right">Amount</th>
              <th class="right">Est. Monthly</th>
            </tr>
          </thead>
          <tbody>
            {''.join(recurring_rows_html)}
          </tbody>
        </table>
      </div>
      ''' if recurring_rows_html else '<p class="muted">No active recurring bills or subscriptions recorded yet.</p>'}
    </section>

    <section>
      <h2>3. How to Continue in Monarch Money or Quicken Simplifi</h2>
      <p class="muted">
        You do <strong>not</strong> need to maintain our self-hosted Home Assistant app if you prefer a standard commercial app. Every transaction and historical balance is already exported in this same backup folder in both Monarch Money and Quicken Simplifi formats:
      </p>

      <h3>Option A — Continue in Monarch Money (Easiest All-in-One)</h3>
      <ol class="steps">
        <li>Create an account at <strong>monarchmoney.com</strong> and link each bank/card listed in Section 1 above.</li>
        <li>Open <span class="mono">{e(monarch_zip_name)}</span> in this Google Drive folder.</li>
        <li>To import transaction history, upload <span class="mono">All_Accounts_Transactions.csv</span> (or upload individual files from the <span class="mono">Accounts/</span> folder into each matching account).</li>
        <li>To keep our historical Net Worth chart, upload <span class="mono">All_Accounts_Balances.csv</span> (or individual files from <span class="mono">Balances/</span>) under Monarch’s <em>Upload Balance History</em> option.</li>
        <li>Use Section 2 above to verify your recurring bills and autopay dates inside Monarch’s <em>Recurring</em> tab.</li>
      </ol>

      <h3>Option B — Continue in Quicken Simplifi</h3>
      <ol class="steps">
        <li>Create an account at <strong>simplifi.quicken.com</strong> and connect our banks from Section 1.</li>
        <li>Open <span class="mono">{e(simplifi_zip_name)}</span> in this Google Drive folder.</li>
        <li>Inside <span class="mono">Accounts/</span>, there is one ready-to-import CSV per account matching Simplifi’s exact 7-column template (<span class="mono">Date,Payee,Amount,Category,Tags,Notes,Check_No</span> with <span class="mono">M/D/YY</span> dates). Open each account in the Simplifi Web App → <em>⋮ → Import Transactions</em> and upload its matching file.</li>
        <li>To restore historical Net Worth &amp; investment graphs in Simplifi, open each account → <em>⋮ → Import Transactions → Import Historical Balance</em> and upload its matching <span class="mono">Date,Amount</span> CSV from the <span class="mono">Balances/</span> folder.</li>
      </ol>

      <h3>Option C — Keep Using Sol (Home Assistant)</h3>
      <ol class="steps">
        <li>If you ever reinstall Sol on a new machine, open <strong>Sol → Settings → Exports &amp; Backups</strong>, tap <strong>Restore .backup / .db</strong>, and select <span class="mono">{e(sol_backup_name)}</span> from this folder. Everything (accounts, history, rules, recurring bills, and settings) comes back intact.</li>
      </ol>
    </section>

    <section>
      <h2>4. Monthly Budget Categories ({e(cur_month)})</h2>
      <p class="muted">Our household spending categories and any planned monthly targets:</p>
      <div class="cat-list">
        {''.join(budget_cat_items) if budget_cat_items else '<span class="muted">No categories configured yet.</span>'}
      </div>
    </section>
  </div>
</body>
</html>
"""


def build_family_financial_guide_pdf(
    conn: sqlite3.Connection,
    backup_date: Optional[str] = None,
    use_latest_filenames: bool = False,
) -> bytes:
    """
    Generates a clean, print-ready PDF version of the Household Financial Guide using
    ReportLab so it previews natively on both desktop and mobile in Google Drive.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    today_d = date.fromisoformat(backup_date) if backup_date else date.today()
    day_str = today_d.isoformat()
    generated_pretty = datetime.now().strftime("%B %d, %Y at %I:%M %p")

    acct_csv_name = "Accounts-Directory-Latest.csv" if use_latest_filenames else f"Accounts-Directory-{day_str}.csv"
    rec_csv_name = "Recurring-Bills-and-Subscriptions-Latest.csv" if use_latest_filenames else f"Recurring-Bills-and-Subscriptions-{day_str}.csv"
    monarch_zip_name = "Monarch-Money-Export-Latest.zip" if use_latest_filenames else f"sol-monarch-{day_str}.zip"
    simplifi_zip_name = "Quicken-Simplifi-Export-Latest.zip" if use_latest_filenames else f"sol-simplifi-{day_str}.zip"
    sol_backup_name = "Sol-Full-Backup-Latest.backup" if use_latest_filenames else f"sol-{day_str}.backup"

    all_accounts = _load_accounts_directory(conn)
    active_accounts = [a for a in all_accounts if not a.get("is_hidden")]
    hidden_accounts = [a for a in all_accounts if a.get("is_hidden")]

    total_assets = round(
        sum(float(a["current_balance"]) for a in active_accounts if a.get("current_balance") is not None and float(a["current_balance"]) > 0),
        2,
    )
    total_liabilities = round(
        sum(abs(float(a["current_balance"])) for a in active_accounts if a.get("current_balance") is not None and float(a["current_balance"]) < 0),
        2,
    )
    net_worth = round(total_assets - total_liabilities, 2)

    all_bills = _load_recurring_directory(conn, ref_date=today_d)
    active_bills = [b for b in all_bills if b.get("is_active")]
    manual_pay_bills = [b for b in active_bills if not b.get("is_autopay")]
    monthly_recurring_total = round(sum(float(b.get("monthly_equivalent") or 0) for b in active_bills), 2)
    annual_recurring_total = round(monthly_recurring_total * 12.0, 2)

    cur_month = today_d.strftime("%Y-%m")
    cat_rows = conn.execute(
        """
        SELECT
            c.group_name,
            c.name,
            c.include_in_budget,
            mb.planned_amount
        FROM categories c
        LEFT JOIN monthly_budgets mb
            ON mb.scope_type = 'category' AND mb.category_id = c.id AND mb.month = ?
        WHERE c.budget_bucket NOT IN ('transfer', 'ignored')
        ORDER BY c.include_in_budget DESC, c.group_name ASC, c.sort_order ASC, c.name ASC
        """,
        (cur_month,),
    ).fetchall()

    # Palette matching Sol's calm stone/forest aesthetic
    c_ink = colors.HexColor("#1C1B18")
    c_ink2 = colors.HexColor("#524F49")
    c_muted = colors.HexColor("#78746C")
    c_bg = colors.HexColor("#F6F4F0")
    c_header_bg = colors.HexColor("#EFECE5")
    c_border = colors.HexColor("#DDD8CE")
    c_accent = colors.HexColor("#1D5B4C")
    c_warn_bg = colors.HexColor("#FFF7ED")
    c_warn_border = colors.HexColor("#FDBA74")
    c_warn_ink = colors.HexColor("#9A3412")
    c_ok_ink = colors.HexColor("#067647")

    e = html.escape
    styles = getSampleStyleSheet()
    s_title = ParagraphStyle("SolTitle", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=c_ink, spaceAfter=4)
    s_lead = ParagraphStyle("SolLead", parent=styles["Normal"], fontName="Helvetica", fontSize=9.5, leading=13.5, textColor=c_ink2, spaceAfter=4)
    s_meta = ParagraphStyle("SolMeta", parent=styles["Normal"], fontName="Helvetica", fontSize=8.5, leading=11, textColor=c_muted, spaceAfter=10)
    s_h2 = ParagraphStyle("SolH2", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=c_ink, spaceBefore=14, spaceAfter=4)
    s_h3 = ParagraphStyle("SolH3", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=c_accent, spaceBefore=9, spaceAfter=3)
    s_body = ParagraphStyle("SolBody", parent=styles["Normal"], fontName="Helvetica", fontSize=9, leading=13, textColor=c_ink2, spaceAfter=5)
    s_step = ParagraphStyle("SolStep", parent=styles["Normal"], fontName="Helvetica", fontSize=9, leading=13, textColor=c_ink, leftIndent=14, firstLineIndent=-10, spaceAfter=3)
    s_th = ParagraphStyle("SolTH", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=c_muted)
    s_th_r = ParagraphStyle("SolTHR", parent=s_th, alignment=2)
    s_cell = ParagraphStyle("SolCell", parent=styles["Normal"], fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=c_ink)
    s_cell_r = ParagraphStyle("SolCellR", parent=s_cell, alignment=2)
    s_sub = ParagraphStyle("SolSub", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, leading=10, textColor=c_muted)
    s_kpi_lbl = ParagraphStyle("SolKpiLbl", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=c_muted)
    s_kpi_val = ParagraphStyle("SolKpiVal", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14, leading=18, textColor=c_ink)
    s_grp_l = ParagraphStyle("SolGrpL", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=c_ink)
    s_grp_r = ParagraphStyle("SolGrpR", parent=s_grp_l, alignment=2)
    s_warn = ParagraphStyle("SolWarn", parent=styles["Normal"], fontName="Helvetica", fontSize=8.8, leading=12.5, textColor=c_warn_ink)

    buf = io.BytesIO()
    page_w = letter[0] - 1.0 * inch
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=0.5 * inch,
        rightMargin=0.5 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.6 * inch,
        title=f"Household Financial Guide - {day_str}",
        author="Sol Household Budget",
    )

    def _draw_footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setStrokeColor(c_border)
        canvas.setLineWidth(0.5)
        canvas.line(0.5 * inch, 0.45 * inch, letter[0] - 0.5 * inch, 0.45 * inch)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(c_muted)
        canvas.drawString(0.5 * inch, 0.30 * inch, f"Household Financial Guide  |  Snapshot {day_str}  |  Sol Household Budget")
        canvas.drawRightString(letter[0] - 0.5 * inch, 0.30 * inch, f"Page {doc_obj.page}")
        canvas.restoreState()

    story: List[Any] = []

    # Header
    story.append(Paragraph("Household Financial Guide", s_title))
    story.append(
        Paragraph(
            "Everything you need in one place: every financial account and where it is held, every recurring bill "
            "&amp; subscription, our monthly budget categories, and step-by-step instructions to continue tracking "
            "our finances in <b>Monarch Money</b>, <b>Quicken Simplifi</b>, or <b>Sol</b>.",
            s_lead,
        )
    )
    story.append(Paragraph(f"Snapshot date: <b>{e(day_str)}</b>  ·  Generated {e(generated_pretty)} by Sol Household Budget", s_meta))

    # 4-Column KPI Summary Cards
    nw_color = "#157347" if net_worth >= 0 else "#B42318"
    kpi_data = [
        [
            [Paragraph("NET WORTH", s_kpi_lbl), Paragraph(f'<font color="{nw_color}">{e(_fmt_money(net_worth))}</font>', s_kpi_val)],
            [Paragraph("TOTAL ASSETS", s_kpi_lbl), Paragraph(f'<font color="#157347">{e(_fmt_money(total_assets))}</font>', s_kpi_val)],
            [Paragraph("TOTAL LIABILITIES", s_kpi_lbl), Paragraph(f'<font color="#B42318">{e(_fmt_money(-total_liabilities if total_liabilities else 0.0))}</font>', s_kpi_val)],
            [Paragraph("RECURRING / MO", s_kpi_lbl), Paragraph(e(_fmt_money(monthly_recurring_total)), s_kpi_val)],
        ]
    ]
    kpi_tbl = Table(kpi_data, colWidths=[page_w / 4.0] * 4)
    kpi_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), c_bg),
                ("BOX", (0, 0), (-1, -1), 0.75, c_border),
                ("INNERGRID", (0, 0), (-1, -1), 0.75, c_border),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story.append(kpi_tbl)
    story.append(Spacer(1, 8))

    # Section 1: All Accounts
    story.append(Paragraph(f"1. All Accounts &amp; Where They Are Held ({len(active_accounts)} Active)", s_h2))
    story.append(
        Paragraph(
            f"Every bank, credit card, investment, loan, and property account in our household. "
            f"A spreadsheet version is also saved alongside this file as <font name='Courier'>{e(acct_csv_name)}</font>.",
            s_body,
        )
    )

    acct_col_widths = [page_w * 0.27, page_w * 0.25, page_w * 0.14, page_w * 0.09, page_w * 0.14, page_w * 0.11]
    seen_ids: set[int] = set()

    def _append_account_group(group_title: str, grp_accts: List[Dict[str, Any]], grp_sum: Optional[float]):
        grp_header = Table(
            [[Paragraph(f"{e(group_title)} ({len(grp_accts)})", s_grp_l), Paragraph(e(_fmt_money(grp_sum)) if grp_sum is not None else "", s_grp_r)]],
            colWidths=[page_w * 0.75, page_w * 0.25],
        )
        grp_header.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_header_bg),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        rows: List[List[Any]] = [
            [
                Paragraph("ACCOUNT", s_th),
                Paragraph("WHERE IT IS HELD", s_th),
                Paragraph("TYPE", s_th),
                Paragraph("OWNER", s_th),
                Paragraph("BALANCE", s_th_r),
                Paragraph("UPDATED", s_th_r),
            ]
        ]
        for a in grp_accts:
            mask_txt = f" <font color='#78746C' name='Courier'>..{e(str(a['mask']))}</font>" if a.get("mask") else ""
            acct_cell = f"<b>{e(a['name'])}</b>{mask_txt}"
            if a.get("details_note"):
                acct_cell += f"<br/><font size='7.2' color='#78746C'>{e(a['details_note'])}</font>"
            where_cell = f"<b>{e(a['where_held'])}</b><br/><font size='7.2' color='#78746C'>{e(a['sync_source'])} · {e(a['schedule_label'])}</font>"
            bal_val = a.get("current_balance")
            bal_str = e(_fmt_money(bal_val))
            if bal_val is not None and float(bal_val) > 0:
                bal_html = f"<b><font color='#157347'>{bal_str}</font></b>"
            elif bal_val is not None and float(bal_val) < 0:
                bal_html = f"<b><font color='#B42318'>{bal_str}</font></b>"
            else:
                bal_html = bal_str
            rows.append(
                [
                    Paragraph(acct_cell, s_cell),
                    Paragraph(where_cell, s_cell),
                    Paragraph(e(ACCOUNT_TYPE_LABELS.get(a.get("account_type") or "", a.get("account_type") or "")), s_cell),
                    Paragraph(e(a.get("owner") or "Joint"), s_cell),
                    Paragraph(bal_html, s_cell_r),
                    Paragraph(f"<font name='Courier' size='7.5' color='#78746C'>{e(a.get('latest_balance_date') or '—')}</font>", s_cell_r),
                ]
            )
        tbl = Table(rows, colWidths=acct_col_widths, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), c_bg),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, c_border),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(Spacer(1, 5))
        if len(grp_accts) <= 8:
            story.append(KeepTogether([grp_header, tbl]))
        else:
            story.append(grp_header)
            story.append(tbl)

    for group_title, type_set in ACCOUNT_GROUP_ORDER:
        grp_accts = [a for a in active_accounts if (a.get("account_type") or "") in type_set]
        if not grp_accts:
            continue
        for a in grp_accts:
            seen_ids.add(int(a["id"]))
        grp_sum = sum(float(a["current_balance"] or 0.0) for a in grp_accts)
        _append_account_group(group_title, grp_accts, grp_sum)

    other_accts = [a for a in active_accounts if int(a["id"]) not in seen_ids]
    if other_accts:
        _append_account_group("Other Accounts", other_accts, None)
    if not active_accounts:
        story.append(Paragraph("No accounts recorded yet.", s_body))
    if hidden_accounts:
        h_items = ", ".join(f"{e(a['name'])} ({e(a['where_held'])})" for a in hidden_accounts)
        story.append(Spacer(1, 4))
        story.append(Paragraph(f"<b>Hidden accounts archived in CSVs:</b> {h_items}", s_sub))

    # Section 2: Recurring Bills & Subscriptions
    story.append(Paragraph(f"2. All Recurring Bills &amp; Subscriptions ({len(active_bills)} Active)", s_h2))
    story.append(
        Paragraph(
            f"Estimated total: <b>{e(_fmt_money(monthly_recurring_total))}/month</b> "
            f"({e(_fmt_money(annual_recurring_total))}/year). "
            f"A spreadsheet copy is saved as <font name='Courier'>{e(rec_csv_name)}</font>.",
            s_body,
        )
    )

    if manual_pay_bills:
        m_names = ", ".join(f"<b>{e(b['name'])}</b> ({e(b.get('occurrence_label') or 'Monthly')})" for b in manual_pay_bills)
        callout = Table(
            [[Paragraph(f"<b>Action Needed — Bills NOT on Autopay ({len(manual_pay_bills)}):</b><br/>{m_names}", s_warn)]],
            colWidths=[page_w],
        )
        callout.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), c_warn_bg),
                    ("BOX", (0, 0), (-1, -1), 0.75, c_warn_border),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                ]
            )
        )
        story.append(Spacer(1, 3))
        story.append(callout)
        story.append(Spacer(1, 6))

    if active_bills:
        rec_col_widths = [page_w * 0.25, page_w * 0.20, page_w * 0.12, page_w * 0.20, page_w * 0.11, page_w * 0.12]
        rec_rows: List[List[Any]] = [
            [
                Paragraph("BILL / SUBSCRIPTION", s_th),
                Paragraph("SCHEDULE &amp; NEXT DUE", s_th),
                Paragraph("PAYMENT", s_th),
                Paragraph("PAID FROM", s_th),
                Paragraph("AMOUNT", s_th_r),
                Paragraph("EST. MONTHLY", s_th_r),
            ]
        ]
        for b in active_bills:
            kind_label = "Subscription" if b.get("is_subscription") else "Bill"
            next_due = b.get("next_due_date") or "—"
            pay_html = (
                f"<b><font color='{c_ok_ink.hexval()}'>Autopay</font></b>"
                if b.get("is_autopay")
                else f"<b><font color='{c_warn_ink.hexval()}'>Manual Pay</font></b>"
            )
            rec_rows.append(
                [
                    Paragraph(f"<b>{e(b['name'])}</b><br/><font size='7.2' color='#78746C'>{kind_label} · {e(b.get('category_name') or 'Uncategorized')}</font>", s_cell),
                    Paragraph(f"{e(b.get('occurrence_label') or 'Monthly')}<br/><font size='7.2' color='#78746C'>Next: {e(next_due)}</font>", s_cell),
                    Paragraph(pay_html, s_cell),
                    Paragraph(f"{e(b['payment_account_label'])}<br/><font size='7.2' color='#78746C'>{e(b['payment_institution'])}</font>", s_cell),
                    Paragraph(f"<b>{e(_fmt_money(b.get('expected_amount')))}</b>", s_cell_r),
                    Paragraph(f"<font color='#78746C'>{e(_fmt_money(b.get('monthly_equivalent')))}/mo</font>", s_cell_r),
                ]
            )
        rec_tbl = Table(rec_rows, colWidths=rec_col_widths, repeatRows=1)
        rec_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), c_bg),
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, c_border),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(rec_tbl)
    else:
        story.append(Paragraph("No active recurring bills or subscriptions recorded yet.", s_body))

    # Section 3: How to Continue
    story.append(Paragraph("3. How to Continue in Monarch Money, Quicken Simplifi, or Sol", s_h2))
    story.append(
        Paragraph(
            "You do <b>not</b> need to maintain our self-hosted Home Assistant app if you prefer a standard commercial app. "
            "Every transaction and historical balance is already exported in this same Google Drive folder in both "
            "Monarch Money and Quicken Simplifi formats:",
            s_body,
        )
    )
    story.append(Paragraph("Option A — Continue in Monarch Money (Easiest All-in-One)", s_h3))
    for idx, step in enumerate(
        [
            "Create an account at <b>monarchmoney.com</b> and link each bank/card listed in Section 1 above.",
            f"Open <font name='Courier'>{e(monarch_zip_name)}</font> in this Google Drive folder.",
            "To import transaction history, upload <font name='Courier'>All_Accounts_Transactions.csv</font> (or individual files from the <font name='Courier'>Accounts/</font> folder into each matching account).",
            "To keep our historical Net Worth chart, upload <font name='Courier'>All_Accounts_Balances.csv</font> (or files from <font name='Courier'>Balances/</font>) under Monarch's <i>Upload Balance History</i> option.",
            "Use Section 2 above to verify recurring bills and autopay dates inside Monarch's <i>Recurring</i> tab.",
        ],
        start=1,
    ):
        story.append(Paragraph(f"{idx}. {step}", s_step))

    story.append(Paragraph("Option B — Continue in Quicken Simplifi", s_h3))
    for idx, step in enumerate(
        [
            "Create an account at <b>simplifi.quicken.com</b> and connect our banks from Section 1.",
            f"Open <font name='Courier'>{e(simplifi_zip_name)}</font> in this Google Drive folder.",
            "Inside <font name='Courier'>Accounts/</font>, there is one ready-to-import CSV per account matching Simplifi's exact 7-column template (<font name='Courier'>Date,Payee,Amount,Category,Tags,Notes,Check_No</font> with <font name='Courier'>M/D/YY</font> dates). Open each account in the Simplifi Web App → <i>Import Transactions</i> and upload its matching file.",
            "To restore historical Net Worth &amp; investment graphs, open each account → <i>Import Transactions → Import Historical Balance</i> and upload its matching <font name='Courier'>Date,Amount</font> CSV from <font name='Courier'>Balances/</font>.",
        ],
        start=1,
    ):
        story.append(Paragraph(f"{idx}. {step}", s_step))

    story.append(Paragraph("Option C — Keep Using Sol (Home Assistant)", s_h3))
    story.append(
        Paragraph(
            f"1. If you ever reinstall Sol on a new machine, open <b>Sol → Settings → Exports &amp; Backups</b>, "
            f"tap <b>Restore .backup / .db</b>, and select <font name='Courier'>{e(sol_backup_name)}</font> from this folder. "
            "Everything (accounts, history, rules, recurring bills, and settings) comes back intact.",
            s_step,
        )
    )

    # Section 4: Monthly Budget Categories
    story.append(Paragraph(f"4. Monthly Budget Categories ({e(cur_month)})", s_h2))
    story.append(Paragraph("Our household spending categories and any planned monthly targets:", s_body))
    if cat_rows:
        cat_by_group: Dict[str, List[str]] = {}
        for cr in cat_rows:
            planned = cr["planned_amount"]
            planned_txt = f" ({_fmt_money(planned)}/mo)" if planned is not None and float(planned) > 0 else ""
            cat_by_group.setdefault(cr["group_name"] or "Other", []).append(f"{cr['name']}{planned_txt}")
        cat_table_rows = []
        for grp_name, items in cat_by_group.items():
            cat_table_rows.append(
                [
                    Paragraph(f"<b>{e(grp_name)}</b>", s_cell),
                    Paragraph(e(", ".join(items)), s_cell),
                ]
            )
        cat_tbl = Table(cat_table_rows, colWidths=[page_w * 0.25, page_w * 0.75])
        cat_tbl.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.6, c_border),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.4, c_border),
                    ("BACKGROUND", (0, 0), (0, -1), c_bg),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.append(cat_tbl)
    else:
        story.append(Paragraph("No categories configured yet.", s_body))

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()

