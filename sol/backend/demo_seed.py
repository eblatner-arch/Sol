import sqlite3
from datetime import date, timedelta
from typing import Any, Dict

from .budget_service import upsert_monthly_budget
from .db import seed_default_categories


def seed_sample_household(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Populates a realistic two-person household ledger (Joint Checking, Amex Gold, HYSA,
    Manual 401k, Mortgage) across the past 4 months to showcase:
    - Top Bills & Subscriptions (including Netflix under Entertainment > Streaming & Subscriptions)
    - Group Budgets (Food -> Groceries + Restaurants) vs Subcategory Budgets (Auto, Health)
    - Reports including Netflix in Entertainment while Budget excludes bills from category bars
    - Multi-month Net Worth snapshots & Ordered Categorization Rules
    """
    existing_accts = conn.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()["cnt"]
    if existing_accts > 0:
        return {"seeded": False, "message": "Accounts already exist. Reset data first if you want a fresh demo."}

    seed_default_categories(conn, include_in_budget=1)

    today = date.today()
    cur_month = today.strftime("%Y-%m")

    # Lookup seeded categories
    cats = {
        (r["group_name"], r["name"]): int(r["id"])
        for r in conn.execute("SELECT id, group_name, name FROM categories").fetchall()
    }
    groups = {
        r["name"]: int(r["id"])
        for r in conn.execute("SELECT id, name FROM category_groups").fetchall()
    }

    # Create Manual / Sample Institutions
    cur = conn.execute(
        "INSERT INTO institutions (provider, name, status, last_synced_at) VALUES ('manual', 'Chase Household (CSV / Ready for Plaid)', 'ok', datetime('now'))"
    )
    chase_inst = int(cur.lastrowid)

    cur = conn.execute(
        "INSERT INTO institutions (provider, name, status) VALUES ('manual', 'Fidelity & Vanguard (Monthly Check-In)', 'ok')"
    )
    fidelity_inst = int(cur.lastrowid)

    # Create Accounts
    accts_spec = [
        (chase_inst, "Joint Checking", "2841", "checking", "transactions", "daily", 1, "Joint"),
        (chase_inst, "Household Card (Sapphire)", "9014", "credit", "transactions", "daily", 1, "Joint"),
        (chase_inst, "High-Yield Emergency Savings", "5502", "savings", "balance_only", "monthly", 1, "Joint"),
        (fidelity_inst, "Retirement 401(k) — Combined", "7710", "investment", "balance_only", "manual", 1, "Joint"),
        (fidelity_inst, "Home Mortgage", "1108", "loan", "balance_only", "manual", 1, "Joint"),
        (fidelity_inst, "Primary Residence Est.", None, "asset", "balance_only", "manual", 1, "Joint"),
    ]
    acct_ids = {}
    for inst_id, name, mask, atype, tmode, scad, sday, owner in accts_spec:
        c = conn.execute(
            """
            INSERT INTO accounts (institution_id, name, mask, account_type, tracking_mode, sync_cadence, sync_day, owner)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (inst_id, name, mask, atype, tmode, scad, sday, owner),
        )
        acct_ids[name] = int(c.lastrowid)

    # Configure Recurring Top Bills & Subscriptions
    bills_spec = [
        ("Home Mortgage", 2450.00, 1, cats.get(("Housing", "Mortgage & Rent")), acct_ids["Joint Checking"], r"MORTGAGE|ROCKET MTG", 1, 0, 10),
        ("City Electric & Gas", 185.00, 8, cats.get(("Housing", "Utilities (Electric, Water, Gas)")), acct_ids["Joint Checking"], r"PACIFIC GAS|CITY ELECTRIC", 1, 0, 20),
        ("Fiber Gigabit Internet", 75.00, 12, cats.get(("Housing", "Internet & Phone")), acct_ids["Household Card (Sapphire)"], r"FIBER INTERNET|GOOGLE FIBER|AT&T FIBER", 1, 0, 30),
        ("Auto Insurance (2 Cars)", 164.00, 15, cats.get(("Auto & Transport", "Auto Insurance")), acct_ids["Household Card (Sapphire)"], r"GEICO|PROGRESSIVE|STATE FARM", 1, 0, 40),
        ("Netflix Standard", 15.99, 5, cats.get(("Entertainment", "Streaming & Subscriptions")), acct_ids["Household Card (Sapphire)"], r"NETFLIX", 1, 1, 50),
        ("Spotify Duo", 16.99, 11, cats.get(("Entertainment", "Streaming & Subscriptions")), acct_ids["Household Card (Sapphire)"], r"SPOTIFY", 1, 1, 60),
        ("Climbing Gym Membership", 88.00, 18, cats.get(("Health & Wellness", "Fitness & Gym")), acct_ids["Household Card (Sapphire)"], r"BOULDERING GYM|CLIMBING GYM", 1, 1, 70),
    ]
    bill_ids = {}
    for bname, amt, dday, cid, aid, rgx, auto, is_sub, sorder in bills_spec:
        c = conn.execute(
            """
            INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, is_autopay, is_subscription, sort_order)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (bname, amt, dday, cid, aid, rgx, auto, is_sub, sorder),
        )
        bill_ids[bname] = int(c.lastrowid)

    # Seed Ordered Categorization Rules
    rules_spec = [
        (10, r"TRADER JOE|WHOLE FOODS|SAFEWAY|COSTCO WHSE", "Groceries", cats.get(("Food", "Groceries")), None, None),
        (20, r"CHIPOTLE|SWEETGREEN|OSTERIA|SUSHI|TAQUERIA", None, cats.get(("Food", "Restaurants")), None, None),
        (30, r"BLUE BOTTLE|STARBUCKS|VERVE COFFEE", None, cats.get(("Food", "Coffee & Cafes")), None, None),
        (40, r"NETFLIX", "Netflix", cats.get(("Entertainment", "Streaming & Subscriptions")), 1, bill_ids["Netflix Standard"]),
        (50, r"SHELL OIL|CHEVRON|TESLA SUPERCHARGER", None, cats.get(("Auto & Transport", "Gas & EV Charging")), None, None),
        (60, r"AUTOPAY PYMT|CREDIT CARD PAYMENT", "Credit Card Payment", cats.get(("Transfers & Ignored", "Credit Card Payment")), None, None),
    ]
    for prio, rgx, clean_m, cid, is_b, bid in rules_spec:
        is_tr = 1 if clean_m == "Credit Card Payment" else None
        conn.execute(
            """
            INSERT INTO rules (priority, match_merchant_regex, set_merchant, set_category_id, set_is_bill, set_bill_id, set_is_transfer, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (prio, rgx, clean_m, cid, is_b, bid, is_tr),
        )

    # Seed Monthly Budgets (Group Budgets + Subcategory Budgets)
    # Food -> Group Budget ($950 Flex covering Groceries + Restaurants + Coffee)
    # Entertainment -> Group Budget ($160 Flex — Netflix & Spotify are in Bills/Subs above, NOT counted here!)
    # Shopping & Household -> Group Budget ($400 Flex)
    # Auto & Transport -> Subcategory Budget (Gas & EV $180 Flex, Parking & Transit $60 Flex)
    # Health & Wellness -> Subcategory Budget (Medical $90 Flex, Personal Care $70 Flex)
    first_of_cur = today.replace(day=1)
    months_list = []
    m_cursor = first_of_cur
    for _ in range(4):
        months_list.append(m_cursor.strftime("%Y-%m"))
        m_cursor = (m_cursor - timedelta(days=1)).replace(day=1)
    months_list.sort()

    earliest_m = months_list[0]
    upsert_monthly_budget(conn, earliest_m, "income", 9200.00, bucket_name="income")
    upsert_monthly_budget(conn, earliest_m, "group", 950.00, group_id=groups["Food"])
    upsert_monthly_budget(conn, earliest_m, "group", 160.00, group_id=groups["Entertainment"])
    upsert_monthly_budget(conn, earliest_m, "group", 400.00, group_id=groups["Shopping & Household"])
    upsert_monthly_budget(conn, earliest_m, "group", 250.00, group_id=groups["Travel & Lifestyle"])
    upsert_monthly_budget(conn, earliest_m, "category", 180.00, category_id=cats[("Auto & Transport", "Gas & EV Charging")])
    upsert_monthly_budget(conn, earliest_m, "category", 60.00, category_id=cats[("Auto & Transport", "Parking, Tolls & Transit")])
    upsert_monthly_budget(conn, earliest_m, "category", 90.00, category_id=cats[("Health & Wellness", "Medical, Dental & Pharmacy")])
    upsert_monthly_budget(conn, earliest_m, "category", 70.00, category_id=cats[("Health & Wellness", "Personal Care")])
    upsert_monthly_budget(conn, earliest_m, "category", 140.00, category_id=cats[("Housing", "Home Maintenance & Supplies")])

    # Seed 4 Months of Balance Snapshots (Net Worth growth curve)
    for idx, m_str in enumerate(months_list):
        snap_date = f"{m_str}-01"
        checking_bal = 8400 + idx * 450
        card_bal = -(1420 - idx * 60)
        hysa_bal = 28500 + idx * 900
        ret_bal = 186000 + idx * 4200
        mort_bal = -(364000 - idx * 1150)
        home_val = 545000

        snaps = [
            (acct_ids["Joint Checking"], checking_bal, "sync"),
            (acct_ids["Household Card (Sapphire)"], card_bal, "sync"),
            (acct_ids["High-Yield Emergency Savings"], hysa_bal, "manual"),
            (acct_ids["Retirement 401(k) — Combined"], ret_bal, "manual"),
            (acct_ids["Home Mortgage"], mort_bal, "manual"),
            (acct_ids["Primary Residence Est."], home_val, "manual"),
        ]
        for aid, bal, src in snaps:
            conn.execute(
                """
                INSERT OR REPLACE INTO account_balances (account_id, balance_date, current_balance, source)
                VALUES (?, ?, ?, ?)
                """,
                (aid, snap_date, bal, src),
            )

    # Seed Transactions across the 4 months
    tx_counter = 0
    for m_idx, m_str in enumerate(months_list):
        is_current = m_str == cur_month
        max_day = min(today.day, 26) if is_current else 27

        def add_tx(day_num: int, acct_name: str, amt: float, raw: str, clean: str, cat_tuple, is_b: int = 0, b_name: str = None, is_tr: int = 0, note: str = ""):
            nonlocal tx_counter
            if is_current and day_num > max_day and day_num > 12:
                # Leave some late-month bills upcoming in current month for realistic checklist!
                return
            tx_counter += 1
            d_clamped = min(day_num, 28)
            tx_date = f"{m_str}-{d_clamped:02d}"
            cid = cats.get(cat_tuple) if cat_tuple else None
            bid = bill_ids.get(b_name) if b_name else None
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount,
                    merchant_raw, merchant_clean, category_id,
                    is_bill, bill_id, is_transfer, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    acct_ids[acct_name],
                    f"demo_{m_str}_{tx_counter}",
                    tx_date,
                    amt,
                    raw,
                    clean,
                    cid,
                    is_b,
                    bid,
                    is_tr,
                    note,
                ),
            )

        # Income Paychecks
        add_tx(1, "Joint Checking", 4600.00, "ACME TECH DIR DEP", "Paycheck — Partner A", ("Income", "Paycheck & Salary"))
        add_tx(15 if not is_current or today.day >= 15 else 2, "Joint Checking", 4600.00, "NORTHWEST HEALTH PAYROLL", "Paycheck — Partner B", ("Income", "Paycheck & Salary"))

        # Top Bills & Subscriptions (Notice Netflix & Spotify have Entertainment > Streaming category AND is_bill=1!)
        add_tx(1, "Joint Checking", -2450.00, "ROCKET MTG ACH", "Home Mortgage", ("Housing", "Mortgage & Rent"), 1, "Home Mortgage")
        add_tx(5, "Household Card (Sapphire)", -15.99, "NETFLIX.COM", "Netflix", ("Entertainment", "Streaming & Subscriptions"), 1, "Netflix Standard", 0, "Counted in Top Bills; shown in Entertainment Reports")
        add_tx(8, "Joint Checking", -(178.40 + m_idx * 4.5), "CITY ELECTRIC UTIL", "City Electric & Gas", ("Housing", "Utilities (Electric, Water, Gas)"), 1, "City Electric & Gas")
        add_tx(11, "Household Card (Sapphire)", -16.99, "SPOTIFY USA", "Spotify Duo", ("Entertainment", "Streaming & Subscriptions"), 1, "Spotify Duo")
        add_tx(12, "Household Card (Sapphire)", -75.00, "AT&T FIBER", "Fiber Gigabit Internet", ("Housing", "Internet & Phone"), 1, "Fiber Gigabit Internet")
        if not is_current:
            add_tx(15, "Household Card (Sapphire)", -164.00, "GEICO AUTO INS", "Auto Insurance", ("Auto & Transport", "Auto Insurance"), 1, "Auto Insurance (2 Cars)")
            add_tx(18, "Household Card (Sapphire)", -88.00, "BOULDERING GYM", "Climbing Gym", ("Health & Wellness", "Fitness & Gym"), 1, "Climbing Gym Membership")

        # Non-Bill Category Spending (Food Group: Groceries, Restaurants, Coffee)
        add_tx(3, "Household Card (Sapphire)", -168.42, "TRADER JOE'S #114", "Trader Joe's", ("Food", "Groceries"))
        add_tx(7, "Household Card (Sapphire)", -214.18, "COSTCO WHSE #0482", "Costco Wholesale", ("Food", "Groceries"), 0, None, 0, "Monthly pantry stock-up")
        add_tx(10, "Household Card (Sapphire)", -142.65, "WHOLE FOODS MKT", "Whole Foods Market", ("Food", "Groceries"))
        add_tx(6, "Household Card (Sapphire)", -78.50, "OSTERIA BELLA", "Osteria Bella", ("Food", "Restaurants"), 0, None, 0, "Date night")
        add_tx(9, "Household Card (Sapphire)", -34.20, "CHIPOTLE 1902", "Chipotle", ("Food", "Restaurants"))
        add_tx(4, "Household Card (Sapphire)", -12.75, "BLUE BOTTLE COFFEE", "Blue Bottle Coffee", ("Food", "Coffee & Cafes"))

        # Non-Bill Entertainment Spending (shows up in Entertainment budget below AND combines with Netflix in Reports!)
        add_tx(9, "Household Card (Sapphire)", -44.00, "ALAMO DRAFTHOUSE", "Alamo Drafthouse Cinema", ("Entertainment", "Movies, Concerts & Events"), 0, None, 0, "Movie tickets & popcorn")

        # Auto, Shopping, Home, Paired Credit Card Payment Transfers
        add_tx(5, "Household Card (Sapphire)", -54.30, "CHEVRON 009281", "Chevron", ("Auto & Transport", "Gas & EV Charging"))
        add_tx(8, "Household Card (Sapphire)", -92.15, "TARGET T-1820", "Target", ("Shopping & Household", "Household Essentials"))
        add_tx(11, "Household Card (Sapphire)", -48.90, "ACE HARDWARE", "Ace Hardware", ("Housing", "Home Maintenance & Supplies"))
        add_tx(10, "Joint Checking", -1350.00, "CHASE CREDIT CRD AUTOPAY", "Chase Card Payment", ("Transfers & Ignored", "Credit Card Payment"), 0, None, 1, "Paired transfer from checking")
        add_tx(11, "Household Card (Sapphire)", 1350.00, "AUTOMATIC PAYMENT - THANK YOU", "Credit Card Payment Received", ("Transfers & Ignored", "Credit Card Payment"), 0, None, 1, "Paired transfer onto Sapphire")

    # Auto-link opposite-sign transfer pairs across accounts
    from .transfer_service import auto_link_transfers

    auto_link_transfers(conn)

    # Mark older transactions as reviewed, leaving the 5 newest transactions in 'Needs Review' queue!
    conn.execute("UPDATE transactions SET is_reviewed = 1")
    conn.execute(
        """
        UPDATE transactions
        SET is_reviewed = 0
        WHERE id IN (
            SELECT id FROM transactions ORDER BY tx_date DESC, id DESC LIMIT 5
        )
        """
    )

    return {"seeded": True, "transactions_created": tx_counter, "accounts_created": len(acct_ids)}
