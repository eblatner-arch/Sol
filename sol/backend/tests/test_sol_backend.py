import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from sol.backend.budget_service import (
    get_monthly_budget_view,
    get_net_worth_history,
    get_reports_view,
    upsert_monthly_budget,
)
from sol.backend.config import Settings
from sol.backend.crypto import decrypt_secret, encrypt_secret
from sol.backend.csv_service import (
    build_export_bundle_zip,
    commit_csv_import,
    export_monarch_balances_csv,
    export_monarch_csv,
    export_simplifi_csv,
    import_balances_csv,
)
from sol.backend.db import delete_all_categories, get_db, init_db, seed_default_categories
from sol.backend.providers.plaid_provider import (
    PlaidBillingGuardrailError,
    PlaidProvider,
)
from sol.backend.rules import apply_rules_to_existing
from sol.backend.sync_service import (
    link_plaid_institution,
    should_write_account_update,
    sync_single_institution,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    db_file = str(tmp_path / "test_budget.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)
    return db_file


def test_netflix_bill_excluded_from_budget_below_but_included_in_reports(temp_db: str):
    """
    Verifies the core household budgeting rule:
    - Fixed bills & subscriptions sit at the top and subtract from income.
    - Category groups support either Group budget (Food) or Subcategory budget (Auto & Transport).
    - A Netflix 'Entertainment' subscription under Bills/Subs does NOT take up space in the
      'Entertainment' category budget below, YET IS included in Reports under 'Entertainment'!
    """
    with get_db(temp_db) as conn:
        # Fresh DB starts with 0 categories until seeded or imported from CSV
        assert conn.execute("SELECT COUNT(*) AS c FROM categories").fetchone()["c"] == 0
        seed_default_categories(conn, include_in_budget=1)

        cur = conn.execute(
            "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('Checking', 'checking', 'transactions', 'daily')"
        )
        acct_id = int(cur.lastrowid)

        cats = {
            (r["group_name"], r["name"]): int(r["id"])
            for r in conn.execute("SELECT id, group_name, name FROM categories").fetchall()
        }
        groups = {
            r["name"]: int(r["id"])
            for r in conn.execute("SELECT id, name FROM category_groups").fetchall()
        }

        # Top Bills: Mortgage ($2,400) + Netflix ($15.99 under Entertainment > Streaming & Subscriptions)
        c1 = conn.execute(
            """
            INSERT INTO bills (name, expected_amount, due_day, category_id, match_merchant_regex, is_subscription)
            VALUES ('Mortgage', 2400.00, 1, ?, 'MORTGAGE', 0)
            """,
            (cats[("Housing", "Mortgage & Rent")],),
        )
        mortgage_bill_id = int(c1.lastrowid)

        c2 = conn.execute(
            """
            INSERT INTO bills (name, expected_amount, due_day, category_id, match_merchant_regex, is_subscription)
            VALUES ('Netflix', 15.99, 5, ?, 'NETFLIX', 1)
            """,
            (cats[("Entertainment", "Streaming & Subscriptions")],),
        )
        netflix_bill_id = int(c2.lastrowid)

        # Configure budgets for 2026-11:
        # Income = $9,000
        # Entertainment = Group Budget ($150 Flex)
        # Food = Group Budget ($900 Flex covering Groceries + Restaurants)
        # Auto & Transport = Subcategory Budget (Gas $180 Flex)
        upsert_monthly_budget(conn, "2026-11", "income", 9000.00, bucket_name="income")
        upsert_monthly_budget(conn, "2026-11", "group", 150.00, group_id=groups["Entertainment"])
        upsert_monthly_budget(conn, "2026-11", "group", 900.00, group_id=groups["Food"])
        upsert_monthly_budget(
            conn, "2026-11", "category", 180.00, category_id=cats[("Auto & Transport", "Gas & EV Charging")]
        )

        # Insert transactions for 2026-11
        txs = [
            ("2026-11-01", 9000.00, "PAYROLL", cats[("Income", "Paycheck & Salary")], 0, None),
            ("2026-11-01", -2400.00, "MORTGAGE ACH", cats[("Housing", "Mortgage & Rent")], 1, mortgage_bill_id),
            ("2026-11-05", -15.99, "NETFLIX.COM", cats[("Entertainment", "Streaming & Subscriptions")], 1, netflix_bill_id),
            ("2026-11-10", -42.00, "CINEMA TICKETS", cats[("Entertainment", "Movies, Concerts & Events")], 0, None),
            ("2026-11-12", -310.00, "TRADER JOES", cats[("Food", "Groceries")], 0, None),
            ("2026-11-14", -90.00, "BISTRO DINNER", cats[("Food", "Restaurants")], 0, None),
            ("2026-11-15", -55.00, "SHELL GAS", cats[("Auto & Transport", "Gas & EV Charging")], 0, None),
        ]
        for idx, (dt, amt, merch, cid, is_b, bid) in enumerate(txs):
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_bill, bill_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (acct_id, f"tx_{idx}", dt, amt, merch, merch, cid, is_b, bid),
            )

        budget = get_monthly_budget_view(conn, "2026-11")
        wf = budget["waterfall"]
        assert wf["actual_income"] == 9000.00
        assert wf["planned_bills_total"] == 2415.99
        assert wf["actual_bills_paid"] == 2415.99
        assert wf["available_after_bills"] == 6584.01

        # Entertainment group budget below MUST ONLY reflect the $42.00 Cinema Tickets — NOT the $15.99 Netflix bill!
        ent_group = next(g for g in budget["expense_groups"] if g["name"] == "Entertainment")
        assert ent_group["budget_mode"] == "group"
        assert ent_group["planned_amount"] == 150.00
        assert ent_group["actual_spent"] == 42.00
        assert ent_group["remaining"] == 108.00

        # Food group budget rolls up Groceries ($310) + Restaurants ($90) = $400 against $900 group budget
        food_group = next(g for g in budget["expense_groups"] if g["name"] == "Food")
        assert food_group["actual_spent"] == 400.00
        assert food_group["remaining"] == 500.00

        # Auto & Transport subcategory budget tracks Gas ($55 / $180)
        auto_group = next(g for g in budget["expense_groups"] if g["name"] == "Auto & Transport")
        assert auto_group["budget_mode"] == "subcategory"
        gas_sub = next(sc for sc in auto_group["subcategories"] if sc["name"] == "Gas & EV Charging")
        assert gas_sub["planned_amount"] == 180.00
        assert gas_sub["actual_spent"] == 55.00

        # Reports view MUST include Netflix ($15.99) + Cinema ($42.00) = $57.99 under Entertainment!
        report = get_reports_view(conn, start_month="2026-11", end_month="2026-11", spending_filter="all")
        ent_rep = next(g for g in report["category_groups"] if g["group_name"] == "Entertainment")
        assert ent_rep["total_spent"] == 57.99
        assert ent_rep["bills_spent"] == 15.99
        assert ent_rep["non_bill_spent"] == 42.00


def test_csv_import_deduplication_and_amex_sign_flip(temp_db: str):
    """
    Verifies deterministic hash deduplication:
    - Two identical same-day coffee purchases in one CSV are BOTH imported (occurrence_index 0 and 1).
    - Re-importing the exact same CSV (or an overlapping export) inserts 0 duplicates!
    - Amex preset flips positive charge amounts to negative outflows.
    """
    with get_db(temp_db) as conn:
        cur = conn.execute(
            "INSERT INTO accounts (name, account_type) VALUES ('Amex Gold', 'credit')"
        )
        acct_id = int(cur.lastrowid)

        amex_csv = "\n".join(
            [
                "Date,Description,Amount",
                "11/04/2026,BLUE BOTTLE COFFEE,6.50",
                "11/04/2026,BLUE BOTTLE COFFEE,6.50",
                "11/05/2026,TRADER JOES #114,84.20",
                "11/06/2026,AMEX AUTOPAY,-250.00",
            ]
        )

        first = commit_csv_import(conn, csv_text=amex_csv, account_id=acct_id, preset="amex")
        assert first["inserted"] == 4
        assert first["skipped_duplicates"] == 0

        rows = conn.execute("SELECT amount FROM transactions WHERE account_id = ? ORDER BY id ASC", (acct_id,)).fetchall()
        assert [r["amount"] for r in rows] == [-6.50, -6.50, -84.20, 250.00]

        # Re-importing overlapping CSV with 1 new row
        overlapping_csv = amex_csv + "\n11/07/2026,CHIPOTLE,14.25\n"
        second = commit_csv_import(conn, csv_text=overlapping_csv, account_id=acct_id, preset="amex")
        assert second["inserted"] == 1
        assert second["skipped_duplicates"] == 4


def test_rules_priority_and_net_worth_forward_fill(temp_db: str):
    with get_db(temp_db) as conn:
        seed_default_categories(conn, include_in_budget=1)
        c1 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking', 'checking')")
        checking_id = int(c1.lastrowid)
        c2 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('401k', 'investment')")
        ret_id = int(c2.lastrowid)
        c3 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Credit Card', 'credit')")
        card_id = int(c3.lastrowid)

        cats = {
            r["name"]: int(r["id"])
            for r in conn.execute("SELECT id, name FROM categories").fetchall()
        }

        # Higher priority rule (priority=10) should win over broad rule (priority=100)
        conn.execute(
            "INSERT INTO rules (priority, match_merchant_regex, set_merchant, set_category_id, enabled) VALUES (100, 'AMAZON', 'Amazon General', ?, 1)",
            (cats["Household Essentials"],),
        )
        conn.execute(
            "INSERT INTO rules (priority, match_merchant_regex, min_amount, max_amount, set_merchant, set_category_id, enabled) VALUES (10, 'AMAZON', 100, 500, 'Amazon Electronics', ?, 1)",
            (cats["Electronics & Home Goods"],),
        )

        conn.execute(
            "INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, 't1', '2026-11-10', -249.99, 'AMAZON MKTPLACE', 'AMAZON MKTPLACE')",
            (card_id,),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, 't2', '2026-11-11', -18.50, 'AMAZON MKTPLACE', 'AMAZON MKTPLACE')",
            (card_id,),
        )

        res = apply_rules_to_existing(conn)
        assert res["updated"] == 2

        t1 = conn.execute("SELECT merchant_clean, category_id FROM transactions WHERE external_tx_id = 't1'").fetchone()
        t2 = conn.execute("SELECT merchant_clean, category_id FROM transactions WHERE external_tx_id = 't2'").fetchone()
        assert t1["merchant_clean"] == "Amazon Electronics"
        assert t1["category_id"] == cats["Electronics & Home Goods"]
        assert t2["merchant_clean"] == "Amazon General"
        assert t2["category_id"] == cats["Household Essentials"]

        # Net Worth forward-fill across staggered daily & monthly snapshots
        conn.execute("INSERT INTO account_balances (account_id, balance_date, current_balance) VALUES (?, '2026-10-01', 5000)", (checking_id,))
        conn.execute("INSERT INTO account_balances (account_id, balance_date, current_balance) VALUES (?, '2026-10-01', 100000)", (ret_id,))
        conn.execute("INSERT INTO account_balances (account_id, balance_date, current_balance) VALUES (?, '2026-10-15', 6000)", (checking_id,))
        conn.execute("INSERT INTO account_balances (account_id, balance_date, current_balance) VALUES (?, '2026-10-15', -500)", (card_id,))

        nw = get_net_worth_history(conn)
        assert len(nw["points"]) == 2
        assert nw["points"][0]["net_worth"] == 105000.00
        # On 2026-10-15, 401k carries forward $100,000 + Checking $6,000 - Card $500 = $105,500!
        assert nw["points"][1]["net_worth"] == 105500.00


def test_plaid_strict_billing_guardrails_and_sync_lifecycle(temp_db: str):
    """
    Verifies:
    1. Forbidden paid endpoints (/accounts/balance/get, /transactions/refresh, /investments/refresh, /item/remove)
       and forbidden products (auth, identity, liabilities, recurring_transactions) raise PlaidBillingGuardrailError.
    2. Credential encryption round-trip works cleanly.
    3. Linking a second login at the same bank (v1.36.24) succeeds cleanly as a separate institution.
    4. Plaid /transactions/sync flips signs, preserves pending-to-posted overrides, and flips credit card balances.
    5. Monthly sync_cadence catch-up logic catches up on day >= sync_day when last_written_month != YYYY-MM.
    """
    settings = Settings(
        database_path=temp_db,
        secret_key_path=str(Path(temp_db).parent / ".secret_key"),
        plaid_client_id="test_id",
        plaid_secret="test_secret",
        plaid_env="sandbox",
        sync_enabled=True,
        sync_hour=3,
        sync_minute=17,
    )

    # Encryption round-trip
    enc = encrypt_secret("access-sandbox-xyz", settings.secret_key_path)
    assert enc != "access-sandbox-xyz"
    assert decrypt_secret(enc, settings.secret_key_path) == "access-sandbox-xyz"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))
        if path == "/link/token/create":
            return httpx.Response(200, json={"link_token": "link-sandbox-123", "expiration": "2026-11-29T00:00:00Z"})
        if path == "/item/public_token/exchange":
            if body.get("public_token") == "public-sandbox-token-2":
                return httpx.Response(200, json={"access_token": "access-sandbox-chase-2", "item_id": "item_chase_2"})
            return httpx.Response(200, json={"access_token": "access-sandbox-chase", "item_id": "item_chase_1"})
        if path == "/accounts/get":
            if body.get("access_token") == "access-sandbox-chase-2":
                return httpx.Response(200, json={"accounts": []})
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "account_id": "plaid_chk_1",
                            "name": "Chase Checking",
                            "mask": "1111",
                            "type": "depository",
                            "subtype": "checking",
                            "balances": {"current": 4200.50, "available": 4100.00, "limit": None},
                        },
                        {
                            "account_id": "plaid_crd_1",
                            "name": "Chase Sapphire",
                            "mask": "2222",
                            "type": "credit",
                            "subtype": "credit card",
                            "balances": {"current": 850.25, "available": 9149.75, "limit": 10000.0},
                        },
                    ]
                },
            )
        if path == "/transactions/sync":
            if body.get("access_token") == "access-sandbox-chase-2":
                return httpx.Response(
                    200,
                    json={"added": [], "modified": [], "removed": [], "next_cursor": "cursor_2", "has_more": False},
                )
            cursor = body.get("cursor")
            if not cursor:
                return httpx.Response(
                    200,
                    json={
                        "added": [
                            {
                                "transaction_id": "pending_tx_1",
                                "account_id": "plaid_crd_1",
                                "date": "2026-11-10",
                                "amount": 45.00,  # Plaid positive outflow -> Sol -45.00!
                                "name": "WHOLE FOODS PENDING",
                                "merchant_name": "Whole Foods",
                                "pending": True,
                            }
                        ],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor_v1",
                        "has_more": False,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "added": [
                        {
                            "transaction_id": "posted_tx_1",
                            "pending_transaction_id": "pending_tx_1",
                            "account_id": "plaid_crd_1",
                            "date": "2026-11-11",
                            "amount": 45.00,
                            "name": "WHOLE FOODS MARKET #12",
                            "merchant_name": "Whole Foods",
                            "pending": False,
                        }
                    ],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cursor_v2",
                    "has_more": False,
                },
            )
        return httpx.Response(404, json={"error_message": "Unexpected path"})

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    plaid = PlaidProvider(settings=settings, http_client=mock_client)

    # 1. Verify hard billing guardrails block forbidden endpoints & products
    for bad_ep in ("/accounts/balance/get", "/transactions/refresh", "/investments/refresh", "/item/remove", "/auth/get"):
        with pytest.raises(PlaidBillingGuardrailError):
            plaid._post(bad_ep, {})

    for bad_prod in ("auth", "identity", "liabilities", "recurring_transactions"):
        with pytest.raises(PlaidBillingGuardrailError):
            plaid.create_link_token(product_scope=bad_prod)

    # Valid Link tokens (New single-product & Update Mode)
    lt_new = plaid.create_link_token(product_scope="transactions")
    assert lt_new["mode"] == "create"
    lt_upd = plaid.create_link_token(access_token_for_update="access-sandbox-chase")
    assert lt_upd["mode"] == "update"

    with get_db(temp_db) as conn:
        # 2. Link Chase institution & run initial sync (cursor -> cursor_v1)
        linked = link_plaid_institution(
            conn,
            public_token="public-sandbox-token",
            institution_name="Chase",
            plaid_institution_id="ins_3",
            product_scope="transactions",
            provider=plaid,
        )
        inst_id = linked["institution_id"]

        # 3. Second login at the same bank succeeds as a distinct institution (v1.36.24 multi-login support)
        linked2 = link_plaid_institution(
            conn,
            public_token="public-sandbox-token-2",
            institution_name="Chase",
            plaid_institution_id="ins_3",
            product_scope="transactions",
            provider=plaid,
        )
        assert linked2["institution_id"] != inst_id
        assert linked2["item_id"] == "item_chase_2"

        # Verify balances normalized (Checking +4200.50, Credit Card -850.25!)
        bals = {
            r["name"]: r["current_balance"]
            for r in conn.execute(
                """
                SELECT a.name, ab.current_balance
                FROM accounts a JOIN account_balances ab ON ab.account_id = a.id
                """
            ).fetchall()
        }
        assert bals["Chase Checking"] == 4200.50
        assert bals["Chase Sapphire"] == -850.25

        # User adds a custom note on the pending transaction
        pending_row = conn.execute("SELECT id, amount FROM transactions WHERE external_tx_id = 'pending_tx_1'").fetchone()
        assert pending_row["amount"] == -45.00
        conn.execute("UPDATE transactions SET notes = 'Thanksgiving groceries' WHERE id = ?", (pending_row["id"],))

        # Second sync posts the transaction (cursor_v1 -> cursor_v2) and preserves user note without duplicating!
        sync2 = sync_single_institution(conn, inst_id, provider=plaid, force_write=True)
        assert sync2["status"] == "ok"
        all_txs = conn.execute("SELECT external_tx_id, amount, is_pending, notes FROM transactions").fetchall()
        assert len(all_txs) == 1
        assert all_txs[0]["external_tx_id"] == "posted_tx_1"
        assert all_txs[0]["is_pending"] == 0
        assert all_txs[0]["notes"] == "Thanksgiving groceries"

    # 5. Monthly catch-up logic unit checks
    monthly_acct = {"sync_cadence": "monthly", "sync_day": 5, "last_written_month": "2026-10"}
    assert should_write_account_update(monthly_acct, today=date(2026, 11, 4)) is False
    assert should_write_account_update(monthly_acct, today=date(2026, 11, 5)) is True
    # Suppose Nov 5 failed (last_written_month still '2026-10') -> Nov 6 automatically catches up!
    assert should_write_account_update(monthly_acct, today=date(2026, 11, 6)) is True
    # Once written for 2026-11, Nov 7 skips until December!
    monthly_acct["last_written_month"] = "2026-11"
    assert should_write_account_update(monthly_acct, today=date(2026, 11, 7)) is False

def test_smart_enrichment_transfers_hide_flags_and_splits(temp_db: str):
    """
    Verifies Monarch/Simplifi parity features:
    1. Smart fallback merchant cleaner & auto-categorizer when NO user rule exists.
    2. Cross-account transfer auto-linking (-$1,350 checking <-> +$1,350 card) AND persistent manual unlink.
    3. Granular exclude_from_budget vs exclude_from_reports flags.
    4. Searchable Reports Explorer query filtering.
    """
    from sol.backend.transfer_service import auto_link_transfers, unlink_transfer_pair

    with get_db(temp_db) as conn:
        seed_default_categories(conn, include_in_budget=1)
        c1 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Joint Checking', 'checking')")
        chk_id = int(c1.lastrowid)
        c2 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Sapphire Card', 'credit')")
        crd_id = int(c2.lastrowid)

        cats = {
            r["name"]: int(r["id"])
            for r in conn.execute("SELECT id, name FROM categories").fetchall()
        }

        # 1. Import raw noisy CSV with ZERO user rules in DB -> Smart cleaner + auto-categorizer kicks in!
        raw_csv = "\n".join(
            [
                "Date,Description,Amount",
                "2026-11-03,SQ *VERVE COFFEE 0029,-6.75",
                "2026-11-04,WHOLEFDS MKT #10248,-112.40",
                "2026-11-10,CHASE CREDIT CRD AUTOPAY,-1350.00",
            ]
        )
        commit_csv_import(conn, csv_text=raw_csv, account_id=chk_id, preset="generic")

        card_csv = "\n".join(
            [
                "Date,Description,Amount",
                "2026-11-11,AUTOMATIC PAYMENT - THANK YOU,1350.00",
            ]
        )
        commit_csv_import(conn, csv_text=card_csv, account_id=crd_id, preset="generic")

        coffee_tx = conn.execute(
            "SELECT merchant_clean, category_id FROM transactions WHERE merchant_raw LIKE '%VERVE%'"
        ).fetchone()
        assert coffee_tx["merchant_clean"] == "Verve Coffee"
        assert coffee_tx["category_id"] == cats["Coffee & Cafes"]

        wf_tx = conn.execute(
            "SELECT merchant_clean, category_id FROM transactions WHERE merchant_raw LIKE '%WHOLEFDS%'"
        ).fetchone()
        assert wf_tx["merchant_clean"] == "Whole Foods Market"
        assert wf_tx["category_id"] == cats["Groceries"]

        # 2. Verify opposite-sign transfer pair auto-linked across Checking & Sapphire
        out_xfer = conn.execute(
            "SELECT id, is_transfer, transfer_peer_tx_id FROM transactions WHERE account_id = ? AND amount = -1350.00",
            (chk_id,),
        ).fetchone()
        in_xfer = conn.execute(
            "SELECT id, is_transfer, transfer_peer_tx_id FROM transactions WHERE account_id = ? AND amount = 1350.00",
            (crd_id,),
        ).fetchone()
        assert out_xfer["is_transfer"] == 1
        assert out_xfer["transfer_peer_tx_id"] == in_xfer["id"]
        assert in_xfer["transfer_peer_tx_id"] == out_xfer["id"]

        # Manually unlinking sets transfer_unlinked=1 so re-running auto_link_transfers NEVER re-links!
        unlink_transfer_pair(conn, int(out_xfer["id"]))
        recheck = auto_link_transfers(conn)
        assert recheck["linked_pairs"] == 0
        after_unlink = conn.execute("SELECT is_transfer, transfer_peer_tx_id FROM transactions WHERE id = ?", (out_xfer["id"],)).fetchone()
        assert after_unlink["is_transfer"] == 0
        assert after_unlink["transfer_peer_tx_id"] is None
        # Hide unlinked test payment so we can cleanly test granular budget vs report flags below
        conn.execute("UPDATE transactions SET is_hidden = 1 WHERE id IN (?, ?)", (out_xfer["id"], in_xfer["id"]))

        # 3. Granular Hide from Budget vs Hide from Reports
        # Hide Whole Foods (-$112.40) from Budget ONLY -> Budget Food = $6.75 (Verve), Reports Food = $119.15!
        conn.execute("UPDATE transactions SET exclude_from_budget = 1 WHERE merchant_clean = 'Whole Foods Market'")
        b_view = get_monthly_budget_view(conn, "2026-11")
        food_b = next(g for g in b_view["expense_groups"] if g["name"] == "Food")
        assert food_b["actual_spent"] == 6.75

        r_view = get_reports_view(conn, start_month="2026-11", end_month="2026-11")
        food_r = next(g for g in r_view["category_groups"] if g["group_name"] == "Food")
        assert food_r["total_spent"] == 119.15

        # Searchable Reports: search='verve' filters down to $6.75!
        r_search = get_reports_view(conn, start_month="2026-11", end_month="2026-11", search="verve")
        assert r_search["summary"]["total_spending"] == 6.75
        assert len(r_search["matching_transactions"]) == 1

        # Hide Whole Foods from Reports too -> Reports Food drops to $6.75!
        conn.execute("UPDATE transactions SET exclude_from_reports = 1 WHERE merchant_clean = 'Whole Foods Market'")
        r_view2 = get_reports_view(conn, start_month="2026-11", end_month="2026-11")
        food_r2 = next(g for g in r_view2["category_groups"] if g["group_name"] == "Food")
        assert food_r2["total_spent"] == 6.75


def test_monarch_and_simplifi_csv_import_export_bundles_and_category_plan_visibility(temp_db: str):
    """
    Verifies:
    1. Fresh DB starts with 0 categories; CSV import pulls categories straight from Monarch CSV.
    2. Both Transaction CSV and Balance CSV importers skip rows whose Account does not exist in Sol.
    3. Monarch 14-column CSV preserves Merchant, Original Statement, Category (including slashes like
       'Property Tax/Sewer'), Tags, Notes, Pending, Reviewed, and Transfer classification.
    4. Categories with include_in_budget=0 stay out of Spending Plan bars while rolling non-bill
       spend into other_unplanned_spending AND appearing in Reports.
    5. Monarch & Simplifi ZIP bundles contain 1 combined CSV for everything + 1 CSV per account!
    """
    import csv
    import io
    import zipfile

    with get_db(temp_db) as conn:
        # Only create 'BOA Checking' and 'Joint Savings' — leave 'Closed Old Card' uncreated!
        c1 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('BOA Checking', 'checking')")
        boa_id = int(c1.lastrowid)
        c2 = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Joint Savings', 'savings')")
        sav_id = int(c2.lastrowid)

        monarch_tx_csv = "\n".join(
            [
                "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Owner,Reviewed,Reviewed At,Reviewed By,Pending,Id",
                "2026-11-28,Bank Of America,Transfer,BOA Checking,TRANSFER FROM ACCT #1385 ON 11/28 VIA WEB,,4108.28,,Shared,Reviewed,2026-11-29T03:11:55Z,Eric,true,m_tx_1",
                "2026-11-27,T-mobile,Fixed Phone,BOA Checking,CHECKCARD 1126 TMOBILE*AUTO PAY,,-200.00,,Shared,Reviewed,2026-11-28T23:37:06Z,Eric,false,m_tx_2",
                "2026-11-20,County Tax Collector,Property Tax/Sewer,BOA Checking,COUNTY PROP TAX SEWER,,-1000.00,TaxTag,Shared,Reviewed,2026-11-21T00:00:00Z,Eric,false,m_tx_3",
                "2026-11-16,United Airlines Paycheck,Paychecks,BOA Checking,United Airlines Des:dir Dep Id:399176,Salary,7759.28,Account Transfer Tool,Shared,Reviewed,2026-11-17T00:00:00Z,Eric,false,m_tx_4",
                "2026-11-15,Mystery Charge,Shopping,Closed Old Card,MYSTERY CHARGE,,-49.99,,Shared,Reviewed,2026-11-16T00:00:00Z,Eric,false,m_tx_skip",
                "2026-11-14,HYSA Interest,Other Income,Joint Savings,INTEREST PAID,,42.15,,Shared,Reviewed,2026-11-15T00:00:00Z,Eric,false,m_tx_5",
            ]
        )

        res = commit_csv_import(
            conn,
            csv_text=monarch_tx_csv,
            account_id=None,  # Match by CSV Account column & skip missing accounts!
            preset="auto",
            auto_create_categories=True,
            include_new_categories_in_budget=False,
        )
        assert res["inserted"] == 5
        assert res["skipped_missing_account_count"] == 1
        assert [(s["name"], s["rows"]) for s in res["skipped_accounts"]] == [("Closed Old Card", 1)]
        assert res["categories_created"] == 5

        # Verify 'Property Tax/Sewer' stayed intact and 'Transfer' marked is_transfer=1
        cat_names = {r["name"]: r["budget_bucket"] for r in conn.execute("SELECT name, budget_bucket FROM categories").fetchall()}
        assert "Property Tax/Sewer" in cat_names
        assert cat_names["Fixed Phone"] == "fixed"
        assert cat_names["Paychecks"] == "income"
        assert cat_names["Transfer"] == "transfer"

        pay_tx = conn.execute("SELECT * FROM transactions WHERE external_tx_id LIKE '%m_tx_4'").fetchone()
        assert pay_tx["merchant_clean"] == "United Airlines Paycheck"
        assert pay_tx["merchant_raw"] == "United Airlines Des:dir Dep Id:399176"
        assert pay_tx["tags"] == "Account Transfer Tool"
        assert pay_tx["notes"] == "Salary"
        assert pay_tx["is_reviewed"] == 1
        assert pay_tx["is_pending"] == 0

        xfer_tx = conn.execute("SELECT * FROM transactions WHERE external_tx_id LIKE '%m_tx_1'").fetchone()
        assert xfer_tx["is_transfer"] == 1
        assert xfer_tx["is_pending"] == 1

        # Verify Spending Plan visibility: newly imported categories had include_in_budget=0,
        # so expense_groups is empty while $1,200 (-200 Fixed Phone + -1000 Property Tax/Sewer)
        # shows up cleanly in other_unplanned_spending AND in Reports!
        b_view = get_monthly_budget_view(conn, "2026-11")
        assert b_view["expense_groups"] == []
        assert b_view["other_unplanned_spending"]["total_spent"] == 1200.00

        # Toggle ONLY 'Fixed Phone' into the Spending Plan -> now Fixed Phone appears in Spending Plan!
        phone_cat = conn.execute("SELECT id, group_id FROM categories WHERE name = 'Fixed Phone'").fetchone()
        conn.execute("UPDATE category_groups SET include_in_budget = 1 WHERE id = ?", (phone_cat["group_id"],))
        conn.execute("UPDATE categories SET include_in_budget = 1 WHERE id = ?", (phone_cat["id"],))
        b_view2 = get_monthly_budget_view(conn, "2026-11")
        assert len(b_view2["expense_groups"]) == 1
        assert b_view2["expense_groups"][0]["actual_spent"] == 200.00
        assert b_view2["other_unplanned_spending"]["total_spent"] == 1000.00

        # Reports still includes ALL $1,200.00 across both categories!
        rep = get_reports_view(conn, start_month="2026-11", end_month="2026-11")
        assert rep["summary"]["total_spending"] == 1200.00

        # Test Monarch Balance CSV import (Date,Balance,Account) skipping non-existent accounts!
        monarch_bal_csv = "\n".join(
            [
                "Date,Balance,Account",
                "2023-11-30,0.00,Marie Chase United Card",
                "2023-11-30,-9925.69,Smartly",
                "2023-11-30,12471.53,BOA Checking",
                "2023-11-30,1539.75,Joint Savings",
                "2023-12-01,1550.00,Joint Savings",
            ]
        )
        bal_res = import_balances_csv(conn, csv_text=monarch_bal_csv, default_account_id=None)
        assert bal_res["upserted"] == 3
        assert bal_res["skipped_missing_account_count"] == 2
        assert {s["name"] for s in bal_res["skipped_accounts"]} == {"Marie Chase United Card", "Smartly"}

        # Test Monarch & Simplifi Single-CSV and Multi-CSV ZIP Exports!
        m_csv = export_monarch_csv(conn)
        m_rows = list(csv.DictReader(io.StringIO(m_csv)))
        assert list(m_rows[0].keys()) == ["Date", "Merchant", "Category", "Account", "Original Statement", "Notes", "Amount", "Tags"]
        assert len(m_rows) == 5

        mb_csv = export_monarch_balances_csv(conn)
        mb_rows = list(csv.DictReader(io.StringIO(mb_csv)))
        assert list(mb_rows[0].keys()) == ["Date", "Balance", "Account"]
        assert len(mb_rows) == 3

        s_tmpl = export_simplifi_csv(conn, account_id=boa_id, mode="template")
        st_rows = list(csv.DictReader(io.StringIO(s_tmpl)))
        assert list(st_rows[0].keys()) == ["Date", "Payee", "Amount", "Category", "Tags", "Notes", "Check_No"]
        assert st_rows[0]["Date"] == "11/28/26"
        assert len(st_rows) == 4
        # Verify signed amounts have no '$' or commas and expenses carry leading '-'
        assert all("$" not in r["Amount"] and "," not in r["Amount"] for r in st_rows)
        assert any(r["Amount"].startswith("-") for r in st_rows)
        assert any(r["Category"] == "Fixed Phone" for r in st_rows)
        assert any(r["Notes"] == "Salary" for r in st_rows)

        # Verify Monarch ZIP contains All_Accounts + per-account CSVs for both transactions & balances
        m_zip_bytes = build_export_bundle_zip(conn, fmt="monarch")
        with zipfile.ZipFile(io.BytesIO(m_zip_bytes), "r") as zf:
            names = set(zf.namelist())
            assert "All_Accounts_Transactions.csv" in names
            assert "All_Accounts_Balances.csv" in names
            assert "Accounts/BOA_Checking_Transactions.csv" in names
            assert "Accounts/Joint_Savings_Transactions.csv" in names
            assert "Balances/BOA_Checking_Balances.csv" in names
            assert "Balances/Joint_Savings_Balances.csv" in names

        # Verify Simplifi ZIP contains clean deduplicated All_Accounts + per-account Accounts/ & Balances/ CSVs
        s_zip_bytes = build_export_bundle_zip(conn, fmt="simplifi")
        with zipfile.ZipFile(io.BytesIO(s_zip_bytes), "r") as zf:
            snames = set(zf.namelist())
            assert snames == {
                "All_Accounts_Transactions.csv",
                "Accounts/BOA_Checking_Transactions.csv",
                "Accounts/Joint_Savings_Transactions.csv",
                "Balances/BOA_Checking_Balances.csv",
                "Balances/Joint_Savings_Balances.csv",
            }
            all_rows = list(csv.DictReader(io.StringIO(zf.read("All_Accounts_Transactions.csv").decode("utf-8"))))
            assert list(all_rows[0].keys()) == ["Date", "Payee", "Amount", "Category", "Tags", "Notes", "Check_No"]
            boa_rows = list(csv.DictReader(io.StringIO(zf.read("Accounts/BOA_Checking_Transactions.csv").decode("utf-8"))))
            assert list(boa_rows[0].keys()) == ["Date", "Payee", "Amount", "Category", "Tags", "Notes", "Check_No"]
            assert boa_rows[0]["Date"] == "11/28/26"
            sb_rows = list(csv.DictReader(io.StringIO(zf.read("Balances/BOA_Checking_Balances.csv").decode("utf-8"))))
            assert list(sb_rows[0].keys()) == ["Date", "Amount"]
            assert sb_rows[0]["Date"] == "11/30/23"
            assert sb_rows[0]["Amount"] == "12471.53"

        # Verify Delete All Categories leaves transactions intact while clearing all categories
        del_res = delete_all_categories(conn)
        assert del_res["deleted_categories"] == 5
        assert conn.execute("SELECT COUNT(*) AS c FROM categories").fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 5


def test_cross_source_dedup_plaid_tombstones_cutoff_and_date_filter(tmp_path: Path, monkeypatch):
    """
    Verifies:
    1. Plaid -> Monarch CSV import fuzzy-matches same-account/same-amount/±4d transactions
       without duplicating, merges CSV category/merchant/notes onto the Plaid row, and records aliases.
    2. CSV -> Plaid sync fuzzy-matches existing CSV rows and links Plaid external_tx_id without
       creating duplicates or overwriting user edits.
    3. Deleting a Plaid transaction records a tombstone so future Plaid syncs never recreate it,
       and per-account sync_start_date skips older Plaid transactions.
    4. Existing duplicate scanner + 1-click Merge All cleans up forced duplicates cleanly.
    5. GET /api/transactions supports start_date, end_date, and include_ids for Select All.
    """
    from fastapi.testclient import TestClient

    from sol.backend import main
    from sol.backend.dedup_service import find_duplicate_pairs, merge_all_duplicates
    from sol.backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult

    db_file = tmp_path / "dedup_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    init_db(str(db_file))

    class _StubProvider:
        def __init__(self, txs):
            self._txs = txs

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            return ProviderSyncResult(
                status="ok",
                next_cursor="cur_next",
                accounts=[
                    NormalizedAccount(
                        external_account_id="plaid_acct_boa",
                        name="BOA Checking",
                        official_name="Bank of America Checking",
                        mask="1234",
                        account_type="checking",
                        current_balance=5000.0,
                    )
                ],
                added=self._txs,
                modified=[],
                removed_external_tx_ids=[],
            )

    with get_db(str(db_file)) as conn:
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, name, plaid_institution_id, external_item_id, encrypted_credentials, product_scope, status)
                VALUES ('plaid', 'Bank of America', 'ins_boa', 'item_boa_1', ?, 'transactions', 'ok')
                """,
                (encrypt_secret("access-sandbox-boa"),),
            ).lastrowid
        )

        # 1. Plaid syncs an uncategorized Target purchase on 2026-11-10
        r1 = sync_single_institution(
            conn,
            inst_id,
            provider=_StubProvider(
                [
                    NormalizedTransaction(
                        external_tx_id="plaid_tx_target_1",
                        external_account_id="plaid_acct_boa",
                        tx_date="2026-11-10",
                        amount=-42.50,
                        merchant_raw="TARGET T-1234 SEATTLE WA",
                        merchant_clean="Target",
                        is_pending=False,
                    )
                ]
            ),
            today=date(2026, 11, 20),
            force_write=True,
        )
        assert r1["tx_added"] == 1

        # 2. Import Monarch CSV containing that SAME Target tx (1 day off!) + a NEW Verve Coffee tx
        monarch_csv = "\n".join(
            [
                "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Reviewed,Pending,Id",
                "2026-11-11,Target,Groceries,BOA Checking,TARGET 000123,Weekly groceries,-42.50,household,true,false,mon_100",
                "2026-11-15,Verve Coffee,Coffee & Cafes,BOA Checking,SQ *VERVE COFFEE 0029,Morning latte,-18.75,treat,true,false,mon_200",
            ]
        )
        c_res = commit_csv_import(
            conn,
            csv_text=monarch_csv,
            auto_create_categories=True,
            merge_matched_duplicates=True,
            set_sync_cutoff=False,
        )
        assert c_res["inserted"] == 1  # ONLY Verve Coffee inserted!
        assert c_res["merged_duplicates"] == 1  # Target matched & enriched Plaid row!
        assert c_res["fuzzy_match_count"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 2

        target_row = conn.execute("SELECT * FROM transactions WHERE external_tx_id = 'plaid_tx_target_1'").fetchone()
        assert target_row is not None
        assert target_row["notes"] == "Weekly groceries"
        assert target_row["tags"] == "household"
        assert target_row["is_reviewed"] == 1
        groc_cat = conn.execute("SELECT id FROM categories WHERE name = 'Groceries'").fetchone()
        assert target_row["category_id"] == groc_cat["id"]

        # Re-importing the exact same CSV matches via alias and creates 0 rows
        c_res2 = commit_csv_import(conn, csv_text=monarch_csv, merge_matched_duplicates=True)
        assert c_res2["inserted"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 2

        # 3. Now Plaid syncs the Verve Coffee transaction (1 day later, raw bank wording)
        r2 = sync_single_institution(
            conn,
            inst_id,
            provider=_StubProvider(
                [
                    NormalizedTransaction(
                        external_tx_id="plaid_tx_verve_2",
                        external_account_id="plaid_acct_boa",
                        tx_date="2026-11-16",
                        amount=-18.75,
                        merchant_raw="SQ *VERVE COFFEE 0029",
                        merchant_clean="Verve",
                        is_pending=False,
                    )
                ]
            ),
            today=date(2026, 11, 21),
            force_write=True,
        )
        assert r2["tx_added"] == 0
        assert r2["tx_matched_existing"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 2
        verve_row = conn.execute("SELECT * FROM transactions WHERE external_tx_id = 'plaid_tx_verve_2'").fetchone()
        assert verve_row is not None
        assert verve_row["merchant_clean"] == "Verve Coffee"  # CSV name preserved
        assert verve_row["notes"] == "Morning latte"  # CSV notes preserved

        # 4. Force-insert a duplicate CSV row, then verify Duplicate Finder + Merge All cleans it up
        c_dup = commit_csv_import(
            conn,
            csv_text="Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Reviewed,Pending,Id\n2026-11-11,Target,Groceries,BOA Checking,TARGET 000123,Dup,-42.50,,true,false,mon_dup",
            skip_dedup=True,
        )
        assert c_dup["inserted"] == 1
        pairs = find_duplicate_pairs(conn)
        assert len(pairs) == 1
        assert pairs[0]["keep"]["external_tx_id"] == "plaid_tx_target_1"
        m_res = merge_all_duplicates(conn)
        assert m_res["merged"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 2

    # 5. API tests: Date picker filter, include_ids, delete tombstone, and sync_start_date cutoff
    with TestClient(main.app) as client:
        # Filter by date range [2026-11-12, 2026-11-20] -> only Verve Coffee (2026-11-15)
        tx_resp = client.get("/api/transactions?start_date=2026-11-12&end_date=2026-11-20&include_ids=true").json()
        assert tx_resp["total_count"] == 1
        assert len(tx_resp["matching_ids"]) == 1
        verve_id = tx_resp["matching_ids"][0]

        # Delete Verve Coffee via bulk delete -> records Plaid tombstone
        del_resp = client.post("/api/transactions/bulk", json={"tx_ids": [verve_id], "action": "delete"}).json()
        assert del_resp["updated"] == 1
        assert del_resp["plaid_tombstones_recorded"] == 1

        # Set sync_start_date cutoff on BOA Checking to 2026-11-01
        accts = client.get("/api/accounts").json()["accounts"]
        boa_acct = accts[0]
        assert boa_acct["dismissed_tx_count"] == 1
        assert client.patch(f"/api/accounts/{boa_acct['id']}", json={"sync_start_date": "2026-11-01"}).status_code == 200

    # Re-sync Plaid with both the deleted Verve tx AND an older tx before cutoff -> BOTH skipped!
    with get_db(str(db_file)) as conn:
        r3 = sync_single_institution(
            conn,
            inst_id,
            provider=_StubProvider(
                [
                    NormalizedTransaction(
                        external_tx_id="plaid_tx_verve_2",
                        external_account_id="plaid_acct_boa",
                        tx_date="2026-11-16",
                        amount=-18.75,
                        merchant_raw="SQ *VERVE COFFEE 0029",
                        merchant_clean="Verve",
                        is_pending=False,
                    ),
                    NormalizedTransaction(
                        external_tx_id="plaid_tx_old_oct",
                        external_account_id="plaid_acct_boa",
                        tx_date="2026-10-15",
                        amount=-99.00,
                        merchant_raw="OLD OCTOBER CHARGE",
                        merchant_clean="Old Charge",
                        is_pending=False,
                    ),
                ]
            ),
            today=date(2026, 11, 22),
            force_write=True,
        )
        assert r3["tx_added"] == 0
        assert r3["tx_skipped_deleted"] == 1
        assert r3["tx_skipped_cutoff"] == 1
        assert conn.execute("SELECT COUNT(*) AS c FROM transactions").fetchone()["c"] == 1


def test_recurring_occurrences_weekly_months_years_and_custom_dates(tmp_path: Path, monkeypatch):
    """
    Verifies weekly (every 1 & 2 weeks), every-N-months (quarterly), yearly, and custom-date
    recurring items calculate exact occurrences per month and only affect budgets in months
    where they actually occur.
    """
    from fastapi.testclient import TestClient

    from sol.backend import main

    db_file = tmp_path / "rec_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    init_db(str(db_file))

    with TestClient(main.app) as client:
        # 1. Biweekly lawn care ($50 every 2 weeks starting 2026-11-02 -> occurs Nov 2, Nov 16, Nov 30 = 3x = $150)
        r = client.post(
            "/api/bills",
            json={
                "name": "Lawn Care",
                "expected_amount": 50.0,
                "frequency": "weekly",
                "interval_count": 2,
                "anchor_date": "2026-11-02",
            },
        )
        assert r.status_code == 200

        # 2. Quarterly pest control ($120 every 3 months starting 2026-09-10 -> occurs Sep, Dec (NOT Nov!))
        r = client.post(
            "/api/bills",
            json={
                "name": "Pest Control",
                "expected_amount": 120.0,
                "frequency": "monthly",
                "interval_count": 3,
                "anchor_date": "2026-09-10",
            },
        )
        assert r.status_code == 200

        # 3. Yearly car tabs ($300 every 1 year on Apr 15 -> NOT Nov, YES Apr 2027)
        r = client.post(
            "/api/bills",
            json={
                "name": "Car Registration",
                "expected_amount": 300.0,
                "frequency": "yearly",
                "interval_count": 1,
                "anchor_date": "2026-04-15",
            },
        )
        assert r.status_code == 200

        # 4. Custom dates property tax ($1000 on 2026-04-30 and 2026-11-15 -> YES Nov, NOT Dec)
        r = client.post(
            "/api/bills",
            json={
                "name": "Property Tax",
                "expected_amount": 1000.0,
                "frequency": "custom_dates",
                "custom_dates": ["2026-04-30", "2026-11-15"],
            },
        )
        assert r.status_code == 200

        # Check November 2026: Lawn Care (3x $50 = $150) + Property Tax ($1000) = $1150; all_recurring has all 4
        b_nov = client.get("/api/budget?month=2026-11").json()
        assert {i["name"] for i in b_nov["bills_section"]["items"]} == {"Lawn Care", "Property Tax"}
        assert len(b_nov["bills_section"]["items"]) == 4  # Lawn Care split into 3 tiles
        nov_names = {i["name"]: i for i in b_nov["bills_section"]["all_recurring"] if i["occurs_this_month"]}
        assert set(nov_names.keys()) == {"Lawn Care", "Property Tax"}
        assert nov_names["Lawn Care"]["occurrences_in_month"] == ["2026-11-02", "2026-11-16", "2026-11-30"]
        assert nov_names["Lawn Care"]["planned_amount"] == 150.0
        assert nov_names["Property Tax"]["planned_amount"] == 1000.0
        assert b_nov["waterfall"]["planned_bills_total"] == 1150.0
        assert len(b_nov["bills_section"]["all_recurring"]) == 4

        # Check December 2026: Lawn Care (Dec 14, Dec 28 = $100) + Pest Control ($120) = $220
        b_dec = client.get("/api/budget?month=2026-12").json()
        dec_names = {i["name"]: i for i in b_dec["bills_section"]["items"]}
        assert set(dec_names.keys()) == {"Lawn Care", "Pest Control"}
        assert dec_names["Lawn Care"]["planned_amount"] == 50.0  # one tile per date
        assert sum(i["planned_amount"] for i in b_dec["bills_section"]["items"] if i["name"] == "Lawn Care") == 100.0
        assert dec_names["Pest Control"]["planned_amount"] == 120.0
        assert b_dec["waterfall"]["planned_bills_total"] == 220.0

        # Check April 2027: Car Registration ($300) + Lawn Care
        b_apr = client.get("/api/budget?month=2027-04").json()
        apr_names = {i["name"]: i for i in b_apr["bills_section"]["items"]}
        assert "Car Registration" in apr_names
        assert apr_names["Car Registration"]["planned_amount"] == 300.0


def test_full_backup_and_google_drive_7_day_rolling_retention(tmp_path, monkeypatch):
    """
    Verifies:
    1. GET /api/export/full.backup produces a valid .backup zip with hot budget.db, .secret_key & manifest.json.
    2. POST /api/backup/restore restores wiped ledger data and rejects corrupt uploads cleanly.
    3. Google Drive daily backup uploads all 5 files (.backup, Monarch .zip & .csv, Simplifi .zip & .csv)
       into a dated YYYY-MM-DD subfolder and prunes folders beyond 7-day retention into Drive Trash.
    4. Restore from Google Drive downloads the .backup file and recovers all accounts/transactions.
    """
    import io
    import json
    import re
    import urllib.parse
    import zipfile

    from fastapi.testclient import TestClient

    from sol.backend import gdrive_service
    from sol.backend.config import get_settings
    from sol.backend.main import app

    db_file = tmp_path / "gdrive_backup.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    with TestClient(app) as client:
        # Seed household data
        r = client.post("/api/accounts", json={"name": "Primary Checking", "account_type": "checking", "initial_balance": 2500.0})
        assert r.status_code == 200
        acct_id = r.json()["id"]

        r = client.post(
            "/api/transactions",
            json={
                "account_id": acct_id,
                "tx_date": "2026-11-28",
                "amount": -42.50,
                "merchant_raw": "TRADER JOES #123",
                "merchant_clean": "Trader Joe's",
                "notes": "Weekly groceries",
            },
        )
        assert r.status_code == 200

        # Configure Google Drive settings via API (encrypted secret in app_settings)
        r = client.put(
            "/api/gdrive/settings",
            json={
                "google_client_id": "test-client-id.apps.googleusercontent.com",
                "google_client_secret": "test-client-secret",
                "drive_folder": "Sol Budget (Home Assistant)",
                "drive_backup_enabled": True,
                "drive_retention_days": 7,
            },
        )
        assert r.status_code == 200
        st = r.json()
        assert st["configured"] is True
        assert st["retention_days"] == 7
        assert st["folder"] == "Sol Budget (Home Assistant)"

        # 1. Local full .backup export
        b_resp = client.get("/api/export/full.backup")
        assert b_resp.status_code == 200
        backup_bytes = b_resp.content
        with zipfile.ZipFile(io.BytesIO(backup_bytes), "r") as zf:
            names = set(zf.namelist())
            assert "budget.db" in names
            assert "manifest.json" in names
            assert ".secret_key" in names
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["counts"]["accounts"] == 1
            assert manifest["counts"]["transactions"] == 1

        # 2. Corrupt file restore rejected without destroying live DB
        bad_resp = client.post(
            "/api/backup/restore",
            files={"file": ("corrupt.backup", b"not-a-valid-backup-file", "application/octet-stream")},
        )
        assert bad_resp.status_code == 400
        assert len(client.get("/api/accounts").json()["accounts"]) == 1

        # Wipe data, then restore from local .backup
        assert client.post("/api/demo/reset").status_code == 200
        assert len(client.get("/api/accounts").json()["accounts"]) == 0

        ok_resp = client.post(
            "/api/backup/restore",
            files={"file": ("sol-2026-11-29.backup", backup_bytes, "application/octet-stream")},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["counts"]["transactions"] == 1
        assert len(client.get("/api/accounts").json()["accounts"]) == 1

        # 3. Mock Google Drive v3 API & run 9 days of backups to verify 7-day rolling retention
        settings = get_settings(str(db_file))
        gdrive_service._update_state(
            settings,
            **gdrive_service._store_refresh_token(settings, "mock-refresh-token"),
            access_token="mock-access-token",
            access_exp=9999999999.0,
            email="household@example.com",
        )

        # In-memory fake Google Drive
        drive_entries: dict[str, dict] = {}
        id_counter = {"n": 0}

        def next_id() -> str:
            id_counter["n"] += 1
            return f"gd_{id_counter['n']}"

        def fake_http(method: str, url: str, data=None, headers=None, timeout=60):
            parsed = urllib.parse.urlparse(url)
            qs = urllib.parse.parse_qs(parsed.query)
            path = parsed.path

            # Download media
            if method == "GET" and path.startswith("/drive/v3/files/") and qs.get("alt") == ["media"]:
                fid = path.split("/")[-1]
                return 200, drive_entries[fid]["content"]

            # Get single file/folder metadata
            if method == "GET" and path.startswith("/drive/v3/files/") and len(path.split("/")) == 5:
                fid = path.split("/")[-1]
                ent = drive_entries.get(fid)
                if not ent:
                    raise gdrive_service.DriveHttpError(404, '{"error":{"message":"Not found"}}')
                return 200, json.dumps(
                    {
                        "id": ent["id"],
                        "name": ent["name"],
                        "trashed": ent["trashed"],
                        "parents": ent["parents"],
                        "mimeType": ent["mimeType"],
                    }
                ).encode("utf-8")

            # List query
            if method == "GET" and path == "/drive/v3/files":
                q = (qs.get("q") or [""])[0]
                matches = []
                name_m = re.search(r"name = '([^']+)'", q)
                parent_m = re.search(r"'([^']+)' in parents", q)
                mime_m = re.search(r"mimeType = '([^']+)'", q)
                for ent in drive_entries.values():
                    if ent["trashed"]:
                        continue
                    if name_m and ent["name"] != name_m.group(1):
                        continue
                    if parent_m and parent_m.group(1) not in ent["parents"]:
                        continue
                    if mime_m and ent["mimeType"] != mime_m.group(1):
                        continue
                    matches.append(
                        {
                            "id": ent["id"],
                            "name": ent["name"],
                            "mimeType": ent["mimeType"],
                            "size": str(len(ent.get("content") or b"")),
                            "modifiedTime": "2026-11-29T03:17:00Z",
                        }
                    )
                return 200, json.dumps({"files": matches}).encode("utf-8")

            # Create folder
            if method == "POST" and path == "/drive/v3/files":
                meta = json.loads(data.decode("utf-8"))
                fid = next_id()
                drive_entries[fid] = {
                    "id": fid,
                    "name": meta["name"],
                    "mimeType": meta["mimeType"],
                    "parents": meta.get("parents") or [],
                    "trashed": False,
                    "content": b"",
                }
                return 200, json.dumps({"id": fid}).encode("utf-8")

            # Multipart file upload
            if method == "POST" and path == "/upload/drive/v3/files":
                ctype = (headers or {}).get("Content-Type", "")
                bm = re.search(r"boundary=([^\s;]+)", ctype)
                boundary = bm.group(1).encode("utf-8")
                parts = data.split(b"--" + boundary)
                meta_part = parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                file_part = parts[2].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                meta = json.loads(meta_part.decode("utf-8"))
                fid = next_id()
                drive_entries[fid] = {
                    "id": fid,
                    "name": meta["name"],
                    "mimeType": meta["mimeType"],
                    "parents": meta.get("parents") or [],
                    "trashed": False,
                    "content": file_part,
                }
                return 200, json.dumps({"id": fid}).encode("utf-8")

            # Media replace
            if method == "PATCH" and path.startswith("/upload/drive/v3/files/"):
                fid = path.split("/")[-1]
                drive_entries[fid]["content"] = data
                return 200, json.dumps({"id": fid}).encode("utf-8")

            # Trash / metadata patch
            if method == "PATCH" and path.startswith("/drive/v3/files/"):
                fid = path.split("/")[-1]
                patch = json.loads(data.decode("utf-8"))
                if "trashed" in patch:
                    drive_entries[fid]["trashed"] = bool(patch["trashed"])
                return 200, json.dumps({"id": fid, "trashed": drive_entries[fid]["trashed"]}).encode("utf-8")

            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

        # Run backups across 9 consecutive dates -> should keep newest 7 and trash oldest 2
        dates = [f"2026-11-{d:02d}" for d in range(21, 30)]
        last_res = None
        for day in dates:
            last_res = gdrive_service.run_google_drive_backup(settings, backup_date=day, http_fn=fake_http)

        assert last_res is not None
        assert last_res["backup_date"] == "2026-11-29"
        uploaded_names = {u["name"] for u in last_res["uploaded"]}
        assert uploaded_names == {
            "00-START-HERE-Family-Financial-Guide.pdf",
            "Accounts-Directory-2026-11-29.csv",
            "Recurring-Bills-and-Subscriptions-2026-11-29.csv",
            "sol-2026-11-29.backup",
            "sol-monarch-2026-11-29.zip",
            "sol-monarch-transactions-2026-11-29.csv",
            "sol-simplifi-2026-11-29.zip",
            "sol-simplifi-transactions-2026-11-29.csv",
        }

        # Verify Monarch & Simplifi CSV contents uploaded on Drive
        by_name = {e["name"]: e for e in drive_entries.values() if not e["trashed"]}
        assert "Trader Joe's" in by_name["sol-monarch-transactions-2026-11-29.csv"]["content"].decode("utf-8")
        assert "Trader Joe's" in by_name["sol-simplifi-transactions-2026-11-29.csv"]["content"].decode("utf-8")
        with zipfile.ZipFile(io.BytesIO(by_name["sol-monarch-2026-11-29.zip"]["content"]), "r") as zf:
            assert "All_Accounts_Transactions.csv" in zf.namelist()
            assert "Accounts/Primary_Checking_Transactions.csv" in zf.namelist()
        with zipfile.ZipFile(io.BytesIO(by_name["sol-simplifi-2026-11-29.zip"]["content"]), "r") as zf:
            assert set(zf.namelist()) == {
                "All_Accounts_Transactions.csv",
                "Accounts/Primary_Checking_Transactions.csv",
                "Balances/Primary_Checking_Balances.csv",
            }

        # Verify exactly 7 snapshots survive (2026-11-23..2026-11-29) and oldest 2 were trashed
        listed = gdrive_service.list_drive_backups(settings, http_fn=fake_http)
        surviving_dates = [s["date"] for s in listed["snapshots"]]
        assert surviving_dates == [
            "2026-11-29",
            "2026-11-28",
            "2026-11-27",
            "2026-11-26",
            "2026-11-25",
            "2026-11-24",
            "2026-11-23",
        ]
        trashed_folders = {e["name"] for e in drive_entries.values() if e["trashed"]}
        assert trashed_folders == {"2026-11-21", "2026-11-22"}

        # Verify Emergency Mirror folder received all 6 always-latest files too
        em_id = last_res["emergency_folder_id"]
        assert em_id is not None
        em_names = {u["name"] for u in last_res["emergency_uploaded"]}
        assert em_names == {
            "00-START-HERE-Family-Financial-Guide.pdf",
            "Accounts-Directory-Latest.csv",
            "Recurring-Bills-and-Subscriptions-Latest.csv",
            "Monarch-Money-Export-Latest.zip",
            "Quicken-Simplifi-Export-Latest.zip",
            "Sol-Full-Backup-Latest.backup",
        }
        # Verify the Emergency Family Guide is a valid PDF
        em_guide = next(
            e for e in drive_entries.values()
            if e["name"] == "00-START-HERE-Family-Financial-Guide.pdf" and em_id in e["parents"]
        )
        assert em_guide["content"].startswith(b"%PDF-")
        assert len(em_guide["content"]) > 1500

        # Simulate user dragging & renaming the Emergency folder into Important Documents/In Case of Emergency
        drive_entries[em_id]["parents"] = ["user_existing_ice_folder"]
        drive_entries[em_id]["name"] = "Household Finances"
        next_res = gdrive_service.run_google_drive_backup(settings, backup_date="2026-11-30", http_fn=fake_http)
        # Must update the EXACT same moved/renamed folder ID (zero duplicate folders!)
        assert next_res["emergency_folder_id"] == em_id

        # 4. Wipe DB and restore directly from Google Drive's newest .backup snapshot
        assert client.post("/api/demo/reset").status_code == 200
        assert len(client.get("/api/transactions").json()["transactions"]) == 0

        listed_after = gdrive_service.list_drive_backups(settings, http_fn=fake_http)
        newest = listed_after["snapshots"][0]
        restored = gdrive_service.restore_from_google_drive(
            settings,
            file_id=newest["backup_file_id"],
            folder_id=newest["folder_id"],
            http_fn=fake_http,
        )
        assert restored["status"] == "restored"
        assert restored["counts"]["transactions"] == 1
        assert len(client.get("/api/transactions").json()["transactions"]) == 1


def test_zillow_property_tracking_monthly_cadence_and_net_worth(tmp_path, monkeypatch):
    """
    Verifies:
    1. extract_zpid parses raw ZPID, Zillow homedetails URL, and query URLs cleanly.
    2. Adding a Zillow property fetches Zestimate ($638,600) via RapidAPI zillow-scraper-api2,
       auto-names from street address, stores rent_zestimate & last_sold_price, and balances
       against a -$500,000 mortgage to produce +$138,600 Net Worth automatically.
    3. Monthly sync cadence skips calling RapidAPI a second time in the same month (1 call/month),
       while force=True (1-tap Refresh Zestimate) fetches immediately.
    """
    import json
    from datetime import date

    from fastapi.testclient import TestClient

    from sol.backend import zillow_service
    from sol.backend.config import get_settings
    from sol.backend.db import get_db
    from sol.backend.main import app

    assert zillow_service.extract_zpid("39075378") == "39075378"
    assert (
        zillow_service.extract_zpid("https://www.zillow.com/homedetails/3-Park-Gate-Dr-Edison-NJ-08820/39075378_zpid/")
        == "39075378"
    )
    assert zillow_service.extract_zpid("https://example.com/property?zpid=39075378") == "39075378"

    db_file = tmp_path / "zillow_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    call_count = {"n": 0}
    zestimate_val = {"v": 638600}

    def fake_zillow_http(method, url, headers=None, timeout=25):
        call_count["n"] += 1
        assert "zpid=39075378" in url
        assert headers and headers.get("x-rapidapi-key") == "test-rapidapi-key"
        payload = {
            "data": {
                "zpid": "39075378",
                "url": "https://www.zillow.com/homedetails/39075378_zpid/",
                "address": {
                    "street_address": "3 Park Gate Dr #1003",
                    "city": "Edison",
                    "state": "NJ",
                    "zipcode": "08820",
                },
                "property": {
                    "zpid": 39075378,
                    "property_type": "Townhouse",
                    "price": 630000,
                    "zestimate": zestimate_val["v"],
                    "rent_zestimate": 3056,
                    "last_sold_price": 630000,
                    "bedrooms": 2,
                    "bathrooms": 3,
                    "living_area": 1486,
                    "year_built": 1983,
                    "street_address": "3 Park Gate Dr #1003",
                    "city": "Edison",
                    "state": "NJ",
                    "zipcode": "08820",
                },
            }
        }
        return 200, json.dumps(payload).encode("utf-8")

    monkeypatch.setattr(zillow_service, "_default_http", fake_zillow_http)

    with TestClient(app) as client:
        # Save encrypted RapidAPI key
        r = client.put("/api/zillow/settings", json={"rapidapi_key": "test-rapidapi-key"})
        assert r.status_code == 200
        assert r.json()["configured"] is True

        # Add Mortgage loan (-$500,000)
        r = client.post(
            "/api/accounts",
            json={
                "name": "Mortgage",
                "account_type": "loan",
                "tracking_mode": "balance_only",
                "initial_balance": -500000.0,
            },
        )
        assert r.status_code == 200

        # Add Zillow property by URL (no nickname -> auto-fills street address)
        r = client.post(
            "/api/zillow/properties",
            json={
                "zillow_zpid": "https://www.zillow.com/homedetails/39075378_zpid/",
                "sync_cadence": "monthly",
                "sync_day": 1,
                "fetch_now": True,
            },
        )
        assert r.status_code == 200
        body = r.json()
        acct_id = body["id"]
        assert body["name"] == "3 Park Gate Dr #1003"
        assert body["zillow_zpid"] == "39075378"
        assert body["sync"]["zestimate"] == 638600.0
        assert call_count["n"] == 1

        # Verify accounts response includes parsed property_meta & Zestimate balance
        accts = client.get("/api/accounts").json()["accounts"]
        prop_acct = next(a for a in accts if a["id"] == acct_id)
        assert prop_acct["current_balance"] == 638600.0
        assert prop_acct["property_meta"]["rent_zestimate"] == 3056.0
        assert prop_acct["property_meta"]["last_sold_price"] == 630000.0

        # Net Worth automatically cancels Home (+$638,600) against Mortgage (-$500,000) = +$138,600
        dash = client.get("/api/dashboard").json()
        assert dash["net_worth"]["current_net_worth"] == 138600.0

        # Monthly cadence guard: calling sync_all_zillow_accounts again this month uses 0 API calls
        settings = get_settings(str(db_file))
        with get_db(str(db_file)) as conn:
            res_same_month = zillow_service.sync_all_zillow_accounts(
                conn, settings=settings, today=date.today(), force=False
            )
        assert res_same_month[0]["status"] == "skipped_cadence"
        assert call_count["n"] == 1

        # 1-tap manual refresh endpoint forces an update (1 API call)
        zestimate_val["v"] = 642500
        r = client.post(f"/api/accounts/{acct_id}/zillow-refresh")
        assert r.status_code == 200
        assert r.json()["zestimate"] == 642500.0
        assert call_count["n"] == 2

        dash2 = client.get("/api/dashboard").json()
        assert dash2["net_worth"]["current_net_worth"] == 142500.0


def test_account_reorder_type_change_and_family_continuity_exports(tmp_path, monkeypatch):
    """
    Verifies:
    1. Reordering accounts via POST /api/accounts/reorder persists order in GET /api/accounts.
    2. Changing account_type and institution_name via PATCH /api/accounts/{id} updates cleanly.
    3. GET /api/export/family-guide.html, /api/export/accounts-directory.csv, and /api/export/recurring.csv
       include all accounts (with where they are held), recurring bills (autopay vs manual + schedule),
       and Monarch/Simplifi continuation instructions.
    """
    from fastapi.testclient import TestClient

    from sol.backend.main import app

    db_file = tmp_path / "continuity_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    with TestClient(app) as client:
        a1 = client.post(
            "/api/accounts",
            json={"name": "Checking", "institution_name": "Chase", "account_type": "checking", "initial_balance": 5000.0},
        ).json()["id"]
        a2 = client.post(
            "/api/accounts",
            json={"name": "Retirement", "institution_name": "Vanguard", "account_type": "savings", "initial_balance": 120000.0},
        ).json()["id"]
        a3 = client.post(
            "/api/accounts",
            json={"name": "Home Loan", "institution_name": "Rocket Mortgage", "account_type": "loan", "initial_balance": -450000.0},
        ).json()["id"]

        # Reorder to [a3, a1, a2]
        r = client.post("/api/accounts/reorder", json={"ordered_ids": [a3, a1, a2]})
        assert r.status_code == 200
        ids = [a["id"] for a in client.get("/api/accounts").json()["accounts"]]
        assert ids == [a3, a1, a2]

        # Change account_type from savings -> investment and update institution_name
        r = client.patch(
            f"/api/accounts/{a2}",
            json={"account_type": "investment", "institution_name": "Fidelity Investments"},
        )
        assert r.status_code == 200
        accts = {a["id"]: a for a in client.get("/api/accounts").json()["accounts"]}
        assert accts[a2]["account_type"] == "investment"
        assert accts[a2]["institution_name"] == "Fidelity Investments"

        # Add 2 recurring bills (1 autopay, 1 manual pay quarterly)
        assert client.post(
            "/api/bills",
            json={
                "name": "Netflix",
                "expected_amount": 22.99,
                "frequency": "monthly",
                "due_day": 15,
                "is_autopay": 1,
                "is_subscription": 1,
                "account_id": a1,
            },
        ).status_code == 200
        assert client.post(
            "/api/bills",
            json={
                "name": "Property Tax",
                "expected_amount": 2600.0,
                "frequency": "monthly",
                "interval_count": 3,
                "anchor_date": "2026-02-01",
                "is_autopay": 0,
                "is_subscription": 0,
                "account_id": a1,
            },
        ).status_code == 200

        # Check Accounts Directory CSV
        dir_resp = client.get("/api/export/accounts-directory.csv")
        assert dir_resp.status_code == 200
        dir_csv = dir_resp.text
        assert "Institution (Where Held)" in dir_csv
        assert "Fidelity Investments" in dir_csv
        assert "Rocket Mortgage" in dir_csv
        assert "Investment / Retirement" in dir_csv

        # Check Recurring CSV
        rec_resp = client.get("/api/export/recurring.csv")
        assert rec_resp.status_code == 200
        rec_csv = rec_resp.text
        assert "Netflix" in rec_csv
        assert "Property Tax" in rec_csv
        assert "No (Manual Pay)" in rec_csv
        assert "Yes (Autopay)" in rec_csv
        assert "Quarterly" in rec_csv

        # Check Family Financial Guide PDF + HTML
        pdf_resp = client.get("/api/export/family-guide.pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers.get("content-type", "").startswith("application/pdf")
        assert pdf_resp.content.startswith(b"%PDF-")
        assert len(pdf_resp.content) > 1500

        guide_resp = client.get("/api/export/family-guide.html")
        assert guide_resp.status_code == 200
        html_body = guide_resp.text
        assert "Household Financial Guide" in html_body
        assert "Fidelity Investments" in html_body
        assert "Rocket Mortgage" in html_body
        assert "Property Tax" in html_body
        assert "Bills NOT on Autopay" in html_body
        assert "Monarch Money" in html_body
        assert "Quicken Simplifi" in html_body


def test_notification_bell_alerts_plaid_zillow_and_gdrive(tmp_path, monkeypatch):
    """
    Verifies GET /api/alerts, GET /api/dashboard (alerts field), and POST /api/alerts/clear
    surface Plaid 2FA/reauth errors, RapidAPI/Zillow errors, and Google Drive errors cleanly.
    """
    from fastapi.testclient import TestClient

    from sol.backend import gdrive_service, zillow_service
    from sol.backend.config import get_settings
    from sol.backend.db import get_db
    from sol.backend.main import app

    db_file = tmp_path / "alerts_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    with TestClient(app) as client:
        # Clean start -> 0 alerts
        res0 = client.get("/api/alerts").json()
        assert res0["count"] == 0
        assert res0["has_errors"] is False

        # 1. Trigger a Plaid 2FA/reauth error
        with get_db(str(db_file)) as conn:
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, name, status, last_error)
                VALUES ('plaid', 'item_reauth_1', 'Chase', 'needs_reauth', 'ITEM_LOGIN_REQUIRED: 2FA expired')
                """
            )

        # 2. Trigger a RapidAPI/Zillow error (add property with API key configured, force failed refresh)
        assert client.put("/api/zillow/settings", json={"rapidapi_key": "bad-key"}).status_code == 200

        def fail_zillow_http(method, url, headers=None, timeout=25):
            raise zillow_service.ZillowApiError("RapidAPI authorization error (HTTP 403): Not subscribed")

        monkeypatch.setattr(zillow_service, "_default_http", fail_zillow_http)
        z_resp = client.post(
            "/api/zillow/properties",
            json={"zillow_zpid": "39075378", "name": "My Home", "fetch_now": True},
        )
        assert z_resp.status_code == 200
        z_acct_id = z_resp.json()["id"]
        assert z_resp.json()["sync_error"] is not None

        # 3. Trigger a Google Drive error
        settings = get_settings(str(db_file))
        gdrive_service._update_state(settings, last_error="Google sign-in expired or was revoked.")

        # Verify all 3 show up on GET /api/alerts and GET /api/dashboard
        res = client.get("/api/alerts").json()
        assert res["count"] == 3
        assert res["has_errors"] is True
        sources = {a["source"] for a in res["alerts"]}
        assert sources == {"plaid", "zillow", "gdrive"}

        dash_alerts = client.get("/api/dashboard").json()["alerts"]
        assert dash_alerts["count"] == 3

        # Clear Google Drive and Zillow alerts cleanly; Plaid stays until re-authenticated
        clr1 = client.post("/api/alerts/clear", json={"source": "gdrive"}).json()
        assert clr1["count"] == 2
        clr2 = client.post("/api/alerts/clear", json={"source": "zillow", "account_id": z_acct_id}).json()
        assert clr2["count"] == 1
        assert clr2["alerts"][0]["source"] == "plaid"

        # 4. Exact user scenario: Wrong RapidAPI key on Refresh Zestimate (POST /api/accounts/{id}/zillow-refresh)
        # Must NOT roll back property_meta.last_zestimate_error when returning HTTP 502!
        refresh_resp = client.post(f"/api/accounts/{z_acct_id}/zillow-refresh")
        assert refresh_resp.status_code == 502
        after_refresh = client.get("/api/alerts").json()
        assert any(a["source"] == "zillow" and a.get("account_id") == z_acct_id for a in after_refresh["alerts"])

        # 5. Wrong Plaid credentials on POST /api/plaid/link-token must also appear on the bell
        from sol.backend.providers.plaid_provider import PlaidApiError, PlaidProvider

        def fail_link_token(self, *args, **kwargs):
            raise PlaidApiError("INVALID_API_KEYS: invalid client_id or secret", error_code="INVALID_API_KEYS")

        monkeypatch.setattr(PlaidProvider, "create_link_token", fail_link_token)
        plaid_resp = client.post("/api/plaid/link-token", json={"product_scope": "transactions"})
        assert plaid_resp.status_code == 400
        after_plaid = client.get("/api/alerts").json()
        assert any(a["id"] == "plaid-api-error" and "INVALID_API_KEYS" in a["detail"] for a in after_plaid["alerts"])

        # Dismissing the Plaid API error clears it while keeping the needs_reauth institution alert
        clr_p = client.post("/api/alerts/clear", json={"source": "plaid"}).json()
        assert not any(a["id"] == "plaid-api-error" for a in clr_p["alerts"])
        assert any(a["source"] == "plaid" for a in clr_p["alerts"])

        # 6. Wrong Google OAuth Client ID on POST /api/gdrive/connect must also appear on the bell
        assert (
            client.put(
                "/api/gdrive/settings",
                json={"google_client_id": "bad-client-id", "google_client_secret": "bad-secret"},
            ).status_code
            == 200
        )

        def fail_gdrive_http(method, url, data=None, headers=None, timeout=60):
            raise gdrive_service.DriveHttpError(400, '{"error":"invalid_client","error_description":"The OAuth client was not found."}')

        monkeypatch.setattr(gdrive_service, "_default_http", fail_gdrive_http)
        gd_conn = client.post("/api/gdrive/connect")
        assert gd_conn.status_code == 502
        after_gd = client.get("/api/alerts").json()
        assert any(a["source"] == "gdrive" and "invalid_client" in a["detail"] for a in after_gd["alerts"])


def test_manual_account_plaid_takeover_preserves_imports_and_cutoff(tmp_path, monkeypatch):
    """
    Verifies both workflows for setting up manual accounts + importing history first, then attaching Plaid:
      1. Explicit takeover via POST /api/accounts/{manual_id}/attach-plaid:
         - Keeps manual account's name, order, imported history, balances, and `sync_start_date` cutoff
         - Drops Plaid transactions before cutoff, fuzzy-merges overlapping post-cutoff transactions
           without duplicates, moves genuinely new transactions, reparents bills/rules, and deletes
           the duplicate Plaid shell account.
      2. Automatic takeover during initial sync_single_institution when mask + account_type uniquely
         matches an unlinked manual account, honoring its `sync_start_date` cutoff immediately.
    """
    from fastapi.testclient import TestClient

    from sol.backend.crypto import encrypt_secret
    from sol.backend.db import get_db
    from sol.backend.main import app
    from sol.backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_single_institution

    db_file = tmp_path / "takeover_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    with TestClient(app) as client:
        # --- PART 1: Explicit takeover via POST /api/accounts/{manual_id}/attach-plaid ---
        m_resp = client.post(
            "/api/accounts",
            json={
                "name": "My Primary Checking",
                "institution_name": "Chase Manual",
                "account_type": "checking",
                "tracking_mode": "transactions",
                "sync_cadence": "manual",
                "sync_start_date": "2026-04-01",
                "initial_balance": 4500.0,
            },
        )
        assert m_resp.status_code == 200
        manual_id = m_resp.json()["id"]

        # Seed imported CSV transactions and historical balance on the manual account
        with get_db(str(db_file)) as conn:
            conn.execute(
                """
                INSERT INTO account_balances (account_id, balance_date, current_balance, source)
                VALUES (?, '2026-03-31', 4200.0, 'csv')
                """,
                (manual_id,),
            )
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount,
                    merchant_raw, merchant_clean, notes, is_reviewed
                ) VALUES
                    (?, 'csv_old_1', '2026-03-15', -64.25, 'TRADER JOES #102', 'Trader Joe''s', 'Imported March groceries', 1),
                    (?, 'csv_overlap_1', '2026-04-03', -18.50, 'BLUE BOTTLE COFFEE', 'Blue Bottle', 'Keep my note!', 1)
                """,
                (manual_id, manual_id),
            )

        # Simulate a Plaid link that created a separate shell account (different name & no matching mask)
        class SeparatePlaidProvider(SyncProvider):
            provider_name = "plaid"

            def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
                return ProviderSyncResult(
                    accounts=[
                        NormalizedAccount(
                            external_account_id="plaid_acct_chk_9999",
                            name="TOTAL CHECKING",
                            official_name="Chase Total Checking",
                            mask="9999",
                            account_type="checking",
                            current_balance=4890.10,
                            available_balance=4890.10,
                        )
                    ],
                    added=[
                        # Before cutoff -> must be dropped on takeover!
                        NormalizedTransaction(
                            external_tx_id="plaid_tx_pre_cutoff",
                            external_account_id="plaid_acct_chk_9999",
                            tx_date="2026-03-15",
                            amount=-64.25,
                            merchant_raw="TRADER JOES #102",
                            merchant_clean="Trader Joes",
                        ),
                        # Post-cutoff overlap with csv_overlap_1 -> must fuzzy-link without duplicating!
                        NormalizedTransaction(
                            external_tx_id="plaid_tx_overlap",
                            external_account_id="plaid_acct_chk_9999",
                            tx_date="2026-04-04",
                            amount=-18.50,
                            merchant_raw="SQ *BLUE BOTTLE COFFEE",
                            merchant_clean="Blue Bottle Coffee",
                        ),
                        # Post-cutoff brand new -> must move cleanly onto manual_id!
                        NormalizedTransaction(
                            external_tx_id="plaid_tx_new",
                            external_account_id="plaid_acct_chk_9999",
                            tx_date="2026-04-06",
                            amount=-52.00,
                            merchant_raw="SHELL OIL 1234",
                            merchant_clean="Shell",
                        ),
                    ],
                    next_cursor="cur_1",
                    status="ok",
                )

        with get_db(str(db_file)) as conn:
            inst_id = int(
                conn.execute(
                    """
                    INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status)
                    VALUES ('plaid', 'item_chase_1', 'Chase', ?, 'ok')
                    """,
                    (encrypt_secret("tok-chase-1", str(key_file)),),
                ).lastrowid
            )
            sync_single_institution(
                conn, inst_id, provider=SeparatePlaidProvider(), today=date(2026, 4, 7), force_write=True
            )
            plaid_shell_id = int(
                conn.execute("SELECT id FROM accounts WHERE external_account_id = 'plaid_acct_chk_9999'").fetchone()["id"]
            )
            assert plaid_shell_id != manual_id

            # Add colliding balance date on Plaid shell (should NOT overwrite manual's 2026-03-31 CSV balance)
            conn.execute(
                """
                INSERT INTO account_balances (account_id, balance_date, current_balance, source)
                VALUES (?, '2026-03-31', 9999.99, 'sync')
                """,
                (plaid_shell_id,),
            )
            # Add a bill & rule pointing at the Plaid shell to ensure reparenting
            bill_id = int(
                conn.execute(
                    "INSERT INTO bills (name, expected_amount, account_id) VALUES ('Internet', 80.0, ?)",
                    (plaid_shell_id,),
                ).lastrowid
            )
            rule_id = int(
                conn.execute(
                    "INSERT INTO rules (match_merchant_regex, match_account_id, set_merchant) VALUES ('SHELL', ?, 'Shell Gas')",
                    (plaid_shell_id,),
                ).lastrowid
            )

        # Perform explicit takeover!
        take_resp = client.post(
            f"/api/accounts/{manual_id}/attach-plaid",
            json={"plaid_account_id": plaid_shell_id},
        )
        assert take_resp.status_code == 200
        take = take_resp.json()
        assert take["manual_account_id"] == manual_id
        assert take["removed_plaid_account_id"] == plaid_shell_id
        assert take["sync_start_date"] == "2026-04-01"
        assert take["sync_cadence"] == "daily"
        assert take["tx_skipped_cutoff"] == 1
        assert take["tx_linked_existing"] == 1
        assert take["tx_moved"] == 1
        assert take["balances_merged"] == 1  # 2026-04-07 added; 2026-03-31 preserved!

        # Verify final account, transactions, balances, bill, and rule
        accts = client.get("/api/accounts").json()["accounts"]
        assert len(accts) == 1
        acct = accts[0]
        assert acct["id"] == manual_id
        assert acct["name"] == "My Primary Checking"
        assert acct["institution_provider"] == "plaid"
        assert acct["institution_name"] == "Chase"
        assert acct["external_account_id"] == "plaid_acct_chk_9999"
        assert acct["mask"] == "9999"
        assert acct["sync_start_date"] == "2026-04-01"
        assert acct["sync_cadence"] == "daily"

        with get_db(str(db_file)) as conn:
            txs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM transactions WHERE account_id = ? ORDER BY tx_date ASC, id ASC",
                    (manual_id,),
                ).fetchall()
            ]
            assert len(txs) == 3  # csv_old_1 + linked csv_overlap_1 + moved plaid_tx_new (0 duplicates!)
            assert txs[0]["external_tx_id"] == "csv_old_1"
            assert txs[0]["notes"] == "Imported March groceries"
            assert txs[1]["external_tx_id"] == "plaid_tx_overlap"
            assert txs[1]["merchant_clean"] == "Blue Bottle"
            assert txs[1]["notes"] == "Keep my note!"
            assert txs[2]["external_tx_id"] == "plaid_tx_new"

            # Verify CSV balance on 2026-03-31 was NOT overwritten, while 2026-04-07 was merged
            bal_0331 = conn.execute(
                "SELECT current_balance, source FROM account_balances WHERE account_id = ? AND balance_date = '2026-03-31'",
                (manual_id,),
            ).fetchone()
            assert bal_0331["current_balance"] == 4200.0
            assert bal_0331["source"] == "csv"
            bal_0407 = conn.execute(
                "SELECT current_balance FROM account_balances WHERE account_id = ? AND balance_date = '2026-04-07'",
                (manual_id,),
            ).fetchone()
            assert bal_0407["current_balance"] == 4890.10

            # Verify bill & rule reparented
            assert conn.execute("SELECT account_id FROM bills WHERE id = ?", (bill_id,)).fetchone()["account_id"] == manual_id
            assert conn.execute("SELECT match_account_id FROM rules WHERE id = ?", (rule_id,)).fetchone()["match_account_id"] == manual_id

        # --- PART 2: Smart auto-takeover on initial sync when mask + account_type uniquely matches ---
        cc_resp = client.post(
            "/api/accounts",
            json={
                "name": "Amex Gold (Mine)",
                "institution_name": "Amex",
                "mask": "7712",
                "account_type": "credit",
                "tracking_mode": "transactions",
                "sync_cadence": "manual",
                "sync_start_date": "2026-05-01",
            },
        )
        assert cc_resp.status_code == 200
        manual_cc_id = cc_resp.json()["id"]

        class AutoMatchPlaidProvider(SyncProvider):
            provider_name = "plaid"

            def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
                return ProviderSyncResult(
                    accounts=[
                        NormalizedAccount(
                            external_account_id="plaid_amex_7712",
                            name="American Express Gold Card",
                            official_name="American Express Gold Card",
                            mask="7712",
                            account_type="credit",
                            current_balance=-320.40,
                        )
                    ],
                    added=[
                        NormalizedTransaction(
                            external_tx_id="amex_pre_cutoff",
                            external_account_id="plaid_amex_7712",
                            tx_date="2026-04-20",
                            amount=-45.00,
                            merchant_raw="OLD DINNER",
                            merchant_clean="Old Dinner",
                        ),
                        NormalizedTransaction(
                            external_tx_id="amex_post_cutoff",
                            external_account_id="plaid_amex_7712",
                            tx_date="2026-05-04",
                            amount=-32.50,
                            merchant_raw="NEW LUNCH",
                            merchant_clean="New Lunch",
                        ),
                    ],
                    next_cursor="amex_c1",
                    status="ok",
                )

        with get_db(str(db_file)) as conn:
            amex_inst_id = int(
                conn.execute(
                    """
                    INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status)
                    VALUES ('plaid', 'item_amex_1', 'American Express', ?, 'ok')
                    """,
                    (encrypt_secret("tok-amex-1", str(key_file)),),
                ).lastrowid
            )
            auto_res = sync_single_institution(
                conn, amex_inst_id, provider=AutoMatchPlaidProvider(), today=date(2026, 5, 5), force_write=True
            )
            assert auto_res["accounts_taken_over"] == 1
            assert auto_res["tx_skipped_cutoff"] == 1
            assert auto_res["tx_added"] == 1

            cc_row = conn.execute("SELECT * FROM accounts WHERE id = ?", (manual_cc_id,)).fetchone()
            assert cc_row["name"] == "Amex Gold (Mine)"
            assert cc_row["external_account_id"] == "plaid_amex_7712"
            assert cc_row["sync_start_date"] == "2026-05-01"
            assert cc_row["sync_cadence"] == "daily"
            # No duplicate account was created!
            assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 2


def test_csv_account_detection_setup_and_import_workflow(tmp_path, monkeypatch):
    """
    Verifies the end-to-end Monarch CSV -> Account Setup confirmation -> Bulk Create -> Import flow
    for both Transactions CSV and Balance History CSV (including renamed accounts via account_map_json).
    """
    import json

    from fastapi.testclient import TestClient

    from sol.backend.main import app

    db_file = tmp_path / "csv_setup_test.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")

    monarch_tx_csv = "\n".join(
        [
            "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags,Owner",
            "2026-03-10,Whole Foods,Groceries,Chase Sapphire Reserve (...4821),WHOLEFDS #102,, -95.40,,Joint",
            "2026-03-15,Employer Payroll,Paycheck,BOA Checking,DIRECT DEP,, 4200.00,,Eric",
            "2026-03-20,Dividend Reinvest,Interest & Dividends,Vanguard 401(k),VANGUARD DIV,, 125.00,,Joint",
        ]
    )

    monarch_bal_csv = "\n".join(
        [
            "Date,Balance,Account",
            "2026-02-28,-418000.00,Rocket Mortgage",
            "2026-03-31,-415000.00,Rocket Mortgage",
            "2026-03-31,12500.00,BOA Checking",
        ]
    )

    with TestClient(app) as client:
        # 1. Preview Monarch Transactions CSV with 0 accounts in Sol
        prev = client.post(
            "/api/csv/preview",
            files={"file": ("monarch_transactions.csv", monarch_tx_csv.encode("utf-8"), "text/csv")},
            data={"preset": "monarch"},
        )
        assert prev.status_code == 200
        skipped = prev.json()["summary"]["skipped_accounts"]
        assert len(skipped) == 3
        by_csv = {s["csv_name"]: s for s in skipped}
        assert by_csv["Chase Sapphire Reserve (...4821)"]["inferred_account_type"] == "credit"
        assert by_csv["Chase Sapphire Reserve (...4821)"]["inferred_institution_name"] == "Chase"
        assert by_csv["Chase Sapphire Reserve (...4821)"]["inferred_mask"] == "4821"
        assert by_csv["Chase Sapphire Reserve (...4821)"]["can_create"] is True

        assert by_csv["BOA Checking"]["inferred_account_type"] == "checking"
        assert by_csv["BOA Checking"]["inferred_institution_name"] == "Bank of America"
        assert by_csv["BOA Checking"]["inferred_owner"] == "Eric"

        assert by_csv["Vanguard 401(k)"]["inferred_account_type"] == "investment"
        assert by_csv["Vanguard 401(k)"]["inferred_institution_name"] == "Vanguard"

        # Standalone detect-accounts endpoint also works cleanly
        det = client.post(
            "/api/csv/detect-accounts",
            files={"file": ("monarch_transactions.csv", monarch_tx_csv.encode("utf-8"), "text/csv")},
        )
        assert det.status_code == 200
        assert det.json()["csv_kind"] == "transactions"
        assert len(det.json()["missing_accounts"]) == 3

        # 2. Confirm & bulk-create accounts (renaming "BOA Checking" -> "Primary Checking" + setting cutoffs!)
        bulk_resp = client.post(
            "/api/accounts/bulk-create",
            json={
                "accounts": [
                    {
                        "csv_name": "Chase Sapphire Reserve (...4821)",
                        "name": "Chase Sapphire Reserve (...4821)",
                        "account_type": "credit",
                        "institution_name": "Chase",
                        "mask": "4821",
                        "tracking_mode": "transactions",
                        "sync_start_date": "2026-03-10",
                    },
                    {
                        "csv_name": "BOA Checking",
                        "name": "Primary Checking",
                        "account_type": "checking",
                        "institution_name": "Bank of America",
                        "tracking_mode": "transactions",
                        "sync_start_date": "2026-03-15",
                        "owner": "Eric",
                    },
                    {
                        "csv_name": "Vanguard 401(k)",
                        "name": "Vanguard 401(k)",
                        "account_type": "investment",
                        "institution_name": "Vanguard",
                        "tracking_mode": "transactions",
                    },
                ]
            },
        )
        assert bulk_resp.status_code == 200
        bulk = bulk_resp.json()
        assert len(bulk["created"]) == 3
        acct_map = bulk["account_map"]
        assert set(acct_map.keys()) == {
            "Chase Sapphire Reserve (...4821)",
            "BOA Checking",
            "Vanguard 401(k)",
        }

        # 3. Commit Transactions CSV using account_map_json -> all 3 rows import, 0 skipped!
        commit_resp = client.post(
            "/api/csv/commit",
            files={"file": ("monarch_transactions.csv", monarch_tx_csv.encode("utf-8"), "text/csv")},
            data={"preset": "monarch", "account_map_json": json.dumps(acct_map)},
        )
        assert commit_resp.status_code == 200
        cjson = commit_resp.json()
        assert cjson["inserted"] == 3
        assert cjson["skipped_missing_account_count"] == 0

        # 4. Preview Monarch Balance CSV -> BOA Checking matches via account_map, Rocket Mortgage detected!
        bprev = client.post(
            "/api/csv/balances/preview",
            files={"file": ("monarch_balances.csv", monarch_bal_csv.encode("utf-8"), "text/csv")},
            data={"account_map_json": json.dumps(acct_map)},
        )
        assert bprev.status_code == 200
        bp = bprev.json()
        assert bp["ready_count"] == 1
        assert bp["matched_accounts"] == ["Primary Checking"]
        assert len(bp["skipped_accounts"]) == 1
        rm = bp["skipped_accounts"][0]
        assert rm["csv_name"] == "Rocket Mortgage"
        assert rm["inferred_account_type"] == "loan"
        assert rm["inferred_institution_name"] == "Rocket Mortgage"
        assert rm["inferred_tracking_mode"] == "balance_only"
        assert rm["latest_balance"] == -415000.0

        # Create Rocket Mortgage & import all 3 balance snapshots
        bulk2 = client.post(
            "/api/accounts/bulk-create",
            json={
                "accounts": [
                    {
                        "csv_name": "Rocket Mortgage",
                        "name": "Rocket Mortgage",
                        "account_type": "loan",
                        "institution_name": "Rocket Mortgage",
                        "tracking_mode": "balance_only",
                    }
                ]
            },
        )
        assert bulk2.status_code == 200
        acct_map.update(bulk2.json()["account_map"])

        bimp = client.post(
            "/api/csv/balances",
            files={"file": ("monarch_balances.csv", monarch_bal_csv.encode("utf-8"), "text/csv")},
            data={"account_map_json": json.dumps(acct_map)},
        )
        assert bimp.status_code == 200
        assert bimp.json()["upserted"] == 3
        assert bimp.json()["skipped_missing_account_count"] == 0

        # 5. Visually identical names with iOS curly apostrophes (’), NBSP (\u00a0),
        # double spaces, or en-dashes (–) MUST match existing Sol accounts (0 skipped)!
        assert (
            client.post(
                "/api/accounts",
                json={"name": "Eric\u2019s  Checking \u2013 Main", "account_type": "checking"},
            ).status_code
            == 200
        )
        tricky_csv = "\n".join(
            [
                "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags",
                "2026-04-01,Coffee Shop,Coffee,Eric's\u00a0Checking - Main,COFFEE SHOP,,-5.50,",
            ]
        )
        tricky_prev = client.post(
            "/api/csv/preview",
            files={"file": ("tricky.csv", tricky_csv.encode("utf-8"), "text/csv")},
            data={"preset": "monarch"},
        )
        assert tricky_prev.status_code == 200
        tsum = tricky_prev.json()["summary"]
        assert tsum["skipped_missing_account_count"] == 0
        assert tsum["skipped_accounts"] == []
        assert tsum["new_count"] == 1


def test_close_and_reopen_account_lifecycle(tmp_path, monkeypatch):
    """
    Verifies full Close & Reopen Account lifecycle:
      1. Closing zeroes the current balance ($0.00) while preserving historical Net Worth points.
      2. Plaid sync (even force_write=True) and Zillow refresh (even force=True) are completely blocked.
      3. Past transactions remain included in Spending Plan and Reports.
      4. Closed accounts are completely removed from the Emergency Guide HTML & Accounts Directory CSV.
      5. Reopening restores prior sync cadence & balance, returns the account to the Emergency Guide,
         and allows Plaid/Zillow syncs again.
    """
    from fastapi.testclient import TestClient

    from backend import main as main_mod
    from backend.budget_service import get_monthly_budget_view, get_net_worth_history, get_reports_view
    from backend.continuity_service import build_family_financial_guide_html, export_accounts_directory_csv
    from backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider
    from backend.sync_service import link_plaid_institution, sync_single_institution
    from backend.zillow_service import sync_zillow_account

    db_file = tmp_path / "close_reopen.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    init_db(str(db_file))

    class FakePlaid(SyncProvider):
        def __init__(self):
            self.balance = 4200.0
            self.extra_txs: list[NormalizedTransaction] = []
            self.removed_ids: list[str] = []

        def exchange_public_token(self, public_token: str) -> dict:
            return {"access_token": "tok_close_test", "item_id": "item_close_test"}

        def sync_institution(self, decrypted_credential: str, sync_cursor=None, product_scope="transactions"):
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount(
                        external_account_id="ext_close_chk",
                        name="Old Checking",
                        official_name="Old Checking Account",
                        mask="9999",
                        account_type="checking",
                        current_balance=self.balance,
                        available_balance=self.balance,
                    )
                ],
                added=list(self.extra_txs),
                modified=[],
                removed_external_tx_ids=list(self.removed_ids),
                next_cursor="cur_close_2",
            )

    fake_plaid = FakePlaid()
    fake_plaid.extra_txs = [
        NormalizedTransaction(
            external_tx_id="tx_hist_1",
            external_account_id="ext_close_chk",
            tx_date="2026-11-10",
            amount=-125.00,
            merchant_raw="TRADER JOES #10",
            merchant_clean="Trader Joes",
        )
    ]

    with get_db(str(db_file)) as conn:
        seed_default_categories(conn)
        groceries = conn.execute("SELECT id FROM categories WHERE name = 'Groceries'").fetchone()["id"]
        linked = link_plaid_institution(
            conn,
            public_token="pub_close",
            institution_name="Old Bank",
            plaid_institution_id="ins_oldbank",
            provider=fake_plaid,
        )
        inst_id = linked["institution_id"]
        acct_id = conn.execute(
            "SELECT id FROM accounts WHERE external_account_id = 'ext_close_chk'"
        ).fetchone()["id"]
        conn.execute("UPDATE transactions SET category_id = ? WHERE external_tx_id = 'tx_hist_1'", (groceries,))
        # Seed an earlier historical balance snapshot so we verify historical Net Worth is preserved
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, source)
            VALUES (?, '2026-11-01', 4200.0, 'sync')
            """,
            (acct_id,),
        )
        conn.execute(
            "DELETE FROM account_balances WHERE account_id = ? AND balance_date != '2026-11-01'",
            (acct_id,),
        )

    with TestClient(main_mod.app) as client:
        # Also create a Zillow property account with a historical value
        z_resp = client.post(
            "/api/zillow/properties",
            json={
                "name": "Sold Condo",
                "zillow_zpid": "55566677",
                "initial_balance": 350000.0,
                "fetch_now": False,
            },
        )
        assert z_resp.status_code == 200
        z_acct_id = z_resp.json()["id"]

        # Verify both appear in Emergency Guide before closing
        with get_db(str(db_file)) as conn:
            guide_before = build_family_financial_guide_html(conn, backup_date="2026-11-20")
            csv_before = export_accounts_directory_csv(conn)
            assert "Old Checking" in guide_before
            assert "Sold Condo" in guide_before
            assert "Old Checking" in csv_before
            assert "Sold Condo" in csv_before

        # Close the Plaid account on 2026-11-20
        close_resp = client.post(f"/api/accounts/{acct_id}/close", json={"closed_at": "2026-11-20"})
        assert close_resp.status_code == 200
        assert close_resp.json()["closed"] is True
        assert close_resp.json()["current_balance"] == 0.0

        # Close the Zillow property too
        z_close = client.post(f"/api/accounts/{z_acct_id}/close", json={"closed_at": "2026-11-20"})
        assert z_close.status_code == 200
        assert z_close.json()["current_balance"] == 0.0

        # Verify accounts API reflects closed state & $0.00 balance
        accts_by_id = {a["id"]: a for a in client.get("/api/accounts").json()["accounts"]}
        assert accts_by_id[acct_id]["is_closed"] == 1
        assert accts_by_id[acct_id]["closed_at"] == "2026-11-20"
        assert accts_by_id[acct_id]["current_balance"] == 0.0
        assert accts_by_id[acct_id]["sync_cadence"] == "manual"
        assert accts_by_id[z_acct_id]["is_closed"] == 1
        assert accts_by_id[z_acct_id]["current_balance"] == 0.0

        # Verify closed Zillow property does NOT trigger missing-key alert!
        alerts_after_close = client.get("/api/alerts").json()["alerts"]
        assert not any(a["source"] == "zillow" for a in alerts_after_close)

        # Verify Emergency Guide HTML & Accounts CSV completely omit closed accounts
        with get_db(str(db_file)) as conn:
            guide_closed = build_family_financial_guide_html(conn, backup_date="2026-11-20")
            csv_closed = export_accounts_directory_csv(conn)
            assert "Old Checking" not in guide_closed
            assert "Sold Condo" not in guide_closed
            assert "Old Checking" not in csv_closed
            assert "Sold Condo" not in csv_closed

            # Verify historical Net Worth keeps $4,200 on 2026-11-01 and drops to $0 on 2026-11-20
            nw = get_net_worth_history(conn)
            pts_by_date = {p["date"]: p["net_worth"] for p in nw["points"]}
            assert pts_by_date["2026-11-01"] == 4200.0
            assert nw["current_net_worth"] == 0.0

            # Verify historical transaction STILL appears in Spending Plan & Reports!
            budget_view = get_monthly_budget_view(conn, month="2026-11")
            assert budget_view["waterfall"]["total_all_spent"] == 125.0
            reports_view = get_reports_view(conn, start_month="2026-11", end_month="2026-11")
            assert reports_view["summary"]["total_spending"] == 125.0
            assert reports_view["summary"]["tx_count"] == 1

            # Attempt Plaid sync (even force_write=True!) -> MUST NOT write balance, add tx, or remove tx!
            fake_plaid.balance = 9999.0
            fake_plaid.extra_txs = [
                NormalizedTransaction(
                    external_tx_id="tx_should_skip",
                    external_account_id="ext_close_chk",
                    tx_date="2026-11-25",
                    amount=-50.0,
                    merchant_raw="SHOULD NOT IMPORT",
                    merchant_clean="Should Not Import",
                )
            ]
            fake_plaid.removed_ids = ["tx_hist_1"]
            sync_res = sync_single_institution(conn, inst_id, provider=fake_plaid, force_write=True)
            assert sync_res["balances_written"] == 0
            assert sync_res["tx_added"] == 0
            assert sync_res["tx_removed"] == 0

            # Existing transaction must remain untouched, and no new tx added
            tx_ids = {r["external_tx_id"] for r in conn.execute("SELECT external_tx_id FROM transactions").fetchall()}
            assert tx_ids == {"tx_hist_1"}

            # Attempt Zillow sync (even force=True!) -> MUST be skipped_closed without hitting HTTP!
            z_sync = sync_zillow_account(
                conn,
                z_acct_id,
                force=True,
                http_fn=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should not call Zillow API when closed")),
            )
            assert z_sync["status"] == "skipped_closed"

        # Reopen both accounts -> balances, sync cadences, Emergency Guide, and sync capability all restored!
        reopen_resp = client.post(f"/api/accounts/{acct_id}/reopen")
        assert reopen_resp.status_code == 200
        rj = reopen_resp.json()
        assert rj["reopened"] is True
        assert rj["sync_cadence"] == "daily"
        assert rj["current_balance"] == 4200.0

        z_reopen = client.post(f"/api/accounts/{z_acct_id}/reopen")
        assert z_reopen.status_code == 200
        assert z_reopen.json()["sync_cadence"] == "weekly"
        assert z_reopen.json()["current_balance"] == 350000.0

        with get_db(str(db_file)) as conn:
            guide_reopened = build_family_financial_guide_html(conn, backup_date="2026-11-25")
            csv_reopened = export_accounts_directory_csv(conn)
            assert "Old Checking" in guide_reopened
            assert "Sold Condo" in guide_reopened
            assert "Old Checking" in csv_reopened

            # Now Plaid sync works again!
            fake_plaid.removed_ids = []
            sync_after = sync_single_institution(conn, inst_id, provider=fake_plaid, force_write=True)
            assert sync_after["balances_written"] == 1
            assert sync_after["tx_added"] == 1


def test_account_group_ordering_and_balance_history_graphs(tmp_path, monkeypatch):
    """
    Verifies:
    1. POST /api/accounts/group-order persists custom Overview type-group order in GET /api/dashboard & GET /api/accounts.
    2. GET /api/balances/history returns single-account and forward-filled combined series for
       Investments and Zillow / Real Estate properties, excluding closed accounts from combined groups.
    3. DELETE /api/balances/{id} cleanly removes a single snapshot.
    """
    from fastapi.testclient import TestClient
    from backend.main import app

    db_file = tmp_path / "group_and_history.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    init_db(str(db_file))

    with TestClient(app) as client:
        # 1. Custom Overview group order
        custom_order = [
            "Investments & Retirement",
            "Cash & Banking",
            "Real Estate & Loans",
            "Credit Cards",
        ]
        r_ord = client.post("/api/accounts/group-order", json={"group_order": custom_order})
        assert r_ord.status_code == 200
        saved_order = r_ord.json()["group_order"]
        assert saved_order == [
            "Investments & Retirement",
            "Cash & Banking",
            "Real Estate & Assets",
            "Loans & Mortgages",
            "Credit Cards",
            "Other Accounts",
        ]

        dash = client.get("/api/dashboard").json()
        assert dash["account_group_order"] == saved_order
        accts_resp = client.get("/api/accounts").json()
        assert accts_resp["account_group_order"] == saved_order

        # 2. Create two investment accounts, one closed investment, and two properties (one Zillow)
        inv1 = client.post(
            "/api/accounts",
            json={"name": "Fidelity 401k", "account_type": "investment", "tracking_mode": "balance_only"},
        ).json()["id"]
        inv2 = client.post(
            "/api/accounts",
            json={"name": "Vanguard IRA", "account_type": "investment", "tracking_mode": "balance_only"},
        ).json()["id"]
        inv_closed = client.post(
            "/api/accounts",
            json={"name": "Old Brokerage", "account_type": "investment", "tracking_mode": "balance_only"},
        ).json()["id"]
        prop1 = client.post(
            "/api/accounts",
            json={
                "name": "3 Park Gate Dr",
                "account_type": "asset",
                "tracking_mode": "balance_only",
                "zillow_zpid": "12345678",
            },
        ).json()["id"]
        prop2 = client.post(
            "/api/accounts",
            json={"name": "Lake Cabin", "account_type": "asset", "tracking_mode": "balance_only"},
        ).json()["id"]

        # Record staggered daily snapshots to verify forward-fill on combined graph
        client.post(
            "/api/balances/checkin",
            json={"balance_date": "2026-11-01", "entries": [{"account_id": inv1, "current_balance": 100000}, {"account_id": inv2, "current_balance": 50000}, {"account_id": inv_closed, "current_balance": 10000}]},
        )
        client.post(
            "/api/balances/checkin",
            json={"balance_date": "2026-11-02", "entries": [{"account_id": inv1, "current_balance": 102500}]},
        )
        client.post(
            "/api/balances/checkin",
            json={"balance_date": "2026-11-03", "entries": [{"account_id": inv2, "current_balance": 51500}]},
        )
        client.post(f"/api/accounts/{inv_closed}/close", json={"closed_at": "2026-11-02"})

        client.post(
            "/api/balances/checkin",
            json={"balance_date": "2026-10-01", "entries": [{"account_id": prop1, "current_balance": 650000}, {"account_id": prop2, "current_balance": 200000}]},
        )
        client.post(
            "/api/balances/checkin",
            json={"balance_date": "2026-11-01", "entries": [{"account_id": prop1, "current_balance": 662000}]},
        )

        # Single investment history
        h_single = client.get(f"/api/balances/history?account_id={inv1}").json()
        assert h_single["mode"] == "single"
        assert len(h_single["accounts"]) == 1
        assert [p["total"] for p in h_single["points"]] == [100000.0, 102500.0]
        assert h_single["summary"]["change_amount"] == 2500.0

        # Combined investments history (excludes closed account, forward-fills inv2 on 11-02 & inv1 on 11-03)
        h_inv = client.get("/api/balances/history?group=investments").json()
        assert h_inv["mode"] == "combined"
        assert {a["id"] for a in h_inv["accounts"]} == {inv1, inv2}
        pts = {p["date"]: p for p in h_inv["points"]}
        assert pts["2026-11-01"]["total"] == 150000.0
        assert pts["2026-11-02"]["total"] == 152500.0
        assert pts["2026-11-03"]["total"] == 154000.0
        assert pts["2026-11-03"]["by_account"][str(inv1)] == 102500.0
        assert pts["2026-11-03"]["by_account"][str(inv2)] == 51500.0
        assert h_inv["summary"]["current_value"] == 154000.0
        assert h_inv["summary"]["change_amount"] == 4000.0

        # Combined Zillow / properties history
        h_prop = client.get("/api/balances/history?group=zillow").json()
        assert {a["id"] for a in h_prop["accounts"]} == {prop1, prop2}
        p_pts = {p["date"]: p["total"] for p in h_prop["points"]}
        assert p_pts["2026-10-01"] == 850000.0
        assert p_pts["2026-11-01"] == 862000.0

        # Delete a snapshot cleanly
        snap_to_del = next(s["id"] for s in h_single["snapshots"] if s["balance_date"] == "2026-11-02")
        r_del = client.delete(f"/api/balances/{snap_to_del}")
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
        h_after = client.get(f"/api/balances/history?account_id={inv1}").json()
        assert len(h_after["points"]) == 1
        assert h_after["points"][0]["date"] == "2026-11-01"


def test_sync_all_daily_only_skips_monthly_and_manual_2fa_institutions(tmp_path, monkeypatch):
    """
    Verifies:
    1. Sync All (daily_only=True) syncs daily accounts and skips institutions whose accounts
       are monthly or manual WITHOUT calling the Plaid provider (preventing 2FA triggers).
    2. Within a mixed institution (1 daily + 1 monthly account), daily_only=True updates ONLY
       the daily account's balance & transactions and leaves the monthly account untouched.
    3. Explicitly syncing a single monthly/2FA institution with daily_only=False & force_write=True
       still syncs that single bank on demand.
    """
    from backend.crypto import encrypt_secret
    from backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider
    from backend.sync_service import sync_single_institution

    db_file = tmp_path / "daily_only_sync.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    init_db(str(db_file))

    called_creds: list[str] = []

    class TrackingPlaid(SyncProvider):
        def sync_institution(self, decrypted_credential: str, sync_cursor=None, product_scope="transactions"):
            called_creds.append(decrypted_credential)
            if decrypted_credential == "tok_mixed":
                return ProviderSyncResult(
                    accounts=[
                        NormalizedAccount("ext_daily", "Daily Checking", None, "1111", "checking", 3500.0),
                        NormalizedAccount("ext_monthly_mix", "Monthly IRA", None, "2222", "investment", 88000.0),
                    ],
                    added=[
                        NormalizedTransaction("tx_d1", "ext_daily", "2026-11-29", -25.0, "COFFEE", "Coffee"),
                        NormalizedTransaction("tx_m1", "ext_monthly_mix", "2026-11-29", -10.0, "FEE", "Fee"),
                    ],
                    next_cursor="cur_mix_2",
                    status="ok",
                )
            return ProviderSyncResult(
                accounts=[NormalizedAccount("ext_2fa", "2FA Bank", None, "3333", "checking", 9999.0)],
                added=[],
                next_cursor="cur_2fa_2",
                status="ok",
            )

    provider = TrackingPlaid()
    with get_db(str(db_file)) as conn:
        i_mix = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_mix', 'Mixed Bank', ?, 'ok')",
                (encrypt_secret("tok_mixed"),),
            ).lastrowid
        )
        i_2fa_monthly = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_2fa_m', '2FA Monthly Bank', ?, 'ok')",
                (encrypt_secret("tok_2fa_monthly"),),
            ).lastrowid
        )
        i_2fa_manual = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_2fa_man', '2FA Manual Bank', ?, 'ok')",
                (encrypt_secret("tok_2fa_manual"),),
            ).lastrowid
        )

        a_daily = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_daily', 'Daily Checking', 'checking', 'transactions', 'daily')",
                (i_mix,),
            ).lastrowid
        )
        a_monthly_mix = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_monthly_mix', 'Monthly IRA', 'investment', 'transactions', 'monthly')",
                (i_mix,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_2fa', '2FA Monthly Acct', 'checking', 'transactions', 'monthly')",
            (i_2fa_monthly,),
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_2fa_man', '2FA Manual Acct', 'checking', 'transactions', 'manual')",
            (i_2fa_manual,),
        )

        # Sync All with daily_only=True across all 3 institutions
        r_mix = sync_single_institution(conn, i_mix, provider=provider, force_write=False, daily_only=True)
        r_2fa_m = sync_single_institution(conn, i_2fa_monthly, provider=provider, force_write=False, daily_only=True)
        r_2fa_man = sync_single_institution(conn, i_2fa_manual, provider=provider, force_write=False, daily_only=True)

        assert r_mix["status"] == "ok"
        assert r_mix["balances_written"] == 1
        # v1.36.11 (#1): daily_only only gates balance writes so per-Item cursor advances never drop transactions
        assert r_mix["tx_added"] == 2
        assert r_2fa_m["status"] == "skipped_cadence"
        assert r_2fa_man["status"] == "skipped_cadence"

        # Crucial: Plaid was NEVER called for either 2FA institution!
        assert called_creds == ["tok_mixed"]

        # Inside mixed bank: daily account got balance + tx; monthly account skipped balance write but preserved its tx!
        assert conn.execute("SELECT COUNT(*) FROM account_balances WHERE account_id = ?", (a_daily,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM account_balances WHERE account_id = ?", (a_monthly_mix,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id = ?", (a_daily,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id = ?", (a_monthly_mix,)).fetchone()[0] == 1

        # Explicit single-bank sync on the 2FA monthly bank STILL works when user triggers it directly
        r_single = sync_single_institution(conn, i_2fa_monthly, provider=provider, force_write=True, daily_only=False)
        assert r_single["status"] == "ok"
        assert "tok_2fa_monthly" in called_creds


def test_linked_transfers_default_category_to_transfer(temp_db: str):
    """
    Verifies:
    1. Auto-linked transfer pairs default both sides to the 'Transfer' category even if one side
       was Uncategorized and the other side was misclassified as 'Other Income'.
    2. Manually linked transfer pairs via link_transfer_pair also default both sides to 'Transfer'.
    3. normalize_linked_transfer_categories backfills pre-existing linked pairs cleanly.
    """
    from backend.transfer_service import (
        auto_link_transfers,
        get_default_transfer_category_id,
        link_transfer_pair,
        normalize_linked_transfer_categories,
    )

    with get_db(temp_db) as conn:
        seed_default_categories(conn)
        xfer_cat_id = get_default_transfer_category_id(conn)
        assert xfer_cat_id is not None
        other_inc_id = int(
            conn.execute("SELECT id FROM categories WHERE name = 'Other Income'").fetchone()["id"]
        )

        chk_id = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('BOA Checking', 'checking')").lastrowid)
        cc_id = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('BOA Premium Rewards', 'credit')").lastrowid)

        # Pair 1: Auto-linked pair (Uncategorized + Other Income -> both become Transfer)
        t_out = int(
            conn.execute(
                "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-29', -4000.00, 'PAYMENT TO ACCT #8623', 'Payment To Acct #8623', NULL)",
                (chk_id,),
            ).lastrowid
        )
        t_in = int(
            conn.execute(
                "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-29', 4000.00, 'PENDING PAYMENT', 'Pending Payment', ?)",
                (cc_id, other_inc_id),
            ).lastrowid
        )

        res = auto_link_transfers(conn)
        assert res["linked_pairs"] == 1
        r_out = conn.execute("SELECT category_id, transfer_peer_tx_id FROM transactions WHERE id = ?", (t_out,)).fetchone()
        r_in = conn.execute("SELECT category_id, transfer_peer_tx_id FROM transactions WHERE id = ?", (t_in,)).fetchone()
        assert r_out["transfer_peer_tx_id"] == t_in
        assert r_in["transfer_peer_tx_id"] == t_out
        assert r_out["category_id"] == xfer_cat_id
        assert r_in["category_id"] == xfer_cat_id

        # Pair 2: Manually linked pair via link_transfer_pair
        m_out = int(
            conn.execute(
                "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-15', -250.00, 'MANUAL XFER', 'Manual Xfer', NULL)",
                (chk_id,),
            ).lastrowid
        )
        m_in = int(
            conn.execute(
                "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-15', 250.00, 'MANUAL XFER', 'Manual Xfer', ?)",
                (cc_id, other_inc_id),
            ).lastrowid
        )
        l_res = link_transfer_pair(conn, m_out, m_in)
        assert l_res["category_id"] == xfer_cat_id
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (m_out,)).fetchone()["category_id"] == xfer_cat_id
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (m_in,)).fetchone()["category_id"] == xfer_cat_id

        # Backfill helper fixes pre-existing linked pairs that had stale non-transfer categories
        conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (other_inc_id, t_in))
        fixed = normalize_linked_transfer_categories(conn)
        assert fixed == 1
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (t_in,)).fetchone()["category_id"] == xfer_cat_id


def test_mcp_oauth21_and_full_crud_tools(tmp_path, monkeypatch):
    """
    End-to-end verification of Sol's built-in MCP Server & OAuth 2.1 flow:
    1. Unauthenticated /mcp returns 401 with RFC 9728 WWW-Authenticate header.
    2. Discovery endpoints (/.well-known/oauth-protected-resource & oauth-authorization-server)
       emit HTTPS URLs from configured public_url.
    3. Static OAuth 2.1 + PKCE S256 flow (consent passcode -> code -> access + refresh token)
       succeeds and rejects wrong passcode / wrong PKCE verifier.
    4. MCP initialize, tools/list, and tools/call perform full CRUD across:
       accounts, category groups, categories, budget targets, recurring bills, transactions, and reports.
    5. Switching to Read-Only mode hides write tools & blocks write calls; revoking disconnects immediately.
    """
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlparse

    from fastapi.testclient import TestClient
    from backend.main import app

    db_file = tmp_path / "mcp_oauth.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    init_db(str(db_file))

    with TestClient(app) as client:
        # 1. Enable MCP with public Cloudflare domain & strict static credentials (DCR off)
        r_cfg = client.put(
            "/api/mcp/settings",
            json={
                "enabled": True,
                "allow_writes": True,
                "allow_dcr": False,
                "public_url": "https://sol.example.com",
            },
        )
        assert r_cfg.status_code == 200
        cfg = r_cfg.json()
        assert cfg["enabled"] is True
        assert cfg["mcp_url"] == "https://sol.example.com/mcp"
        client_id = cfg["client_id"]
        client_secret = cfg["client_secret"]
        passcode = cfg["passcode"]

        # Unauthenticated /mcp -> 401 with resource_metadata header
        r_unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r_unauth.status_code == 401
        assert "resource_metadata=" in r_unauth.headers.get("www-authenticate", "")

        # Discovery metadata uses public HTTPS origin and omits registration_endpoint when DCR=False
        pr_meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert pr_meta["resource"] == "https://sol.example.com/mcp"
        assert pr_meta["authorization_servers"] == ["https://sol.example.com"]
        as_meta = client.get("/.well-known/oauth-authorization-server").json()
        assert as_meta["authorization_endpoint"] == "https://sol.example.com/oauth/authorize"
        assert as_meta["token_endpoint"] == "https://sol.example.com/oauth/token"
        assert "registration_endpoint" not in as_meta

        # DCR is blocked when allow_dcr=False
        r_dcr_blocked = client.post(
            "/oauth/register",
            json={"client_name": "Probe", "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r/x"]},
        )
        assert r_dcr_blocked.status_code == 403

        # 2. OAuth 2.1 + PKCE S256 flow
        verifier = "test_pkce_verifier_string_1234567890_abcdefghijklmnopqrstuvwxyz"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        redirect_uri = "https://oauth-redirect.googleusercontent.com/r/sol-test"

        # Wrong passcode is rejected
        r_bad_pass = client.post(
            "/oauth/authorize",
            data={
                "decision": "approve",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "st_1",
                "scope": "sol:read sol:write",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "WRONG-PASS",
            },
            follow_redirects=False,
        )
        assert r_bad_pass.status_code == 400

        # Correct passcode issues authorization code redirect
        r_auth = client.post(
            "/oauth/authorize",
            data={
                "decision": "approve",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": "st_1",
                "scope": "sol:read sol:write",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": passcode,
            },
            follow_redirects=False,
        )
        assert r_auth.status_code == 302
        qs = parse_qs(urlparse(r_auth.headers["location"]).query)
        assert qs["state"] == ["st_1"]
        auth_code = qs["code"][0]

        # Exchange code for access + refresh tokens
        r_tok = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
        )
        assert r_tok.status_code == 200
        tok = r_tok.json()
        access_token = tok["access_token"]
        refresh_token = tok["refresh_token"]
        headers = {"Authorization": f"Bearer {access_token}"}

        # 3. MCP initialize & tools/list
        r_init = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        )
        assert r_init.status_code == 200
        assert r_init.json()["result"]["serverInfo"]["name"] == "Sol Household Finance"

        r_list = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert "create_transaction" in tool_names
        assert "set_budget_target" in tool_names
        assert "create_category_group" in tool_names
        assert "create_recurring_bill" in tool_names

        def call_tool(name: str, args: dict):
            resp = client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 99, "method": "tools/call", "params": {"name": name, "arguments": args}},
            )
            assert resp.status_code == 200
            result = resp.json()["result"]
            assert not result.get("isError"), result
            return result["structuredContent"]

        # 4. Full CRUD via MCP: Account -> Category Group -> Category -> Budget -> Bill -> Transaction -> Report
        acct = call_tool("create_account", {"name": "MCP Checking", "account_type": "checking", "initial_balance": 5000})
        acct_id = acct["id"]

        grp = call_tool("create_category_group", {"name": "Dining Out", "section": "expense", "include_in_budget": 1})
        grp_id = grp["id"]
        cat = call_tool("create_category", {"group_id": grp_id, "name": "Coffee Shops", "include_in_budget": 1})
        cat_id = cat["id"]

        call_tool("set_budget_target", {"month": "2026-11", "scope_type": "category", "category_id": cat_id, "planned_amount": 150.0})
        bill = call_tool(
            "create_recurring_bill",
            {"name": "Fiber Internet", "expected_amount": 85.0, "due_day": 15, "frequency": "monthly", "account_id": acct_id},
        )
        assert bill["id"] > 0

        tx = call_tool(
            "create_transaction",
            {
                "account_id": acct_id,
                "tx_date": "2026-11-20",
                "amount": -12.50,
                "merchant_raw": "BLUE BOTTLE COFFEE",
                "merchant_clean": "Blue Bottle",
                "category_id": cat_id,
                "notes": "Added via Gemini MCP",
            },
        )
        tx_id = tx["id"]
        call_tool("update_transaction", {"tx_id": tx_id, "amount": -14.00, "tags": "coffee,mcp"})

        plan = call_tool("get_spending_plan", {"month": "2026-11"})
        assert plan["waterfall"]["total_category_planned"] == 150.0
        assert plan["waterfall"]["total_category_spent"] == 14.0

        # 5. Token refresh rotates access token cleanly
        r_ref = client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        )
        assert r_ref.status_code == 200
        new_headers = {"Authorization": f"Bearer {r_ref.json()['access_token']}"}

        # 6. Read-Only mode blocks writes while keeping reads working
        client.put("/api/mcp/settings", json={"allow_writes": False})
        r_ro = client.post(
            "/mcp",
            headers=new_headers,
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "delete_transaction", "arguments": {"tx_id": tx_id}}},
        )
        assert r_ro.json()["result"]["isError"] is True

        # 7. Revoking sessions immediately returns 401
        client.post("/api/mcp/revoke", json={})
        r_revoked = client.post("/mcp", headers=new_headers, json={"jsonrpc": "2.0", "id": 6, "method": "ping"})
        assert r_revoked.status_code == 401


def test_mcp_cloudflare_access_managed_oauth_jwt(tmp_path, monkeypatch):
    """
    Verifies Cloudflare Access Managed OAuth (`Cf-Access-Jwt-Assertion`) RS256 verification:
    valid JWT passes /mcp without Bearer token, while wrong AUD, tampered signature,
    expired JWT, and disabled mode are all rejected with 401.
    """
    import base64
    import json
    import time
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from fastapi.testclient import TestClient
    from sol.backend.main import app
    import sol.backend.mcp_service as mcp_mod

    db_file = tmp_path / "sol_mcp_cf.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    # Generate RSA-2048 keypair and preload JWKS cache for the test team domain
    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_key = priv_key.public_key()
    team_domain = "https://soltest.cloudflareaccess.com"
    expected_aud = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"
    kid = "cf-test-kid-1"
    monkeypatch.setitem(mcp_mod._CF_JWKS_CACHE, team_domain, (time.time(), {kid: pub_key}))

    def b64u(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    def make_jwt(payload: dict, *, tamper: bool = False) -> str:
        hdr = b64u(json.dumps({"alg": "RS256", "kid": kid, "typ": "JWT"}).encode("utf-8"))
        pay = b64u(json.dumps(payload).encode("utf-8"))
        sig = priv_key.sign(f"{hdr}.{pay}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        if tamper:
            sig = bytes([sig[0] ^ 0xFF]) + sig[1:]
        return f"{hdr}.{pay}.{b64u(sig)}"

    with TestClient(app) as client:
        r_cfg = client.put(
            "/api/mcp/settings",
            json={
                "enabled": True,
                "allow_writes": True,
                "public_url": "https://sol.example.com",
                "cf_access_enabled": True,
                "cf_team_domain": "soltest",
                "cf_aud": expected_aud,
            },
        )
        assert r_cfg.status_code == 200
        cfg = r_cfg.json()
        assert cfg["cf_access_enabled"] is True
        assert cfg["cf_team_domain"] == team_domain
        assert cfg["cf_aud"] == expected_aud

        now = int(time.time())
        valid_jwt = make_jwt(
            {
                "iss": team_domain,
                "aud": [expected_aud],
                "email": "eric@example.com",
                "exp": now + 600,
                "iat": now - 5,
            }
        )

        # Valid Cf-Access-Jwt-Assertion succeeds on /mcp with no Bearer token
        r_ok = client.post(
            "/mcp",
            headers={"Cf-Access-Jwt-Assertion": valid_jwt},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_accounts", "arguments": {}}},
        )
        assert r_ok.status_code == 200
        assert not r_ok.json()["result"].get("isError")

        # Audit log records Cloudflare Access identity
        st = client.get("/api/mcp/status").json()
        assert any("Cloudflare Access (eric@example.com)" in row.get("client", "") for row in st["recent_audit"])

        # Wrong AUD -> 401
        bad_aud_jwt = make_jwt({"iss": team_domain, "aud": ["wrong_aud"], "email": "eric@example.com", "exp": now + 600})
        assert client.post("/mcp", headers={"Cf-Access-Jwt-Assertion": bad_aud_jwt}, json={"jsonrpc": "2.0", "id": 2, "method": "ping"}).status_code == 401

        # Tampered signature -> 401
        tampered_jwt = make_jwt({"iss": team_domain, "aud": [expected_aud], "email": "eric@example.com", "exp": now + 600}, tamper=True)
        assert client.post("/mcp", headers={"Cf-Access-Jwt-Assertion": tampered_jwt}, json={"jsonrpc": "2.0", "id": 3, "method": "ping"}).status_code == 401

        # Expired JWT -> 401
        expired_jwt = make_jwt({"iss": team_domain, "aud": [expected_aud], "email": "eric@example.com", "exp": now - 120})
        assert client.post("/mcp", headers={"Cf-Access-Jwt-Assertion": expired_jwt}, json={"jsonrpc": "2.0", "id": 4, "method": "ping"}).status_code == 401

        # Disabled cf_access_enabled -> 401
        client.put("/api/mcp/settings", json={"cf_access_enabled": False})
        assert client.post("/mcp", headers={"Cf-Access-Jwt-Assertion": valid_jwt}, json={"jsonrpc": "2.0", "id": 5, "method": "ping"}).status_code == 401


def test_recurring_transfer_paid_and_opt_in_budget_reports(tmp_path, monkeypatch):
    """
    Verifies:
    1. A recurring transfer (e.g. $1,000 Property Tax/Sewer to savings) always marks Paid on Recurring.
    2. Transfers are hidden from Budget & Reports by default.
    3. Checking include_transfer_in_budget / include_transfer_in_reports on Recurring or Transaction
       explicitly includes the transfer in Budget and/or Reports without double-counting the inflow leg.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = tmp_path / "sol_recurring_xfer.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        chk = client.post("/api/accounts", json={"name": "BOA Checking", "account_type": "checking", "initial_balance": 5000}).json()["id"]
        sav = client.post("/api/accounts", json={"name": "BOA Savings", "account_type": "savings", "initial_balance": 10000}).json()["id"]

        # Create a Transfer category
        grp = client.post("/api/category-groups", json={"name": "Transfers", "section": "transfer", "budget_bucket": "transfer", "include_in_budget": 0}).json()["id"]
        xfer_cat = client.post("/api/categories", json={"group_id": grp, "name": "Transfer", "budget_bucket": "transfer", "include_in_budget": 0}).json()["id"]

        # Create recurring Property Tax/Sewer bill ($1,000 due Day 3)
        bill_id = client.post(
            "/api/bills",
            json={
                "name": "Property Tax/Sewer",
                "expected_amount": 1000.0,
                "due_day": 3,
                "frequency": "monthly",
                "account_id": chk,
                "match_merchant_regex": "Property Tax/Sewer",
            },
        ).json()["id"]

        # Create linked transfer pair (-$1,000 Checking linked to bill, +$1,000 Savings)
        out_tx = client.post(
            "/api/transactions",
            json={
                "account_id": chk,
                "tx_date": "2026-11-03",
                "amount": -1000.0,
                "merchant_raw": "Property Tax/Sewer",
                "merchant_clean": "Property Tax/Sewer",
                "category_id": xfer_cat,
                "is_transfer": 1,
                "is_bill": 1,
                "bill_id": bill_id,
            },
        ).json()["id"]
        client.post(
            "/api/transactions",
            json={
                "account_id": sav,
                "tx_date": "2026-11-03",
                "amount": 1000.0,
                "merchant_raw": "Property Tax/Sewer",
                "merchant_clean": "Property Tax/Sewer",
                "category_id": xfer_cat,
                "is_transfer": 1,
            },
        )

        # 1. Default state: Recurring shows Paid, but transfer is hidden from Budget & Reports
        b1 = client.get("/api/budget?month=2026-11").json()
        rec1 = next(r for r in b1["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec1["is_paid"] is True
        assert rec1["actual_paid"] == 1000.0
        assert rec1["is_transfer_bill"] is True
        assert rec1["counts_in_budget"] is False
        assert b1["waterfall"]["planned_bills_total"] == 0.0
        assert b1["waterfall"]["actual_bills_paid"] == 0.0

        rep1 = client.get("/api/reports?start_month=2026-11&end_month=2026-11").json()
        assert rep1["summary"]["total_spending"] == 0.0

        # 2. Check "Show Transfer in Budget" on Recurring -> counts in Budget, still hidden in Reports
        r_upd = client.patch(f"/api/bills/{bill_id}", json={"include_transfer_in_budget": 1})
        assert r_upd.status_code == 200
        b2 = client.get("/api/budget?month=2026-11").json()
        rec2 = next(r for r in b2["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec2["counts_in_budget"] is True
        assert b2["waterfall"]["planned_bills_total"] == 1000.0
        assert b2["waterfall"]["actual_bills_paid"] == 1000.0
        assert b2["waterfall"]["remaining_unpaid_bills"] == 0.0

        rep2 = client.get("/api/reports?start_month=2026-11&end_month=2026-11").json()
        assert rep2["summary"]["total_spending"] == 0.0

        # 3. Check "Show Transfer in Reports" on Recurring -> counts $1,000 outflow in Reports
        client.patch(f"/api/bills/{bill_id}", json={"include_transfer_in_reports": 1})
        rep3 = client.get("/api/reports?start_month=2026-11&end_month=2026-11").json()
        assert rep3["summary"]["total_spending"] == 1000.0
        assert rep3["summary"]["total_bills_spending"] == 1000.0

        # 4. Standalone transfer transaction opt-in via Transaction checkboxes
        standalone_tx = client.post(
            "/api/transactions",
            json={
                "account_id": chk,
                "tx_date": "2026-11-10",
                "amount": -250.0,
                "merchant_raw": "Extra Savings Transfer",
                "category_id": xfer_cat,
                "is_transfer": 1,
            },
        ).json()["id"]
        # Hidden by default
        rep4 = client.get("/api/reports?start_month=2026-11&end_month=2026-11").json()
        assert rep4["summary"]["total_spending"] == 1000.0
        # Opt in on transaction
        client.patch(f"/api/transactions/{standalone_tx}", json={"include_transfer_in_reports": 1, "include_transfer_in_budget": 1})
        rep5 = client.get("/api/reports?start_month=2026-11&end_month=2026-11").json()
        assert rep5["summary"]["total_spending"] == 1250.0
        assert out_tx > 0


def test_simplifi_transfer_to_account_counterpart_plaid_attach_and_sync(tmp_path, monkeypatch):
    """
    Verifies Simplifi-style `Transfer - <Account>`:
    1. Categorizing a transaction as `Transfer - Chase Sapphire` when Chase has no tx yet
       auto-creates a linked manual counterpart (`manual_xfer_*`) in Chase with `Transfer - BOA Checking`.
    2. When Plaid later downloads the real Chase payment (even with totally different bank text),
       Sol attaches Plaid's external_tx_id onto the manual counterpart without creating a duplicate.
    3. `POST /api/transfers/sync` backfills `transfer_account_id` on already-linked pairs.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app
    from sol.backend.providers.base import NormalizedTransaction
    from sol.backend.sync_service import _upsert_synced_transaction

    db_file = tmp_path / "sol_simplifi_xfer.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        chk = client.post("/api/accounts", json={"name": "BOA Checking", "account_type": "checking", "initial_balance": 5000}).json()["id"]
        cc = client.post("/api/accounts", json={"name": "Chase Sapphire", "account_type": "credit", "initial_balance": -1200}).json()["id"]

        # Create a single checking outflow (-$450) with no counterpart in Chase yet
        tx_id = client.post(
            "/api/transactions",
            json={
                "account_id": chk,
                "tx_date": "2026-11-15",
                "amount": -450.0,
                "merchant_raw": "CHASE CREDIT CRD EPAY",
            },
        ).json()["id"]

        # Mark as Transfer - Chase Sapphire -> auto-creates manual counterpart in Chase
        r_upd = client.patch(f"/api/transactions/{tx_id}", json={"transfer_account_id": cc})
        assert r_upd.status_code == 200
        upd = r_upd.json()
        assert upd["transfer"]["action"] == "created"
        assert upd["transfer"]["created"] is True
        peer_id = upd["transfer"]["peer_tx_id"]

        # Both sides display Transfer - <Peer Account>
        txs = client.get("/api/transactions?month=2026-11").json()["transactions"]
        by_id = {t["id"]: t for t in txs}
        assert by_id[tx_id]["transfer_account_name"] == "Chase Sapphire"
        assert by_id[peer_id]["transfer_account_name"] == "BOA Checking"
        assert by_id[peer_id]["amount"] == 450.0
        assert by_id[peer_id]["transfer_peer_tx_id"] == tx_id

        # Now Plaid downloads the real +$450 payment on Chase 1 day later with different bank wording
        with get_db() as conn:
            ntx = NormalizedTransaction(
                external_account_id="plaid_acct_cc",
                external_tx_id="plaid_chase_pmt_450",
                tx_date="2026-11-16",
                amount=450.0,
                merchant_raw="PAYMENT THANK YOU - WEB",
                merchant_clean="Payment Thank You",
                is_pending=False,
            )
            res = _upsert_synced_transaction(conn, cc, ntx, [], [], {})
            assert res == "matched_existing"
            # Still only 1 transaction in Chase (no duplicate!), linked to BOA Checking, now holding Plaid's ext_id
            chase_rows = conn.execute("SELECT * FROM transactions WHERE account_id = ?", (cc,)).fetchall()
            assert len(chase_rows) == 1
            assert chase_rows[0]["id"] == peer_id
            assert chase_rows[0]["external_tx_id"] == "plaid_chase_pmt_450"
            assert chase_rows[0]["merchant_clean"] == "Payment Thank You"
            assert chase_rows[0]["merchant_raw"] == "PAYMENT THANK YOU - WEB"
            assert chase_rows[0]["tx_date"] == "2026-11-16"
            assert chase_rows[0]["transfer_peer_tx_id"] == tx_id
            assert chase_rows[0]["transfer_account_id"] == chk

            # Simulate an older already-linked transfer missing transfer_account_id -> POST /api/transfers/sync backfills it
            conn.execute("UPDATE transactions SET transfer_account_id = NULL WHERE id = ?", (tx_id,))

        r_sync = client.post("/api/transfers/sync")
        assert r_sync.status_code == 200
        assert r_sync.json()["backfilled_rows"] >= 1
        txs2 = client.get("/api/transactions?month=2026-11").json()["transactions"]
        assert next(t for t in txs2 if t["id"] == tx_id)["transfer_account_id"] == cc


def test_mcp_rule_partial_patch_guard_list_transactions_and_run_report(tmp_path, monkeypatch):
    """
    Regression test for v1.25.1 MCP incident fixes:
    1. MCP `update_rule` performs a true partial PATCH (preserving omitted match_merchant_regex,
       set_bill_id, set_is_bill) and `apply_now=True` only touches matching transactions.
    2. Creating or updating a rule with zero match criteria is rejected (HTTP 400 / MCP error),
       and `rule_matches_tx` refuses to match any transaction if all match criteria are empty.
    3. MCP `list_transactions` succeeds with default/filtered args (no FastAPI Query object leak).
    4. MCP `run_report` succeeds cleanly (no unexpected `include_hidden` kwarg TypeError).
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app, _dispatch_mcp_tool
    from sol.backend.rules import rule_matches_tx

    db_file = tmp_path / "sol_mcp_incident_fixes.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    # Belt-and-suspenders guard in rule_matches_tx
    assert rule_matches_tx(
        {"match_merchant_regex": None, "match_account_id": None, "min_amount": None, "max_amount": None},
        {"merchant_raw": "ANYTHING", "merchant_clean": "Anything", "account_id": 1, "amount": -50.0},
    ) is False

    with TestClient(app) as client:
        acct = client.post(
            "/api/accounts",
            json={"name": "Checking", "account_type": "checking", "initial_balance": 2000},
        ).json()["id"]
        grp = client.post(
            "/api/category-groups",
            json={"name": "Living", "section": "expense"},
        ).json()["id"]
        cat_a = client.post("/api/categories", json={"group_id": grp, "name": "Groceries"}).json()["id"]
        cat_b = client.post("/api/categories", json={"group_id": grp, "name": "Dining"}).json()["id"]
        cat_c = client.post("/api/categories", json={"group_id": grp, "name": "Utilities"}).json()["id"]

        bill_id = client.post(
            "/api/bills",
            json={"name": "SoCalGas", "expected_amount": 100.0, "due_day": 15, "category_id": cat_c},
        ).json()["id"]

        tx_gas = client.post(
            "/api/transactions",
            json={
                "account_id": acct,
                "tx_date": "2026-11-05",
                "amount": -85.0,
                "merchant_raw": "SOCALGAS PAYMENT",
                "category_id": cat_a,
            },
        ).json()["id"]
        tx_other = client.post(
            "/api/transactions",
            json={
                "account_id": acct,
                "tx_date": "2026-11-06",
                "amount": -42.5,
                "merchant_raw": "TRADER JOES #123",
                "category_id": cat_a,
            },
        ).json()["id"]

        # 1. Creating a matchless rule must be rejected with 400
        bad_create = client.post(
            "/api/rules",
            json={"name": "Dangerous Match All", "set_category_id": cat_b},
        )
        assert bad_create.status_code == 400

        # Create a valid rule with regex + bill linkage
        r_create = client.post(
            "/api/rules",
            json={
                "name": "SoCalGas",
                "match_merchant_regex": "socalgas",
                "set_category_id": cat_b,
                "set_is_bill": 1,
                "set_bill_id": bill_id,
            },
        )
        assert r_create.status_code == 200
        rule_id = r_create.json()["id"]

        # 2. Partial MCP update_rule (only set_category_id + apply_now) MUST preserve matcher & bill fields
        upd_res = _dispatch_mcp_tool(
            "update_rule",
            {"rule_id": rule_id, "set_category_id": cat_c, "apply_now": True},
        )
        assert upd_res["updated"] is True
        assert upd_res["applied"]["updated"] == 1

        # Verify rule still has its regex, set_is_bill, and set_bill_id intact
        rules_list = client.get("/api/rules").json()["rules"]
        rule = next(r for r in rules_list if r["id"] == rule_id)
        assert rule["match_merchant_regex"] == "socalgas"
        assert rule["set_category_id"] == cat_c
        assert rule["set_is_bill"] == 1
        assert rule["set_bill_id"] == bill_id

        # Verify ONLY the SoCalGas tx was updated; Trader Joe's was NOT touched!
        txs_by_id = {t["id"]: t for t in client.get("/api/transactions?month=2026-11").json()["transactions"]}
        assert txs_by_id[tx_gas]["category_id"] == cat_c
        assert txs_by_id[tx_gas]["bill_id"] == bill_id
        assert txs_by_id[tx_other]["category_id"] == cat_a
        assert txs_by_id[tx_other]["bill_id"] is None

        # Explicitly clearing the only matcher on an existing rule must be rejected with 400
        bad_patch = client.patch(
            f"/api/rules/{rule_id}",
            json={"match_merchant_regex": None},
        )
        assert bad_patch.status_code == 400

        # 3. MCP list_transactions works without Query(...) binding errors
        lt_res = _dispatch_mcp_tool("list_transactions", {"month": "2026-11", "limit": 50})
        assert len(lt_res["transactions"]) == 2
        lt_search = _dispatch_mcp_tool("list_transactions", {"search": "TRADER", "offset": 0, "limit": 10})
        assert len(lt_search["transactions"]) == 1
        assert lt_search["transactions"][0]["id"] == tx_other

        # 4. MCP run_report works without unexpected keyword argument 'include_hidden'
        rep_res = _dispatch_mcp_tool("run_report", {"start_month": "2026-11", "end_month": "2026-11"})
        assert "summary" in rep_res
        assert rep_res["summary"]["total_spending"] == 127.5


def test_category_suggestions_and_unreviewed_transfer_counterpart(tmp_path, monkeypatch):
    """
    Verifies v1.26.0 features:
    1. Auto-created transfer counterpart (`manual_xfer_*`) is created with `is_reviewed = 0`.
    2. `GET /api/categories/suggestions` surfaces account mask matches (`··3145`),
       past merchant category history, and matching opposite-sign transfer peers.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = tmp_path / "sol_suggestions_test.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        sav = client.post(
            "/api/accounts",
            json={"name": "Short Term Savings", "account_type": "savings", "initial_balance": 10000},
        ).json()["id"]
        chk = client.post(
            "/api/accounts",
            json={"name": "BOA Checking", "account_type": "checking", "mask": "3145", "initial_balance": 5000},
        ).json()["id"]
        grp = client.post("/api/category-groups", json={"name": "Food", "section": "expense"}).json()["id"]
        cat_groc = client.post("/api/categories", json={"group_id": grp, "name": "Groceries"}).json()["id"]

        # 1. Auto-created transfer counterpart must be unreviewed (is_reviewed == 0)
        tx_xfer = client.post(
            "/api/transactions",
            json={
                "account_id": sav,
                "tx_date": "2026-11-30",
                "amount": -1871.71,
                "merchant_raw": "Requested transfer to Eric M Blatner (BANK OF AMERICA N.A. Checking XXXXXX3145)",
            },
        ).json()["id"]

        # Before linking: suggestions should immediately recommend Transfer - BOA Checking (Matches ··3145) at #1!
        s_xfer = client.get(f"/api/categories/suggestions?tx_id={tx_xfer}").json()["suggestions"]
        assert len(s_xfer) >= 1
        assert s_xfer[0]["type"] == "transfer_account"
        assert s_xfer[0]["transfer_account_id"] == chk
        assert "3145" in s_xfer[0]["reason"]

        # Now link it -> creates manual_xfer counterpart in chk with is_reviewed == 0
        upd = client.patch(f"/api/transactions/{tx_xfer}", json={"transfer_account_id": chk}).json()
        assert upd["transfer"]["action"] == "created"
        peer_id = upd["transfer"]["peer_tx_id"]
        with get_db() as conn:
            peer_row = conn.execute("SELECT is_reviewed FROM transactions WHERE id = ?", (peer_id,)).fetchone()
            assert int(peer_row["is_reviewed"]) == 0

        # 2. Past merchant history suggestion
        for d in ("2026-11-01", "2026-11-10"):
            client.post(
                "/api/transactions",
                json={
                    "account_id": chk,
                    "tx_date": d,
                    "amount": -65.0,
                    "merchant_raw": "TRADER JOES #102",
                    "merchant_clean": "Trader Joe's",
                    "category_id": cat_groc,
                },
            )
        new_tj = client.post(
            "/api/transactions",
            json={
                "account_id": chk,
                "tx_date": "2026-11-20",
                "amount": -72.0,
                "merchant_raw": "TRADER JOES #102",
                "merchant_clean": "Trader Joe's",
            },
        ).json()["id"]
        s_tj = client.get(f"/api/categories/suggestions?tx_id={new_tj}").json()["suggestions"]
        assert len(s_tj) >= 1
        assert s_tj[0]["type"] == "category"
        assert s_tj[0]["category_id"] == cat_groc
        assert "2×" in s_tj[0]["reason"]


def test_mcp_backup_exclude_restore_preserve_and_recurring_skip(tmp_path, monkeypatch):
    """
    Verifies v1.27.0 backend features:
    1. `build_full_backup_archive` strips `mcp_%` settings so they are never written to backups.
    2. `restore_from_backup_bytes` preserves the live DB's `mcp_%` settings across a restore.
    3. `POST /api/bills/{id}/skip` skips a recurring bill for a single month (removing it from
       that month's planned/remaining totals) without affecting other months, and unskipping restores it.
    """
    import io
    import sqlite3
    import zipfile
    from fastapi.testclient import TestClient
    from sol.backend.gdrive_service import build_full_backup_archive, restore_from_backup_bytes
    from sol.backend.main import app

    db_file = tmp_path / "sol_v127.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    init_db()

    with TestClient(app) as client:
        # Save live MCP + Cloudflare settings
        r_mcp = client.put(
            "/api/mcp/settings",
            json={
                "enabled": True,
                "public_url": "https://sol.example.com",
                "cf_access_enabled": True,
                "cf_team_domain": "https://myteam.cloudflareaccess.com",
                "cf_aud": "aud-tag-12345",
            },
        )
        assert r_mcp.status_code == 200

        # 1. Build backup -> verify mcp_% keys are NOT inside budget.db in the archive
        archive_bytes, _manifest = build_full_backup_archive(
            db_path=str(db_file), secret_key_path=str(key_file)
        )
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
            bak_db_bytes = zf.read("budget.db")
        bak_tmp = tmp_path / "inspect_bak.db"
        bak_tmp.write_bytes(bak_db_bytes)
        bak_conn = sqlite3.connect(str(bak_tmp))
        try:
            mcp_in_bak = bak_conn.execute(
                "SELECT key FROM app_settings WHERE key LIKE 'mcp_%'"
            ).fetchall()
            assert mcp_in_bak == []
        finally:
            bak_conn.close()

        # 2. Restore that backup onto live DB -> live MCP / Cloudflare settings MUST be preserved!
        restore_from_backup_bytes(
            archive_bytes, db_path=str(db_file), secret_key_path=str(key_file)
        )
        st = client.get("/api/mcp/status").json()
        assert st["public_url"] == "https://sol.example.com"
        assert st["cf_access_enabled"] is True
        assert st["cf_team_domain"] == "https://myteam.cloudflareaccess.com"
        assert st["cf_aud"] == "aud-tag-12345"

        # 3. Skip recurring bill for 2026-11 only -> excluded from 2026-11 totals, active in 2026-12
        bill_id = client.post(
            "/api/bills",
            json={"name": "Gym Membership", "expected_amount": 80.0, "due_day": 10},
        ).json()["id"]

        b_before = client.get("/api/budget?month=2026-11").json()
        assert b_before["waterfall"]["planned_bills_total"] == 80.0
        assert b_before["waterfall"]["remaining_unpaid_bills"] == 80.0

        r_skip = client.post(f"/api/bills/{bill_id}/skip", json={"month": "2026-11", "skip": True})
        assert r_skip.status_code == 200
        assert r_skip.json()["skipped"] is True

        b_skipped = client.get("/api/budget?month=2026-11").json()
        assert b_skipped["waterfall"]["planned_bills_total"] == 0.0
        assert b_skipped["waterfall"]["remaining_unpaid_bills"] == 0.0
        rec_nov = next(r for r in b_skipped["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec_nov["is_skipped"] is True

        # Next month (2026-12) is unaffected
        b_dec = client.get("/api/budget?month=2026-12").json()
        assert b_dec["waterfall"]["planned_bills_total"] == 80.0
        rec_dec = next(r for r in b_dec["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec_dec["is_skipped"] is False

        # Unskip restores 2026-11
        r_unskip = client.post(f"/api/bills/{bill_id}/skip", json={"month": "2026-11", "skip": False})
        assert r_unskip.status_code == 200
        b_restored = client.get("/api/budget?month=2026-11").json()
        assert b_restored["waterfall"]["planned_bills_total"] == 80.0


def test_user_friendly_rules_contains_exact_and_exclude(tmp_path, monkeypatch):
    """
    Verifies v1.28.0 user-friendly rules:
    1. `match_type='contains'` + `exclude_merchant_contains='subscription, insurance'`
       matches 'Tesla' and 'TESLA SUPERCHARGER', but NOT 'Tesla Subscription' or 'Tesla Insurance'.
    2. `match_type='exact'` matches 'Netflix' (case-insensitive) but NOT 'Netflix.com'.
    3. Partial PATCH preserves `match_type` and `exclude_merchant_contains`.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = tmp_path / "sol_v128_rules.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        acct = client.post(
            "/api/accounts",
            json={"name": "Visa", "account_type": "credit", "initial_balance": -200},
        ).json()["id"]
        grp = client.post("/api/category-groups", json={"name": "Custom", "section": "expense"}).json()["id"]
        cat_charge = client.post("/api/categories", json={"group_id": grp, "name": "Custom Charging"}).json()["id"]
        cat_sub = client.post("/api/categories", json={"group_id": grp, "name": "Custom Media"}).json()["id"]

        tx_tesla = client.post(
            "/api/transactions",
            json={"account_id": acct, "tx_date": "2026-11-05", "amount": -18.0, "merchant_raw": "TESLA SUPERCHARGER"},
        ).json()["id"]
        tx_tesla_sub = client.post(
            "/api/transactions",
            json={"account_id": acct, "tx_date": "2026-11-06", "amount": -9.99, "merchant_raw": "Tesla Subscription"},
        ).json()["id"]
        tx_tesla_ins = client.post(
            "/api/transactions",
            json={"account_id": acct, "tx_date": "2026-11-07", "amount": -140.0, "merchant_raw": "Tesla Insurance"},
        ).json()["id"]
        tx_nf_exact = client.post(
            "/api/transactions",
            json={"account_id": acct, "tx_date": "2026-11-08", "amount": -22.99, "merchant_raw": "Netflix"},
        ).json()["id"]
        tx_nf_partial = client.post(
            "/api/transactions",
            json={
                "account_id": acct,
                "tx_date": "2026-11-09",
                "amount": -22.99,
                "merchant_raw": "Netflix.com Gift",
                "merchant_clean": "Netflix Gift",
            },
        ).json()["id"]

        # 1. Contains 'tesla' AND Does Not Contain 'subscription, insurance'
        r1 = client.post(
            "/api/rules",
            json={
                "priority": 10,
                "match_type": "contains",
                "match_merchant_regex": "tesla",
                "exclude_merchant_contains": "subscription, insurance",
                "set_category_id": cat_charge,
                "apply_now": True,
            },
        )
        assert r1.status_code == 200
        assert r1.json()["applied"]["updated"] == 1
        rule1_id = r1.json()["id"]

        # 2. Exact match 'netflix'
        r2 = client.post(
            "/api/rules",
            json={
                "priority": 20,
                "match_type": "exact",
                "match_merchant_regex": "netflix",
                "set_category_id": cat_sub,
                "apply_now": True,
            },
        )
        assert r2.status_code == 200
        assert r2.json()["applied"]["updated"] == 1

        txs = {t["id"]: t for t in client.get("/api/transactions?month=2026-11").json()["transactions"]}
        assert txs[tx_tesla]["category_id"] == cat_charge
        assert txs[tx_tesla_sub]["category_id"] is None
        assert txs[tx_tesla_ins]["category_id"] is None
        assert txs[tx_nf_exact]["category_id"] == cat_sub
        assert txs[tx_nf_partial]["category_id"] is None

        # 3. Partial PATCH preserves match_type & exclude_merchant_contains
        r_patch = client.patch(f"/api/rules/{rule1_id}", json={"set_merchant": "Tesla Supercharger"})
        assert r_patch.status_code == 200
        rules_list = client.get("/api/rules").json()["rules"]
        r1_row = next(r for r in rules_list if r["id"] == rule1_id)
        assert r1_row["match_type"] == "contains"
        assert r1_row["exclude_merchant_contains"] == "subscription, insurance"
        assert r1_row["set_merchant"] == "Tesla Supercharger"


def test_recurring_income_no_phantom_flex_budget_and_account_tx_count(tmp_path, monkeypatch):
    """
    Verifies v1.29.0 fixes & features:
    1. Stale `bucket='flex'` override ($3,000) no longer inflates `total_category_planned`.
    2. Recurring Income (`flow_type='income'`) appears in `income_section`, feeds `income_basis`,
       and auto-matches positive deposit transactions.
    3. Accounts include `tx_count` so loans with transactions open Transactions instead of the graph.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = tmp_path / "sol_v129.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        chk = client.post(
            "/api/accounts",
            json={"name": "Checking", "account_type": "checking", "initial_balance": 2000},
        ).json()["id"]
        loan = client.post(
            "/api/accounts",
            json={"name": "Tesla Loan", "account_type": "loan", "tracking_mode": "balance_only", "initial_balance": -9000},
        ).json()["id"]

        # Seed a stale orphaned flex pool override ($3,000)
        client.put(
            "/api/budget/target",
            json={"month": "2026-12", "scope_type": "bucket", "bucket_name": "flex", "planned_amount": 3000.0},
        )

        # Create recurring income (Paycheck $5,000 on 15th)
        inc_id = client.post(
            "/api/bills",
            json={
                "name": "Acme Payroll",
                "expected_amount": 5000.0,
                "due_day": 15,
                "flow_type": "income",
                "account_id": chk,
                "match_merchant_regex": "acme payroll",
            },
        ).json()["id"]

        b1 = client.get("/api/budget?month=2026-12").json()
        # No phantom $3,000!
        assert b1["waterfall"]["total_category_planned"] == 0.0
        # Recurring income shows up in income_section and sets income_basis
        assert b1["waterfall"]["planned_recurring_income"] == 5000.0
        assert b1["waterfall"]["income_basis"] == 5000.0
        assert b1["waterfall"]["planned_bills_total"] == 0.0
        assert len(b1["income_section"]["items"]) == 1
        assert b1["income_section"]["items"][0]["id"] == inc_id
        assert b1["income_section"]["items"][0]["is_paid"] is False

        # Positive deposit auto-matches the recurring income item
        client.post(
            "/api/transactions",
            json={"account_id": chk, "tx_date": "2026-12-15", "amount": 5000.0, "merchant_raw": "ACME PAYROLL DIRECT DEP"},
        )
        b2 = client.get("/api/budget?month=2026-12").json()
        assert b2["income_section"]["items"][0]["is_paid"] is True
        assert b2["waterfall"]["actual_income"] == 5000.0

        # Account tx_count reflects actual transactions (loan has 0 -> then 1 after adding a payment)
        accts1 = {a["id"]: a for a in client.get("/api/accounts").json()["accounts"]}
        assert accts1[loan]["tx_count"] == 0
        client.post(
            "/api/transactions",
            json={"account_id": loan, "tx_date": "2026-12-01", "amount": 400.0, "merchant_raw": "Loan Payment"},
        )
        accts2 = {a["id"]: a for a in client.get("/api/accounts").json()["accounts"]}
        assert accts2[loan]["tx_count"] == 1


def test_mcp_full_parity_preview_rule_suggestions_skip_and_sync_transfers(tmp_path, monkeypatch):
    """
    Verifies v1.30.0 MCP server parity tools:
    - `preview_rule` returns matching transactions with amount & exclusion filters
    - `get_category_suggestions` returns ranked suggestions
    - `create_recurring_bill` with `flow_type='income'` + `skip_recurring_bill`
    - `sync_transfers` runs cleanly
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app, _dispatch_mcp_tool

    db_file = tmp_path / "sol_v130_mcp.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        chk = client.post(
            "/api/accounts",
            json={"name": "BOA Checking", "account_type": "checking", "mask": "3145", "initial_balance": 5000},
        ).json()["id"]
        client.post(
            "/api/transactions",
            json={"account_id": chk, "tx_date": "2026-11-01", "amount": 5699.32, "merchant_raw": "Deposit Ach United Airlines"},
        )
        client.post(
            "/api/transactions",
            json={"account_id": chk, "tx_date": "2026-11-02", "amount": -25.0, "merchant_raw": "United Airlines WiFi"},
        )

        # 1. preview_rule with Contains + Greater than >= 1000
        prev = _dispatch_mcp_tool(
            "preview_rule",
            {
                "match_type": "contains",
                "match_merchant_regex": "united airlines",
                "min_amount": 1000.0,
            },
        )
        assert prev["total_matches"] == 1
        assert len(prev["sample_matches"]) == 1
        assert prev["sample_matches"][0]["amount"] == 5699.32

        # 2. get_category_suggestions via MCP
        sugs = _dispatch_mcp_tool("get_category_suggestions", {"merchant": "Transfer to BOA 3145", "limit": 5})
        assert "suggestions" in sugs

        # 3. create_recurring_bill (income) + skip_recurring_bill via MCP
        inc = _dispatch_mcp_tool(
            "create_recurring_bill",
            {"name": "United Paycheck", "expected_amount": 5699.32, "due_day": 1, "flow_type": "income"},
        )
        assert inc["id"] > 0
        sk = _dispatch_mcp_tool("skip_recurring_bill", {"bill_id": inc["id"], "month": "2026-11", "skip": True})
        assert sk["skipped"] is True

        # 4. sync_transfers via MCP
        st = _dispatch_mcp_tool("sync_transfers", {})
        assert "backfilled_rows" in st


def test_multi_day_monthly_recurring_and_february_clamping(tmp_path, monkeypatch):
    """
    Verifies v1.31.0 multi-day monthly schedules:
    1. `monthly_days=[1, 16]` on recurring income creates 2 occurrences per month and doubles monthly planned total.
    2. `monthly_days=[15, 30]` clamps day 30 to Feb 28 (2026) and Feb 29 (2028 leap year).
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = tmp_path / "sol_v131_mdays.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db()

    with TestClient(app) as client:
        inc_id = client.post(
            "/api/bills",
            json={
                "name": "United Paycheck",
                "expected_amount": 5000.0,
                "frequency": "monthly",
                "interval_count": 1,
                "monthly_days": [1, 16],
                "flow_type": "income",
            },
        ).json()["id"]

        b_nov = client.get("/api/budget?month=2026-11").json()
        assert len([i for i in b_nov["income_section"]["items"] if i["id"] == inc_id]) == 2
        inc_item = next(i for i in b_nov["bills_section"]["all_recurring"] if i["id"] == inc_id)
        assert inc_item["occurrences_in_month"] == ["2026-11-01", "2026-11-16"]
        assert inc_item["planned_amount"] == 10000.0
        assert inc_item["monthly_days"] == [1, 16]
        assert b_nov["waterfall"]["planned_recurring_income"] == 10000.0

        # End-of-month clamping: day 30 -> Feb 28 (2026) and Feb 29 (2028)
        bill_id = client.post(
            "/api/bills",
            json={
                "name": "Twice Monthly Transfer",
                "expected_amount": 250.0,
                "frequency": "monthly",
                "interval_count": 1,
                "monthly_days": [15, 30],
            },
        ).json()["id"]

        b_feb26 = client.get("/api/budget?month=2026-02").json()
        rec_feb26 = next(r for r in b_feb26["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec_feb26["occurrences_in_month"] == ["2026-02-15", "2026-02-28"]

        b_feb28 = client.get("/api/budget?month=2028-02").json()
        rec_feb28 = next(r for r in b_feb28["bills_section"]["all_recurring"] if r["id"] == bill_id)
        assert rec_feb28["occurrences_in_month"] == ["2028-02-15", "2028-02-29"]



















def test_split_tiles_assigns_matches_per_occurrence():
    from sol.backend.budget_service import _split_tiles

    item = {
        "id": 7, "name": "Paycheck", "flow_type": "income", "planned_amount": 10200.0,
        "occurrences_in_month": ["2026-11-16", "2026-11-01"],
        "_matched": [{"id": 1, "tx_date": "2026-11-01", "amount": 6700.0}],
    }
    tiles = _split_tiles([item])
    assert [t["occurrence_date"] for t in tiles] == ["2026-11-01", "2026-11-16"]
    assert tiles[0]["is_paid"] and tiles[0]["actual_paid"] == 6700.0
    assert not tiles[1]["is_paid"] and tiles[1]["planned_amount"] == 5100.0
    assert all("_matched" not in t for t in tiles)


def test_plaid_production_redirect_uri_unlimited_and_disconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies v1.32.0 Plaid Production upgrades:
    1. `plaid_redirect_uri` is passed into `/link/token/create`.
    2. `plaid_trial_item_cap = 0` enables Unlimited Production mode (`unlimited=True`) and allows
       `disconnect_plaid_institution` to call Plaid `/item/remove` while preserving accounts as manual.
    3. Direct `_post("/item/remove", ...)` without `allow_item_remove=True` stays blocked by `PlaidBillingGuardrailError`.
    """
    from sol.backend.sync_service import disconnect_plaid_institution, get_plaid_trial_slot_status

    db_file = str(tmp_path / "plaid_prod.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("PLAID_TRIAL_ITEM_CAP", "0")
    init_db(db_file)

    captured = {"link_body": None, "removed": 0}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8"))
        if path == "/link/token/create":
            captured["link_body"] = body
            return httpx.Response(200, json={"link_token": "link-prod-123", "expiration": "2026-12-01T00:00:00Z"})
        if path == "/item/remove":
            captured["removed"] += 1
            return httpx.Response(200, json={"request_id": "req_1"})
        return httpx.Response(404, json={"error_message": "Unexpected path"})

    prod_settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="prod_id",
        plaid_secret="prod_secret",
        plaid_env="production",
        sync_enabled=True,
        sync_hour=3,
        sync_minute=17,
        plaid_trial_item_cap=0,
        plaid_redirect_uri="https://budget.example.com/",
    )
    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    plaid = PlaidProvider(settings=prod_settings, http_client=mock_client)

    lt = plaid.create_link_token(product_scope="transactions")
    assert lt["redirect_uri"] == "https://budget.example.com/"
    assert captured["link_body"]["redirect_uri"] == "https://budget.example.com/"

    # Direct /item/remove via _post (without explicit allow_item_remove=True) stays blocked
    with pytest.raises(PlaidBillingGuardrailError):
        plaid._post("/item/remove", {"access_token": "access-prod-1"})

    with get_db(db_file) as conn:
        slots = get_plaid_trial_slot_status(conn)
        assert slots["unlimited"] is True
        assert slots["remaining_slots"] is None

        enc = encrypt_secret("access-prod-chase", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, plaid_institution_id, product_scope, name, encrypted_credentials, status)
                VALUES ('plaid', 'item_prod_chase', 'ins_3', 'transactions', 'Chase', ?, 'ok')
                """,
                (enc,),
            ).lastrowid
        )
        acct_id = int(
            conn.execute(
                """
                INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence)
                VALUES (?, 'ext_chk_1', 'Chase Checking', 'checking', 'transactions', 'daily')
                """,
                (inst_id,),
            ).lastrowid
        )

        res = disconnect_plaid_institution(conn, inst_id, provider=plaid)
        assert res["disconnected"] is True
        assert res["plaid_item_removed"] is True
        assert res["converted_accounts"] == 1
        assert captured["removed"] == 1

        # Plaid institution removed, account preserved as manual with external_account_id cleared
        assert conn.execute("SELECT id FROM institutions WHERE id = ?", (inst_id,)).fetchone() is None
        acct = conn.execute("SELECT external_account_id, sync_cadence, institution_id FROM accounts WHERE id = ?", (acct_id,)).fetchone()
        assert acct["external_account_id"] is None
        assert acct["sync_cadence"] == "manual"
        assert acct["institution_id"] is not None


def test_zillow_weekly_cadence_default_and_7_day_interval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies Zillow properties default to weekly sync (~4 calls/month, under 20/mo RapidAPI limit),
    skipping days 1..6 after a sync and firing again on day 7.
    """
    from fastapi.testclient import TestClient
    from sol.backend import zillow_service
    from sol.backend.main import app

    db_file = str(tmp_path / "zillow_weekly.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")

    calls = {"n": 0}

    def fake_zillow_http(method, url, headers=None, timeout=25):
        calls["n"] += 1
        return 200, json.dumps({
            "data": {
                "zpid": "39075378",
                "url": "https://www.zillow.com/homedetails/39075378_zpid/",
                "property": {"zestimate": 640000 + calls["n"] * 1000, "street_address": "3 Park Gate Dr"},
            }
        }).encode("utf-8")

    monkeypatch.setattr(zillow_service, "_default_http", fake_zillow_http)

    with TestClient(app) as client:
        assert client.put("/api/zillow/settings", json={"rapidapi_key": "test-key"}).status_code == 200
        r = client.post("/api/zillow/properties", json={"zillow_zpid": "39075378", "fetch_now": False})
        assert r.status_code == 200
        acct_id = r.json()["id"]

        acct = next(a for a in client.get("/api/accounts").json()["accounts"] if a["id"] == acct_id)
        assert acct["sync_cadence"] == "weekly"

    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        rapidapi_key="test-key",
        sync_enabled=False,
    )
    with get_db(db_file) as conn:
        # Day 1: fires (1st call)
        r1 = zillow_service.sync_all_zillow_accounts(conn, settings=settings, today=date(2026, 11, 1), force=False)
        assert r1[0]["status"] == "ok"
        assert calls["n"] == 1

        # Days 2..7 (1 to 6 days later): skipped_cadence
        for offset in range(1, 7):
            r_skip = zillow_service.sync_all_zillow_accounts(conn, settings=settings, today=date(2026, 11, 1 + offset), force=False)
            assert r_skip[0]["status"] == "skipped_cadence"
        assert calls["n"] == 1

        # Day 8 (7 days later): fires (2nd call)
        r2 = zillow_service.sync_all_zillow_accounts(conn, settings=settings, today=date(2026, 11, 8), force=False)
        assert r2[0]["status"] == "ok"
        assert calls["n"] == 2


def test_plaid_item_get_allowed_and_paid_endpoints_still_blocked(tmp_path: Path):
    settings = Settings(
        database_path=str(tmp_path / "guardrail.db"),
        secret_key_path=str(tmp_path / ".secret_key"),
        plaid_client_id="cid",
        plaid_secret="csec",
        plaid_env="production",
        sync_enabled=True,
        sync_hour=3,
        sync_minute=17,
    )
    plaid = PlaidProvider(settings=settings)
    plaid._assert_endpoint_allowed("/item/get")
    for blocked in (
        "/accounts/balance/get",
        "/transactions/refresh",
        "/liabilities/get",
        "/transactions/recurring/get",
    ):
        with pytest.raises(PlaidBillingGuardrailError):
            plaid._assert_endpoint_allowed(blocked)


def test_plaid_tx_metadata_extraction_backfill_and_csv_logo_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sol.backend.main import _attach_tx_brand, _build_merchant_logo_map
    from sol.backend.providers.plaid_provider import extract_plaid_tx_metadata
    from sol.backend.sync_service import backfill_transaction_plaid_metadata

    db_file = str(tmp_path / "tx_meta.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    sample_ptx = {
        "transaction_id": "plaid_tx_wendys_1",
        "account_id": "acct_1",
        "date": "2026-11-10",
        "amount": 14.25,
        "name": "DD *DOORDASH WENDYS",
        "merchant_name": "Wendy's",
        "logo_url": None,
        "website": None,
        "payment_channel": "Online",
        "counterparties": [
            {"name": "DoorDash", "type": "marketplace", "logo_url": "https://cdn.plaid.com/doordash.png", "website": "https://doordash.com"},
            {"name": "Wendy's", "type": "merchant", "logo_url": "https://cdn.plaid.com/wendys.png", "website": "https://wendys.com"},
        ],
    }
    meta = extract_plaid_tx_metadata(sample_ptx, merchant_clean="Wendy's")
    assert meta["merchant_logo_url"] == "https://cdn.plaid.com/wendys.png"
    assert meta["merchant_website"] == "https://doordash.com"
    assert meta["counterparty_name"] == "DoorDash"
    assert meta["payment_channel"] == "online"

    with get_db(db_file) as conn:
        cur_inst = conn.execute("INSERT INTO institutions (provider, name, status) VALUES ('manual', 'Chase', 'ok')")
        cur_acct = conn.execute(
            "INSERT INTO accounts (institution_id, name, account_type) VALUES (?, 'Sapphire', 'credit')",
            (int(cur_inst.lastrowid),),
        )
        acct_id = int(cur_acct.lastrowid)
        # Existing Plaid row missing new metadata columns
        conn.execute(
            """
            INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, raw_payload)
            VALUES (?, 'plaid_tx_wendys_1', '2026-11-10', -14.25, 'DD *DOORDASH WENDYS', 'Wendy''s', ?)
            """,
            (acct_id, json.dumps(sample_ptx)),
        )
        # Older CSV row for the same merchant with no raw_payload
        conn.execute(
            """
            INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, raw_payload)
            VALUES (?, 'csv_wendys_old', '2025-05-01', -9.50, 'WENDYS #1234', 'Wendy''s', '')
            """,
            (acct_id,),
        )
        updated = backfill_transaction_plaid_metadata(conn)
        assert updated == 1

        logo_map = _build_merchant_logo_map(conn)
        assert logo_map.get("wendy's") == "https://cdn.plaid.com/wendys.png"

        old_csv_row = dict(
            conn.execute("SELECT * FROM transactions WHERE external_tx_id = 'csv_wendys_old'").fetchone()
        )
        enriched = _attach_tx_brand(old_csv_row, logo_map=logo_map)
        assert enriched["merchant_logo_url"] == "https://cdn.plaid.com/wendys.png"


def test_plaid_item_status_persistence_and_consent_expiry_alert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from datetime import datetime, timedelta, timezone
    from sol.backend.crypto import encrypt_secret
    from sol.backend.main import _collect_system_alerts
    from sol.backend.providers.base import NormalizedAccount, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_single_institution

    db_file = str(tmp_path / "item_status.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    exp_soon = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    class _MockItemStatusProvider(SyncProvider):
        provider_name = "plaid"

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount(
                        external_account_id="ext_chase_1",
                        name="Chase Checking",
                        official_name="Chase Total Checking",
                        mask="1234",
                        account_type="checking",
                        current_balance=2500.0,
                    )
                ],
                next_cursor="cursor_next_1",
                status="ok",
                plaid_last_update_at="2026-11-30T10:00:00Z",
                plaid_last_failed_at="2026-11-29T04:00:00Z",
                consent_expiration_time=exp_soon,
            )

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-token-123", key_file)
        cur = conn.execute(
            """
            INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status)
            VALUES ('plaid', 'item_chase_1', 'Chase', ?, 'ok')
            """,
            (enc,),
        )
        inst_id = int(cur.lastrowid)
        res = sync_single_institution(conn, inst_id, provider=_MockItemStatusProvider(), force_write=True)
        assert res["status"] == "ok"
        assert res["plaid_last_update_at"] == "2026-11-30T10:00:00Z"
        assert res["consent_expiration_time"] == exp_soon

        row = conn.execute("SELECT * FROM institutions WHERE id = ?", (inst_id,)).fetchone()
        assert row["plaid_last_update_at"] == "2026-11-30T10:00:00Z"
        assert row["plaid_last_failed_at"] == "2026-11-29T04:00:00Z"
        assert row["consent_expiration_time"] == exp_soon

        alerts_pack = _collect_system_alerts(conn)
        consent_alerts = [a for a in alerts_pack["alerts"] if a["id"] == f"plaid-consent-{inst_id}"]
        assert len(consent_alerts) == 1
        assert consent_alerts[0]["severity"] == "warning"
        assert "Chase bank consent expires" in consent_alerts[0]["title"]


def test_credit_card_utilization_metrics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sol.backend.main import _list_accounts_with_latest_balance

    db_file = str(tmp_path / "credit_util.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        cur_cc = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Sapphire', 'credit')")
        cc_id = int(cur_cc.lastrowid)
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, credit_limit, source)
            VALUES (?, '2026-12-01', -1200.0, 8800.0, 10000.0, 'sync')
            """,
            (cc_id,),
        )
        cur_nolim = conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Amex Charge', 'credit')")
        nolim_id = int(cur_nolim.lastrowid)
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, credit_limit, source)
            VALUES (?, '2026-12-01', -500.0, NULL, NULL, 'sync')
            """,
            (nolim_id,),
        )

        accts = {a["id"]: a for a in _list_accounts_with_latest_balance(conn)}
        assert accts[cc_id]["credit_used"] == 1200.0
        assert accts[cc_id]["utilization_pct"] == 12.0
        assert accts[nolim_id]["credit_used"] == 500.0
        assert accts[nolim_id]["utilization_pct"] is None


def test_sync_all_institutions_daily_only_and_interval_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sol.backend.config import get_settings
    from sol.backend.crypto import encrypt_secret
    from sol.backend.providers.base import NormalizedAccount, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_all_institutions

    db_file = str(tmp_path / "daily_all.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    # Verify config clamping preserves 0 and clamps non-zero to 15..1440
    monkeypatch.setenv("DAILY_SYNC_INTERVAL_MINUTES", "0")
    assert get_settings(db_file).daily_sync_interval_minutes == 0
    monkeypatch.setenv("DAILY_SYNC_INTERVAL_MINUTES", "5")
    assert get_settings(db_file).daily_sync_interval_minutes == 15
    monkeypatch.setenv("DAILY_SYNC_INTERVAL_MINUTES", "60")
    assert get_settings(db_file).daily_sync_interval_minutes == 60

    called_tokens = []

    class _TrackingProvider(SyncProvider):
        provider_name = "plaid"

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            called_tokens.append(decrypted_credential)
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount(
                        external_account_id=f"ext_{decrypted_credential}",
                        name="Daily Checking",
                        official_name="Daily Checking",
                        mask="1111",
                        account_type="checking",
                        current_balance=1000.0,
                    )
                ],
                status="ok",
            )

    with get_db(db_file) as conn:
        enc_daily = encrypt_secret("tok_daily", key_file)
        enc_monthly = encrypt_secret("tok_monthly", key_file)
        enc_manual = encrypt_secret("tok_manual", key_file)

        i_daily = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_d', 'Daily Bank', ?, 'ok')",
                (enc_daily,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_daily', 'Daily Checking', 'checking', 'daily')",
            (i_daily,),
        )

        i_monthly = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_m', 'Vanguard', ?, 'ok')",
                (enc_monthly,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_monthly', '401k', 'investment', 'monthly')",
            (i_monthly,),
        )

        i_manual = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_man', 'Paused Bank', ?, 'ok')",
                (enc_manual,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_manual', 'Savings', 'savings', 'manual')",
            (i_manual,),
        )

        results = sync_all_institutions(conn, provider=_TrackingProvider(), force_write=False, daily_only=True)
        by_id = {r["institution_id"]: r for r in results}
        assert by_id[i_daily]["status"] == "ok"
        assert by_id[i_monthly]["status"] == "skipped_cadence"
        assert by_id[i_manual]["status"] == "skipped_cadence"
        assert called_tokens == ["tok_daily"]


def test_plaid_to_plaid_takeover_and_auto_disconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sol.backend.crypto import encrypt_secret
    from sol.backend.sync_service import takeover_manual_account_with_plaid

    db_file = str(tmp_path / "plaid_takeover.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    removed_tokens = []

    class _MockRemoveProvider(PlaidProvider):
        def remove_item(self, access_token: str):
            removed_tokens.append(access_token)
            return {"removed": True}

    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="cid",
        plaid_secret="csec",
        plaid_trial_item_cap=0,
    )
    mock_plaid = _MockRemoveProvider(settings=settings)

    with get_db(db_file) as conn:
        enc_old_single = encrypt_secret("tok_old_schwab", key_file)
        enc_old_multi = encrypt_secret("tok_old_multi", key_file)
        enc_new = encrypt_secret("tok_new_workplace", key_file)

        i_old_single = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_old_1', 'Charles Schwab', ?, 'ok')",
                (enc_old_single,),
            ).lastrowid
        )
        old_acct = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_old_401k', 'United 401k', '4010', 'investment', 'balance_only', 'monthly')",
                (i_old_single,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO account_balances (account_id, balance_date, current_balance, source) VALUES (?, '2026-01-15', 150000.0, 'csv')",
            (old_acct,),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, 'plaid_old_tx_1', '2026-11-01', 500.0, 'CONTRIBUTION', 'Contribution')",
            (old_acct,),
        )

        i_new = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, product_scope, name, encrypted_credentials, status) VALUES ('plaid', 'item_new_1', 'investments', 'Charles Schwab - Retirement Plan Center', ?, 'ok')",
                (enc_new,),
            ).lastrowid
        )
        new_acct = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_new_401k', 'Schwab Workplace 401k', '4010', 'investment', 'balance_only', 'monthly')",
                (i_new,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO account_balances (account_id, balance_date, current_balance, source) VALUES (?, '2026-12-01', 162000.0, 'sync')",
            (new_acct,),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, 'plaid_new_tx_1', '2026-11-01', 500.0, 'CONTRIBUTION', 'Contribution')",
            (new_acct,),
        )

        res = takeover_manual_account_with_plaid(
            conn,
            manual_account_id=old_acct,
            plaid_account_id=new_acct,
            disconnect_old_institution=True,
            provider=mock_plaid,
        )
        assert res["status"] == "ok"
        assert res["old_institution_disconnected"] is True
        assert res["old_institution_name"] == "Charles Schwab"
        assert removed_tokens == ["tok_old_schwab"]

        # Old institution removed; kept account now points to new institution & retains history
        assert conn.execute("SELECT id FROM institutions WHERE id = ?", (i_old_single,)).fetchone() is None
        kept = conn.execute("SELECT * FROM accounts WHERE id = ?", (old_acct,)).fetchone()
        assert kept["institution_id"] == i_new
        assert kept["external_account_id"] == "ext_new_401k"
        assert kept["name"] == "United 401k"
        bals = conn.execute("SELECT balance_date FROM account_balances WHERE account_id = ? ORDER BY balance_date", (old_acct,)).fetchall()
        assert [b["balance_date"] for b in bals] == ["2026-01-15", "2026-12-01"]

        # Second scenario: if old institution still has another account, do NOT disconnect it
        i_old_multi = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_old_m', 'Multi Bank', ?, 'ok')",
                (enc_old_multi,),
            ).lastrowid
        )
        acct_m1 = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, account_type) VALUES (?, 'ext_m1', 'Checking 1', 'checking')",
                (i_old_multi,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type) VALUES (?, 'ext_m2', 'Savings 2', 'savings')",
            (i_old_multi,),
        )
        new_m_shell = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, account_type) VALUES (?, 'ext_new_m1', 'New Checking', 'checking')",
                (i_new,),
            ).lastrowid
        )
        res2 = takeover_manual_account_with_plaid(
            conn,
            manual_account_id=acct_m1,
            plaid_account_id=new_m_shell,
            disconnect_old_institution=True,
            provider=mock_plaid,
        )
        assert res2["old_institution_disconnected"] is False
        assert res2["old_institution_remaining_accounts"] == 1
        assert conn.execute("SELECT id FROM institutions WHERE id = ?", (i_old_multi,)).fetchone() is not None
        assert removed_tokens == ["tok_old_schwab"]


def test_plaid_institution_logo_parent_brand_fallback_and_strict_matching(tmp_path: Path):
    settings = Settings(
        database_path=str(tmp_path / "logo_match.db"),
        secret_key_path=str(tmp_path / ".secret_key"),
        plaid_client_id="cid",
        plaid_secret="csec",
    )
    seen_queries = []

    class _MockLogoProvider(PlaidProvider):
        def _post(self, endpoint: str, payload, *, allow_item_remove: bool = False):
            if endpoint == "/institutions/get_by_id":
                return {"institution": {"institution_id": payload["institution_id"], "logo": None, "primary_color": None}}
            if endpoint == "/institutions/search":
                q = payload["query"]
                seen_queries.append(q)
                if q == "Charles Schwab - Retirement Plan Center":
                    # Unrelated bank returned first by fuzzy search — must be rejected!
                    return {
                        "institutions": [
                            {"institution_id": "ins_unrelated", "name": "First Plan Credit Union", "logo": "BADLOGO"},
                        ]
                    }
                if q == "Charles Schwab":
                    return {
                        "institutions": [
                            {"institution_id": "ins_schwab", "name": "Charles Schwab", "logo": "SCHWABLOGO", "primary_color": "#00a0df"},
                        ]
                    }
            return {}

    plaid = _MockLogoProvider(settings=settings)
    meta = plaid.fetch_institution_metadata(
        plaid_institution_id="ins_117615",
        institution_name="Charles Schwab - Retirement Plan Center",
    )
    assert seen_queries == ["Charles Schwab - Retirement Plan Center", "Charles Schwab"]
    assert meta["logo_base64"] == "SCHWABLOGO"
    assert meta["primary_color"] == "#00a0df"


def test_investment_holdings_sync_takeover_and_balance_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sol.backend.budget_service import get_balance_history
    from sol.backend.crypto import encrypt_secret
    from sol.backend.sync_service import sync_single_institution, takeover_manual_account_with_plaid

    db_file = str(tmp_path / "inv_holdings.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    class _MockInvestmentsProvider(PlaidProvider):
        def _post(self, endpoint: str, payload, *, allow_item_remove: bool = False):
            if endpoint == "/item/get":
                return {
                    "item": {"consent_expiration_time": None},
                    "status": {"investments": {"last_successful_update": "2026-12-01T18:00:00Z"}},
                }
            if endpoint == "/investments/holdings/get":
                return {
                    "accounts": [
                        {
                            "account_id": "ext_401k_1",
                            "name": "Schwab Workplace 401k",
                            "mask": "4010",
                            "type": "investment",
                            "subtype": "401k",
                            "balances": {"current": None},
                        }
                    ],
                    "securities": [
                        {
                            "security_id": "sec_vti",
                            "ticker_symbol": "VTI",
                            "name": "Vanguard Total Stock Market ETF",
                            "type": "etf",
                            "close_price": 280.0,
                        },
                        {
                            "security_id": "sec_cash",
                            "ticker_symbol": None,
                            "name": "Schwab Cash Sweep",
                            "type": "cash",
                            "close_price": 1.0,
                        },
                    ],
                    "holdings": [
                        {
                            "account_id": "ext_401k_1",
                            "security_id": "sec_vti",
                            "quantity": 100.0,
                            "institution_price": 280.0,
                            "institution_value": 28000.0,
                            "cost_basis": 20000.0,
                        },
                        {
                            "account_id": "ext_401k_1",
                            "security_id": "sec_cash",
                            "quantity": 2000.0,
                            "institution_price": 1.0,
                            "institution_value": 2000.0,
                            "cost_basis": 2000.0,
                        },
                    ],
                }
            return {}

    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="cid",
        plaid_secret="csec",
    )
    mock_plaid = _MockInvestmentsProvider(settings=settings)

    with get_db(db_file) as conn:
        enc = encrypt_secret("tok_inv_401k", key_file)
        inst_id = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, product_scope, name, encrypted_credentials, status) VALUES ('plaid', 'item_inv_1', 'investments', 'Charles Schwab - Retirement Plan Center', ?, 'ok')",
                (enc,),
            ).lastrowid
        )
        res = sync_single_institution(conn, inst_id, provider=mock_plaid, force_write=True)
        assert res["status"] == "ok"
        assert res["holdings_written"] == 2

        shell_acct = conn.execute("SELECT id FROM accounts WHERE external_account_id = 'ext_401k_1'").fetchone()
        assert shell_acct is not None
        shell_id = int(shell_acct["id"])

        hist = get_balance_history(conn, account_ids=[shell_id])
        assert hist["summary"]["current_value"] == 30000.0
        assert len(hist["holdings"]) == 2
        vti = hist["holdings"][0]
        assert vti["ticker_symbol"] == "VTI"
        assert vti["institution_value"] == 28000.0
        assert vti["cost_basis"] == 20000.0
        assert vti["gain_loss"] == 8000.0
        assert vti["gain_loss_pct"] == 40.0
        assert vti["portfolio_pct"] == 93.3

        # Verify takeover onto an older manual account moves investment_holdings cleanly
        legacy_id = int(
            conn.execute(
                "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('United 401k', 'investment', 'balance_only', 'manual')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO account_balances (account_id, balance_date, current_balance, source) VALUES (?, '2026-01-01', 25000.0, 'csv')",
            (legacy_id,),
        )
        takeover_manual_account_with_plaid(conn, manual_account_id=legacy_id, plaid_account_id=shell_id)
        hist_after = get_balance_history(conn, account_ids=[legacy_id])
        assert len(hist_after["holdings"]) == 2
        assert hist_after["holdings"][0]["ticker_symbol"] == "VTI"


def test_market_data_ticker_returns_and_api_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from datetime import datetime as _dt
    from datetime import timezone as _tz
    from fastapi.testclient import TestClient
    from sol.backend import market_data
    from sol.backend.main import app

    market_data.clear_ticker_returns_cache()

    # 1. Direct _compute_period_returns verification
    dates = [
        date(2025, 12, 31),
        date(2026, 11, 1),
        date(2026, 11, 30),
        date(2026, 12, 1),
    ]
    closes = [100.0, 110.0, 115.0, 120.0]
    calc = market_data._compute_period_returns(dates, closes)
    assert calc["1D"] == round(((120.0 - 115.0) / 115.0) * 100.0, 1)
    assert calc["1M"] == round(((120.0 - 110.0) / 110.0) * 100.0, 1)
    assert calc["YTD"] == 20.0
    assert calc["1Y"] is None

    # 2. Mocked HTTP client for get_ticker_returns + filtering of VMFXX & RAPEQIN
    def _ts(y: int, m: int, d: int) -> int:
        return int(_dt(y, m, d, 21, 0, tzinfo=_tz.utc).timestamp())

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    requested_urls = []

    class _FakeHttpClient:
        def get(self, url, headers=None, timeout=6.0):
            requested_urls.append(url)
            if "/chart/VTI?" in url:
                return _FakeResp(
                    200,
                    {
                        "chart": {
                            "result": [
                                {
                                    "timestamp": [_ts(2025, 12, 31), _ts(2026, 11, 1), _ts(2026, 11, 30), _ts(2026, 12, 1)],
                                    "indicators": {"adjclose": [{"adjclose": [200.0, 220.0, 230.0, 240.0]}]},
                                }
                            ]
                        }
                    },
                )
            return _FakeResp(404, {})

    res = market_data.get_ticker_returns(["vti", "VMFXX", "RAPEQIN", "VTI"], http_client=_FakeHttpClient())
    assert "VMFXX" not in res
    assert "RAPEQIN" not in res
    assert res["VTI"]["YTD"] == 20.0
    assert res["VTI"]["1M"] == 9.1
    assert res["VTI"]["1D"] == 4.3
    assert len(requested_urls) == 1

    # 3. API endpoint smoke test (using cached VTI without hitting live network)
    db_file = str(tmp_path / "market_api.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")

    with TestClient(app) as client:
        r = client.get("/api/investments/ticker-returns?tickers=VTI,VMFXX")
        assert r.status_code == 200
        body = r.json()
        assert body["returns"]["VTI"]["YTD"] == 20.0
        assert "VMFXX" not in body["returns"]


def test_per_institution_hourly_sync_not_delayed_by_other_bank(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from datetime import datetime as _dt
    from datetime import timedelta, timezone as _tz
    from sol.backend.crypto import encrypt_secret
    from sol.backend.providers.base import NormalizedAccount, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_due_daily_institutions

    db_file = str(tmp_path / "hourly_per_inst.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    synced_tokens = []

    class _CountingProvider(SyncProvider):
        provider_name = "plaid"

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            synced_tokens.append(decrypted_credential)
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount(
                        external_account_id=f"ext_{decrypted_credential}",
                        name="Checking",
                        official_name="Checking",
                        mask="1000",
                        account_type="checking",
                        current_balance=1200.0,
                    )
                ],
                status="ok",
            )

    now = _dt(2026, 12, 1, 19, 30, 0, tzinfo=_tz.utc)
    recent_iso = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_iso = (now - timedelta(minutes=65)).strftime("%Y-%m-%dT%H:%M:%SZ")

    with get_db(db_file) as conn:
        enc_recent = encrypt_secret("tok_recent", key_file)
        enc_stale = encrypt_secret("tok_stale", key_file)
        enc_monthly = encrypt_secret("tok_monthly", key_file)

        i_recent = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status, last_synced_at) VALUES ('plaid', 'item_r', 'Recent Bank', ?, 'ok', ?)",
                (enc_recent, recent_iso),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_recent', 'Recent Checking', 'checking', 'daily')",
            (i_recent,),
        )

        i_stale = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status, last_synced_at) VALUES ('plaid', 'item_s', 'Stale Bank', ?, 'ok', ?)",
                (enc_stale, stale_iso),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_stale', 'Stale Checking', 'checking', 'daily')",
            (i_stale,),
        )

        i_monthly = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status, last_synced_at) VALUES ('plaid', 'item_m', 'Monthly 401k', ?, 'ok', ?)",
                (enc_monthly, stale_iso),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_tok_monthly', '401k', 'investment', 'monthly')",
            (i_monthly,),
        )

        attempted = {}
        res = sync_due_daily_institutions(
            conn,
            interval_minutes=60,
            now_utc=now,
            last_attempted=attempted,
            provider=_CountingProvider(),
        )
        assert [r["institution_id"] for r in res] == [i_stale]
        assert synced_tokens == ["tok_stale"]
        assert i_stale in attempted


def test_account_custom_display_group_and_holdings_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from fastapi.testclient import TestClient
    from sol.backend.main import _list_accounts_with_latest_balance, app

    db_file = str(tmp_path / "display_group.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        acct_id = int(
            conn.execute(
                "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('ML Cash MMF', 'investment', 'balance_only', 'daily')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO investment_holdings (account_id, security_id, ticker_symbol, security_name, quantity, institution_value)
            VALUES (?, 'sec_mmf', 'TTTXX', 'BlackRock Treasury Trust', 5817.0, 5817.0)
            """,
            (acct_id,),
        )

    with TestClient(app) as client:
        r_bad = client.patch(f"/api/accounts/{acct_id}", json={"display_group": "Bogus Group"})
        assert r_bad.status_code == 400

        r_ok = client.patch(f"/api/accounts/{acct_id}", json={"display_group": "Cash & Banking"})
        assert r_ok.status_code == 200

        with get_db(db_file) as conn:
            acct = next(a for a in _list_accounts_with_latest_balance(conn) if a["id"] == acct_id)
            assert acct["account_type"] == "investment"
            assert acct["display_group"] == "Cash & Banking"
            assert acct["holdings_count"] == 1

        r_clear = client.patch(f"/api/accounts/{acct_id}", json={"display_group": ""})
        assert r_clear.status_code == 200
        with get_db(db_file) as conn:
            acct2 = next(a for a in _list_accounts_with_latest_balance(conn) if a["id"] == acct_id)
            assert acct2["display_group"] is None


def test_delete_plaid_account_permanently_removes_account_and_keeps_institution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = str(tmp_path / "delete_plaid_acct.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, plaid_institution_id, product_scope, name, status)
                VALUES ('plaid', 'item_bofa_1', 'ins_4', 'transactions', 'Bank of America', 'ok')
                """
            ).lastrowid
        )
        acct_id = int(
            conn.execute(
                """
                INSERT INTO accounts (
                    institution_id, external_account_id, name, mask,
                    account_type, tracking_mode, sync_cadence
                )
                VALUES (?, 'ext_ml_dup_1', 'ML Duplicate Account', '1385', 'investment', 'balance_only', 'daily')
                """,
                (inst_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, source)
            VALUES (?, '2026-12-01', 5817.0, 'sync')
            """,
            (acct_id,),
        )
        conn.execute(
            """
            INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean)
            VALUES (?, 'tx_dup_1', '2026-12-01', -25.0, 'Test Merchant', 'Test Merchant')
            """,
            (acct_id,),
        )
        conn.execute(
            """
            INSERT INTO investment_holdings (account_id, security_id, ticker_symbol, security_name, quantity, institution_value)
            VALUES (?, 'sec_dup_1', 'TTTXX', 'BlackRock Treasury Trust', 5817.0, 5817.0)
            """,
            (acct_id,),
        )

    with TestClient(app) as client:
        resp = client.delete(f"/api/accounts/{acct_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["deleted"] is True
        assert data["was_plaid"] is True

        accts = client.get("/api/accounts").json()["accounts"]
        assert all(a["id"] != acct_id for a in accts)

    with get_db(db_file) as conn:
        assert conn.execute("SELECT 1 FROM accounts WHERE id = ?", (acct_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM account_balances WHERE account_id = ?", (acct_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM transactions WHERE account_id = ?", (acct_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM investment_holdings WHERE account_id = ?", (acct_id,)).fetchone() is None
        assert conn.execute("SELECT 1 FROM institutions WHERE id = ?", (inst_id,)).fetchone() is not None


def test_reports_custom_date_range_and_category_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = str(tmp_path / "reports_date_cat.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        acct_id = int(
            conn.execute(
                "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('Chase Card', 'credit', 'transactions', 'manual')"
            ).lastrowid
        )
        grp_id = int(
            conn.execute(
                "INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Food', 'expense', 'flex')"
            ).lastrowid
        )
        groceries_id = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Food', 'Groceries', 'flex')",
                (grp_id,),
            ).lastrowid
        )
        dining_id = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Food', 'Dining Out', 'flex')",
                (grp_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id)
            VALUES
              (?, '2026-11-05', -40.0, 'Early Mart', 'Early Mart', ?),
              (?, '2026-11-12', -100.0, 'Whole Foods', 'Whole Foods', ?),
              (?, '2026-11-15', -50.0, 'Local Cafe', 'Local Cafe', ?),
              (?, '2026-11-25', -75.0, 'Late Mart', 'Late Mart', ?)
            """,
            (acct_id, groceries_id, acct_id, groceries_id, acct_id, dining_id, acct_id, groceries_id),
        )

    with TestClient(app) as client:
        # Custom mid-month date range across the whole group
        r_grp = client.get(
            "/api/reports",
            params={"start_date": "2026-11-10", "end_date": "2026-11-20", "group_id": grp_id},
        )
        assert r_grp.status_code == 200
        d_grp = r_grp.json()
        assert d_grp["start_date"] == "2026-11-10"
        assert d_grp["end_date"] == "2026-11-20"
        assert d_grp["summary"]["total_spending"] == pytest.approx(150.0)
        assert d_grp["summary"]["tx_count"] == 2

        # Filter down to a single subcategory inside that custom date range
        r_cat = client.get(
            "/api/reports",
            params={"start_date": "2026-11-10", "end_date": "2026-11-20", "category_id": groceries_id},
        )
        assert r_cat.status_code == 200
        d_cat = r_cat.json()
        assert d_cat["summary"]["total_spending"] == pytest.approx(100.0)
        assert d_cat["summary"]["tx_count"] == 1
        assert d_cat["matching_transactions"][0]["merchant_clean"] == "Whole Foods"


def test_reports_multi_category_and_group_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = str(tmp_path / "reports_multi_cat.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        acct_id = int(
            conn.execute(
                "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('Main Checking', 'checking', 'transactions', 'manual')"
            ).lastrowid
        )
        g_food = int(
            conn.execute(
                "INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Food', 'expense', 'flex')"
            ).lastrowid
        )
        g_auto = int(
            conn.execute(
                "INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Auto', 'expense', 'flex')"
            ).lastrowid
        )
        c_groc = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Food', 'Groceries', 'flex')",
                (g_food,),
            ).lastrowid
        )
        c_dine = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Food', 'Dining', 'flex')",
                (g_food,),
            ).lastrowid
        )
        c_gas = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Auto', 'Gas', 'flex')",
                (g_auto,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id)
            VALUES
              (?, '2026-11-12', -100.0, 'Whole Foods', 'Whole Foods', ?),
              (?, '2026-11-13', -40.0, 'Bistro', 'Bistro', ?),
              (?, '2026-11-14', -55.0, 'Shell', 'Shell', ?)
            """,
            (acct_id, c_groc, acct_id, c_dine, acct_id, c_gas),
        )

    with TestClient(app) as client:
        # Select multiple categories across groups
        r_multi = client.get(
            "/api/reports",
            params={"start_month": "2026-11", "end_month": "2026-11", "category_ids": f"{c_groc},{c_gas}"},
        )
        assert r_multi.status_code == 200
        d_multi = r_multi.json()
        assert d_multi["summary"]["total_spending"] == pytest.approx(155.0)
        assert d_multi["summary"]["tx_count"] == 2

        # Select an entire group plus an extra subcategory from another group
        r_mix = client.get(
            "/api/reports",
            params={"start_month": "2026-11", "end_month": "2026-11", "group_ids": str(g_food), "category_ids": str(c_gas)},
        )
        assert r_mix.status_code == 200
        d_mix = r_mix.json()
        assert d_mix["summary"]["total_spending"] == pytest.approx(195.0)
        assert d_mix["summary"]["tx_count"] == 3











def test_v1360_3tier_recurring_matching_guardrails_and_transfer_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies v1.36.0 3-tier recurring matching & guardrails:
    - Tier 1 multi-bill amount disambiguation (LA Fitness $29.99 vs $31.98)
    - Exclude terms (`Tesla` bill $105 excludes `Subscription` & `Supercharger`)
    - Paycheck `min_amount` floor ($5,100 paycheck ignores $150 United Airlines expense/reimbursement)
    - Tier 2 truncated ACH merchant (`ACH HOLD SOMERSET REGAL B` -> `Somerset Regal Bank`) + Transfer Override Guard
    - Tier 3 unambiguous same-account + exact amount + unpaid due-date window (±5d)
    """
    from sol.backend.rules import evaluate_transaction_enrichment

    db_file = str(tmp_path / "v1360_recurring.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('BOA Checking', 'checking', '3145')").lastrowid)
        ml = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('ML Cash', 'savings', '8623')").lastrowid)
        cc = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('United Card', 'credit', '0786')").lastrowid)
        g_inc = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Income', 'income', 'income')").lastrowid)
        g_bills = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Fixed Bills', 'expense', 'fixed')").lastrowid)
        g_flex = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Spending', 'expense', 'flex')").lastrowid)
        g_xfer = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Transfers', 'transfer', 'transfer')").lastrowid)

        c_pay = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Income', 'Paycheck', 'income')", (g_inc,)).lastrowid)
        c_mort = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Fixed Bills', 'Mortgage', 'fixed')", (g_bills,)).lastrowid)
        c_fit = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Fixed Bills', 'Fitness', 'fixed')", (g_bills,)).lastrowid)
        c_auto = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Fixed Bills', 'Auto Loan', 'fixed')", (g_bills,)).lastrowid)
        c_sub = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Streaming', 'flex')", (g_flex,)).lastrowid)
        c_xfer = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Transfers', 'Transfer', 'transfer')", (g_xfer,)).lastrowid)

        b_la_1 = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, min_amount, max_amount, flow_type) VALUES ('LA Fitness #1', 29.99, 10, ?, ?, 'la fitness', 29.0, 30.5, 'expense')",
            (c_fit, cc),
        ).lastrowid)
        b_la_2 = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, min_amount, max_amount, flow_type) VALUES ('LA Fitness #2', 31.98, 20, ?, ?, 'la fitness', 31.0, 33.0, 'expense')",
            (c_fit, cc),
        ).lastrowid)
        b_tesla = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, min_amount, max_amount, exclude_merchant_contains, flow_type) VALUES ('Tesla FSD', 105.0, 15, ?, ?, 'tesla', 95.0, 115.0, 'subscription,supercharger,reservation', 'expense')",
            (c_auto, cc),
        ).lastrowid)
        b_pay = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, min_amount, flow_type) VALUES ('United Paycheck', 5100.0, 1, ?, ?, 'united airlines', 1000.0, 'income')",
            (c_pay, chk),
        ).lastrowid)
        b_mort = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, flow_type) VALUES ('Somerset Regal Bank', 2979.77, 1, ?, ?, 'expense')",
            (c_mort, chk),
        ).lastrowid)
        b_tier3 = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, flow_type) VALUES ('Tier3 Mystery Sub', 18.42, 12, ?, ?, 'expense')",
            (c_sub, cc),
        ).lastrowid)
        # Recurring transfer bill with include_transfer_in_budget=1 keeps is_transfer=1
        b_sav = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, transfer_account_id, match_merchant_regex, include_transfer_in_budget, flow_type) VALUES ('Monthly Savings', 700.0, 3, ?, ?, ?, 'acct# 8623', 1, 'expense')",
            (c_xfer, chk, ml),
        ).lastrowid)

        # Tier 1 disambiguation
        e1 = evaluate_transaction_enrichment(conn, {"account_id": cc, "tx_date": "2026-11-10", "amount": -29.99, "merchant_raw": "LA FITNESS CORP"})
        e2 = evaluate_transaction_enrichment(conn, {"account_id": cc, "tx_date": "2026-11-20", "amount": -31.98, "merchant_raw": "LA FITNESS CORP"})
        assert e1["bill_id"] == b_la_1 and e2["bill_id"] == b_la_2

        # Exclusion + range guardrails
        e_tesla_hit = evaluate_transaction_enrichment(conn, {"account_id": cc, "tx_date": "2026-11-15", "amount": -105.0, "merchant_raw": "TESLA AUTO PAYMENT"})
        e_tesla_sub = evaluate_transaction_enrichment(conn, {"account_id": cc, "tx_date": "2026-11-15", "amount": -105.0, "merchant_raw": "TESLA SUBSCRIPTION US"})
        assert e_tesla_hit["bill_id"] == b_tesla
        assert e_tesla_sub["bill_id"] is None

        # Paycheck min_amount floor + income sign check
        e_pay = evaluate_transaction_enrichment(conn, {"account_id": chk, "tx_date": "2026-11-01", "amount": 5320.0, "merchant_raw": "UNITED AIRLINES DIR DEP"})
        e_reimb = evaluate_transaction_enrichment(conn, {"account_id": chk, "tx_date": "2026-11-08", "amount": 140.0, "merchant_raw": "UNITED AIRLINES REFUND"})
        assert e_pay["bill_id"] == b_pay and e_pay["category_id"] == c_pay
        assert e_reimb["bill_id"] is None

        # Tier 2 truncated ACH merchant + Transfer Override Guard clears Plaid TRANSFER_OUT
        e_mort = evaluate_transaction_enrichment(
            conn,
            {
                "account_id": chk,
                "tx_date": "2026-11-01",
                "amount": -2979.77,
                "merchant_raw": "ACH HOLD SOMERSET REGAL B",
                "is_transfer": 1,
                "transfer_account_id": ml,
            },
        )
        assert e_mort["bill_id"] == b_mort
        assert e_mort["category_id"] == c_mort
        assert e_mort["is_transfer"] == 0
        assert e_mort["transfer_account_id"] is None

        # Tier 3 unambiguous same-account exact-amount due-window match without regex/name overlap
        e_t3 = evaluate_transaction_enrichment(conn, {"account_id": cc, "tx_date": "2026-11-13", "amount": -18.42, "merchant_raw": "DIGITAL SVCS #9912"})
        assert e_t3["bill_id"] == b_tier3 and e_t3["category_id"] == c_sub

        # Transfer recurring bill keeps transfer_account_id and propagates include_transfer_in_budget
        e_sav = evaluate_transaction_enrichment(conn, {"account_id": chk, "tx_date": "2026-11-03", "amount": -700.0, "merchant_raw": "Online Scheduled Payment To Acct# 8623"})
        assert e_sav["bill_id"] == b_sav
        assert e_sav["is_transfer"] == 1
        assert e_sav["transfer_account_id"] == ml
        assert e_sav["include_transfer_in_budget"] == 1


def test_v1360_bill_rule_consolidation_and_reviewed_tx_safety(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies:
    - `consolidate_redundant_bill_rules` migrates amount bounds/exclusions/auto_mark_reviewed onto `bills`
      and deletes shadow bill-only rules while preserving rules that also customize merchant names.
    - `apply_rules_to_existing` preserves manual category edits on `is_reviewed = 1` transactions.
    """
    from sol.backend.rules import apply_rules_to_existing, consolidate_redundant_bill_rules

    db_file = str(tmp_path / "v1360_consolidate.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking', 'checking')").lastrowid)
        g = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Fixed', 'expense', 'fixed')").lastrowid)
        c_util = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Fixed', 'Utilities', 'fixed')", (g,)).lastrowid)
        c_man = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Fixed', 'Manual Override', 'fixed')", (g,)).lastrowid)

        b1 = int(conn.execute("INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex) VALUES ('PSEG', 200.0, 15, ?, ?, 'PSEG')", (c_util, chk)).lastrowid)
        b2 = int(conn.execute("INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex) VALUES ('TD Loan', 105.0, 26, ?, ?, 'TD Auto')", (c_util, chk)).lastrowid)

        # Pure shadow bill rule with bounds + exclusions + auto_mark_reviewed (no custom set_merchant)
        r1 = int(conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, exclude_merchant_contains, min_amount, max_amount, set_bill_id, set_is_bill, set_is_reviewed, enabled) VALUES (10, 'contains', 'pseg', 'solar', 50, 500, ?, 1, 1, 1)",
            (b1,),
        ).lastrowid)
        # Rule with rule-only tag effect -> preserved cleanly
        r2 = int(conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, set_tags, set_bill_id, set_is_bill, enabled) VALUES (15, 'contains', 'td auto', 'autoloan', ?, 1, 1)",
            (b2,),
        ).lastrowid)

        res = consolidate_redundant_bill_rules(conn)
        assert len(res["deleted_rule_ids"]) == 1 and res["deleted_rule_ids"][0] == r1
        assert res["consolidated"] >= 2

        bill1 = dict(conn.execute("SELECT * FROM bills WHERE id = ?", (b1,)).fetchone())
        assert bill1["min_amount"] == pytest.approx(50.0)
        assert bill1["max_amount"] == pytest.approx(500.0)
        assert bill1["exclude_merchant_contains"] == "solar"
        assert bill1["auto_mark_reviewed"] == 1

        assert conn.execute("SELECT id FROM rules WHERE id = ?", (r1,)).fetchone() is None
        kept_r2 = dict(conn.execute("SELECT * FROM rules WHERE id = ?", (r2,)).fetchone())
        assert kept_r2["set_tags"] == "autoloan"

        # Reviewed transaction without an explicit rule/bill match must NOT be overwritten by smart fallback
        conn.execute("INSERT INTO rules (priority, match_type, match_merchant_regex, set_category_id, enabled) VALUES (20, 'contains', 'coffee', ?, 1)", (c_util,))
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, '2026-10-01', -12.0, 'LOCAL BODEGA', 'Local Bodega', ?, 0)",
            (chk, c_util),
        )
        tx_rev = int(conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, '2026-11-10', -12.0, 'LOCAL BODEGA', 'Local Bodega', ?, 1)",
            (chk, c_man),
        ).lastrowid)
        tx_unrev = int(conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, '2026-11-11', -6.0, 'COFFEE SHOP', 'Coffee Shop', ?, 0)",
            (chk, None),
        ).lastrowid)

        apply_rules_to_existing(conn, only_uncategorized=False)
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_rev,)).fetchone()["category_id"] == c_man
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_unrev,)).fetchone()["category_id"] == c_util


def test_v1360_rule_direction_comma_contains_counterparty_and_transfer_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies v1.36.0 Rule superpowers:
    - `direction` ('expense' vs 'income')
    - comma-separated terms in `contains` mode ('hms host, otg management, cibo')
    - `counterparty_name` fallback matching
    - `set_transfer_account_id` marking Transfer - <Account>
    """
    from sol.backend.rules import evaluate_transaction_enrichment

    db_file = str(tmp_path / "v1360_rules.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking', 'checking')").lastrowid)
        sav = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Short Term Savings', 'savings')").lastrowid)
        g = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Spending', 'expense', 'flex')").lastrowid)
        c_work = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Work', 'flex')", (g,)).lastrowid)
        c_ref = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Refunds', 'flex')", (g,)).lastrowid)

        conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, direction, match_account_id, set_category_id, enabled) VALUES (10, 'contains', 'hms host, otg management, cibo', 'expense', ?, ?, 1)",
            (chk, c_work),
        )
        conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, direction, set_category_id, enabled) VALUES (15, 'contains', 'cibo', 'income', ?, 1)",
            (c_ref,),
        )
        conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, set_transfer_account_id, enabled) VALUES (20, 'contains', 'vault', ?, 1)",
            (sav,),
        )

        # Matches comma term via counterparty_name + expense direction
        e1 = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-11-10", "amount": -19.50, "merchant_raw": "AIRPORT TERMINAL B", "counterparty_name": "OTG Management LLC"},
        )
        assert e1["category_id"] == c_work

        # Income direction routes to Refunds rule instead of Work expense rule
        e2 = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-11-11", "amount": 19.50, "merchant_raw": "CIBO EXPRESS"},
        )
        assert e2["category_id"] == c_ref

        # Transfer account action
        e3 = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-11-12", "amount": -300.0, "merchant_raw": "TRANSFER TO VAULT"},
        )
        assert e3["transfer_account_id"] == sav and e3["is_transfer"] == 1


def test_v1360_smart_history_mask_transfers_learned_names_and_tip_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies $0 Zero-API Local Intelligence:
    - Embedded 4-digit account mask transfer detection (`Online Scheduled Payment To Acct# 8623`)
    - Learned merchant rename map (2+ historical renames propagate to new raw variation)
    - Account-aware, amount-band, and small-refund smart categorization
    - Tip-tolerant pending->posted merge (even without `pending_external_tx_id`) preserving `is_reviewed`
    """
    from sol.backend.providers.base import NormalizedTransaction
    from sol.backend.rules import evaluate_transaction_enrichment
    from sol.backend.sync_service import _upsert_synced_transaction

    db_file = str(tmp_path / "v1360_smart.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('BOA Checking', 'checking', '3145')").lastrowid)
        sav = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('ML Cash', 'savings', '8623')").lastrowid)
        cc_work = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('Premium Rewards', 'credit', '1111')").lastrowid)
        cc_personal = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('Personal Card', 'credit', '2222')").lastrowid)

        g_spend = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Spending', 'expense', 'flex')").lastrowid)
        g_xfer = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Transfers', 'transfer', 'transfer')").lastrowid)
        c_work = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Work', 'flex')", (g_spend,)).lastrowid)
        c_groc = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Groceries', 'flex')", (g_spend,)).lastrowid)
        c_fuel = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'EV Charging', 'flex')", (g_spend,)).lastrowid)
        c_car = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Spending', 'Auto Maint', 'flex')", (g_spend,)).lastrowid)
        conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Transfers', 'Transfer', 'transfer')", (g_xfer,))

        # Seed history:
        # 1) Learned rename (2x raw 'STARFISH GRILL #...' -> 'Starfish Bistro')
        # 2) Same merchant = Work on cc_work vs Groceries on cc_personal
        # 3) Tesla: ~$14 -> EV Charging, ~$180 -> Auto Maint
        conn.executemany(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (cc_work, "2026-10-01", -24.0, "STARFISH GRILL #101 EWR", "Starfish Bistro", c_work),
                (cc_work, "2026-10-15", -26.0, "STARFISH GRILL #102 EWR", "Starfish Bistro", c_work),
                (cc_personal, "2026-10-03", -85.0, "WHOLEFDS #44", "Whole Foods", c_groc),
                (cc_personal, "2026-10-10", -92.0, "WHOLEFDS #45", "Whole Foods", c_groc),
                (cc_personal, "2026-10-12", -14.0, "TESLA SUPERCHARGER", "Tesla", c_fuel),
                (cc_personal, "2026-10-18", -180.0, "TESLA SERVICE", "Tesla", c_car),
            ],
        )

        # Learned rename + same-account Work pass + small refund inheritance
        e_learned = evaluate_transaction_enrichment(conn, {"account_id": cc_work, "tx_date": "2026-11-01", "amount": -22.0, "merchant_raw": "STARFISH GRILL #999 EWR"})
        assert e_learned["merchant_clean"] == "Starfish Bistro"
        assert e_learned["category_id"] == c_work

        e_refund = evaluate_transaction_enrichment(conn, {"account_id": cc_work, "tx_date": "2026-11-02", "amount": 22.0, "merchant_raw": "STARFISH GRILL #999 EWR"})
        assert e_refund["category_id"] == c_work

        # Amount-band disambiguation on Tesla
        e_charge = evaluate_transaction_enrichment(conn, {"account_id": cc_personal, "tx_date": "2026-11-05", "amount": -15.50, "merchant_raw": "TESLA"})
        e_svc = evaluate_transaction_enrichment(conn, {"account_id": cc_personal, "tx_date": "2026-11-06", "amount": -190.0, "merchant_raw": "TESLA"})
        assert e_charge["category_id"] == c_fuel
        assert e_svc["category_id"] == c_car

        # Account-mask internal transfer detection
        e_mask = evaluate_transaction_enrichment(conn, {"account_id": chk, "tx_date": "2026-11-07", "amount": -500.0, "merchant_raw": "Online Scheduled Payment To Acct# 8623"})
        assert e_mask["is_transfer"] == 1 and e_mask["transfer_account_id"] == sav

        # Tip-tolerant pending -> posted merge preserving user edit & is_reviewed
        cat_buckets = {c_work: "flex", c_groc: "flex", c_fuel: "flex", c_car: "flex"}
        st_pend = _upsert_synced_transaction(
            conn,
            account_id=cc_work,
            ntx=NormalizedTransaction(
                external_tx_id="plaid_pend_1",
                external_account_id="ext_cc_work",
                tx_date="2026-11-10",
                amount=-20.00,
                merchant_raw="LOCAL BISTRO #12",
                is_pending=True,
            ),
            rules=[],
            bills=[],
            category_buckets=cat_buckets,
        )
        assert st_pend == "added"
        p_id = int(conn.execute("SELECT id FROM transactions WHERE external_tx_id = 'plaid_pend_1'").fetchone()["id"])
        conn.execute("UPDATE transactions SET category_id = ?, is_reviewed = 1, merchant_clean = 'My Bistro' WHERE id = ?", (c_work, p_id))

        st_post = _upsert_synced_transaction(
            conn,
            account_id=cc_work,
            ntx=NormalizedTransaction(
                external_tx_id="plaid_post_1",
                external_account_id="ext_cc_work",
                tx_date="2026-11-11",
                amount=-24.00,  # +$4 tip (20% difference)
                merchant_raw="LOCAL BISTRO #12",
                is_pending=False,
            ),
            rules=[],
            bills=[],
            category_buckets=cat_buckets,
        )
        # v1.36.11 (#9): pending->posted settlement returns 'modified' instead of inflating 'added'
        assert st_post == "modified"
        assert conn.execute("SELECT id FROM transactions WHERE external_tx_id = 'plaid_pend_1'").fetchone() is None
        merged = dict(conn.execute("SELECT * FROM transactions WHERE external_tx_id = 'plaid_post_1'").fetchone())
        assert merged["is_pending"] == 0
        assert merged["amount"] == pytest.approx(-24.00)
        assert merged["is_reviewed"] == 1
        assert merged["category_id"] == c_work
        assert merged["merchant_clean"] == "My Bistro"


def test_v1360_recurring_discovery_watchdogs_and_mcp_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies:
    - `discover_recurring_suggestions` discovers genuine monthly subscriptions, ignores variable noise,
      and respects dismissal via `dismiss_recurring_suggestion` MCP & HTTP routes.
    - `_collect_system_alerts` surfaces recurring price hikes, overdue autopays, and unreviewed duplicates
      while ignoring charges with distinct 4+ digit reference/ticket numbers.
    - `consolidate_bill_rules` and `get_recurring_suggestions` MCP tools work end-to-end.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app, _collect_system_alerts, _dispatch_mcp_tool

    db_file = str(tmp_path / "v1360_watchdogs.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        cc = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Chase Card', 'credit')").lastrowid)
        g = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Entertainment', 'expense', 'flex')").lastrowid)
        c_ent = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Entertainment', 'Subscriptions', 'flex')", (g,)).lastrowid)

        # 4 monthly YouTube Premium charges (should be discovered) + variable Starbucks (should NOT)
        for m in ("2026-08-22", "2026-09-22", "2026-10-22", "2026-11-22"):
            conn.execute(
                "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, ?, -15.99, 'GOOGLE *YouTubePremium', 'YouTube Premium', ?, 1)",
                (cc, m, c_ent),
            )
        conn.executemany(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, ?, ?, 'STARBUCKS', 'Starbucks', ?, 1)",
            [
                (cc, "2026-08-05", -4.25, c_ent),
                (cc, "2026-09-14", -12.80, c_ent),
                (cc, "2026-10-03", -3.50, c_ent),
                (cc, "2026-11-19", -18.40, c_ent),
            ],
        )

        # Bill 1: Price hike ($40 expected, charged $55 on 2026-11-25)
        b_hike = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, is_autopay, is_active) VALUES ('Optimum', 40.0, 25, ?, ?, 1, 1)",
            (c_ent, cc),
        ).lastrowid)
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, bill_id, is_bill, category_id, is_reviewed) VALUES (?, '2026-11-25', -55.0, 'OPTIMUM', 'Optimum', ?, 1, ?, 0)",
            (cc, b_hike, c_ent),
        )

        # Bill 2: Overdue autopay (expected 2026-11-10, checked on ref today 2026-11-28, unmatched)
        b_overdue = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, is_autopay, is_active) VALUES ('City Water', 65.0, 10, ?, ?, 1, 1)",
            (c_ent, cc),
        ).lastrowid)

        # Unreviewed real duplicate vs distinct airline ticket numbers (should NOT flag airline)
        conn.executemany(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_reviewed) VALUES (?, ?, ?, ?, ?, 0)",
            [
                (cc, "2026-11-24", -29.0, "CAR WASH EXPRESS", "Car Wash Express"),
                (cc, "2026-11-25", -29.0, "CAR WASH EXPRESS", "Car Wash Express"),
                (cc, "2026-11-24", -312.50, "UNITED AIRLINES 0162411111", "United Airlines"),
                (cc, "2026-11-24", -312.50, "UNITED AIRLINES 0162422222", "United Airlines"),
            ],
        )

        alerts_res = _collect_system_alerts(conn, today=date(2026, 11, 28))
        ids = [a["id"] for a in alerts_res["alerts"]]
        assert any(aid.startswith(f"watchdog-hike-{b_hike}-") for aid in ids)
        assert f"watchdog-overdue-{b_overdue}-2026-11-10" in ids
        dup_alerts = [a for a in alerts_res["alerts"] if a["id"].startswith("watchdog-dup-")]
        assert len(dup_alerts) == 1
        assert "Car Wash Express" in dup_alerts[0]["title"]

    with TestClient(app) as client:
        sugs = _dispatch_mcp_tool("get_recurring_suggestions", {})["suggestions"]
        yt = [s for s in sugs if "youtube" in s["name"].lower()]
        assert len(yt) == 1
        assert yt[0]["expected_amount"] == pytest.approx(15.99)
        assert not any("starbucks" in s["name"].lower() for s in sugs)

        _dispatch_mcp_tool("dismiss_recurring_suggestion", {"suggestion_key": yt[0]["suggestion_key"]})
        sugs_after = client.get("/api/bills/suggestions").json()["suggestions"]
        assert not any(s["suggestion_key"] == yt[0]["suggestion_key"] for s in sugs_after)

        # Dismiss a watchdog via HTTP API
        clr = client.post(
            "/api/alerts/clear",
            json={"source": "watchdog", "alert_id": f"watchdog-overdue-{b_overdue}-2026-11-10"},
        )
        assert clr.status_code == 200

        with get_db(db_file) as conn2:
            after_alerts = _collect_system_alerts(conn2, today=date(2026, 11, 28))
            assert f"watchdog-overdue-{b_overdue}-2026-11-10" not in [a["id"] for a in after_alerts["alerts"]]


def test_v1362_custom_dates_repeat_yearly_monthly_and_month_end_clamping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Verifies v1.36.2 custom_dates_repeat ('yearly' & 'monthly') with end-of-month clamping:
    - Repeat Yearly on ['2026-05-15', '2026-09-15'] occurs every May 15 & Sep 15 across future years.
    - Repeat Yearly on ['2024-02-29'] clamps cleanly to 2026-02-28 in non-leap years and 2028-02-29 in leap years.
    - Repeat Monthly on ['2026-01-31'] clamps cleanly to 2026-02-28, 2026-04-30, and 2028-02-29.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app

    db_file = str(tmp_path / "v1362_custom_repeat.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with TestClient(app) as client:
        # 1. Repeat Yearly (e.g. EdisonSewer May 15 & Sep 15)
        r_yr = client.post(
            "/api/bills",
            json={
                "name": "EdisonSewer",
                "expected_amount": 311.98,
                "frequency": "custom_dates",
                "custom_dates": ["2026-05-15", "2026-09-15"],
                "custom_dates_repeat": "yearly",
            },
        )
        assert r_yr.status_code == 200
        b_yr_id = r_yr.json()["id"]

        may27 = client.get("/api/budget?month=2027-05").json()
        rec_may27 = next(r for r in may27["bills_section"]["all_recurring"] if r["id"] == b_yr_id)
        assert rec_may27["occurrences_in_month"] == ["2027-05-15"]
        assert rec_may27["custom_dates_repeat"] == "yearly"
        assert "Yearly" in rec_may27["occurrence_label"]
        assert rec_may27["monthly_equivalent"] == pytest.approx(52.0, abs=0.02)

        sep28 = client.get("/api/budget?month=2028-09").json()
        rec_sep28 = next(r for r in sep28["bills_section"]["all_recurring"] if r["id"] == b_yr_id)
        assert rec_sep28["occurrences_in_month"] == ["2028-09-15"]

        # 2. Repeat Monthly on the 31st -> clamps to Feb 28 (2026), Apr 30 (2026), Feb 29 (2028)
        r_mo = client.post(
            "/api/bills",
            json={
                "name": "End of Month Bill",
                "expected_amount": 100.0,
                "frequency": "custom_dates",
                "custom_dates": ["2026-01-31"],
                "custom_dates_repeat": "monthly",
            },
        )
        assert r_mo.status_code == 200
        b_mo_id = r_mo.json()["id"]

        for m_str, expected_occ in [
            ("2026-02", ["2026-02-28"]),
            ("2026-04", ["2026-04-30"]),
            ("2028-02", ["2028-02-29"]),
        ]:
            b_view = client.get(f"/api/budget?month={m_str}").json()
            rec_m = next(r for r in b_view["bills_section"]["all_recurring"] if r["id"] == b_mo_id)
            assert rec_m["occurrences_in_month"] == expected_occ


def test_plaid_sync_multipage_balances_fallback_mutation_retry_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """
    Verifies the stale-balance fix for Plaid /transactions/sync:
    1. Multi-page /transactions/sync captures response.accounts from EVERY page (not just first/last).
    2. Free POST /accounts/get fallback runs AFTER the sync loop completes when transactions change
       or active accounts are absent from response.accounts.
    3. BOA Checking (··3145) updates from $10,055.95 to $14,777.94 with balance_updated_at stamped.
    4. TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION restarts from the original cursor with cleared buffers.
    5. Paid endpoints (/accounts/balance/get, /transactions/refresh, /investments/refresh, /transactions/enrich)
       remain strictly blocked and are never called.
    6. Diagnostics log includes tx counts, accounts from_sync vs from_get, balance deltas, and last_successful_update.
    """
    import logging
    from sol.backend.main import _list_accounts_with_latest_balance

    db_file = str(tmp_path / "plaid_balance_sync.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="cid_test",
        plaid_secret="csec_test",
        plaid_env="production",
        sync_enabled=True,
        sync_hour=3,
        sync_minute=17,
    )

    called_paths: List[str] = []
    mutation_triggered = {"done": False}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        called_paths.append(path)
        body = json.loads(request.content.decode("utf-8"))

        if path == "/item/get":
            return httpx.Response(
                200,
                json={
                    "item": {"item_id": "item_boa_1", "consent_expiration_time": None},
                    "status": {
                        "transactions": {
                            "last_successful_update": "2026-12-02T14:30:00Z",
                            "last_failed_update": None,
                        }
                    },
                },
            )

        if path == "/transactions/sync":
            cursor = body.get("cursor")
            # Scenario A: multi-page sync for BOA Checking (··3145) + BOA Savings (··9999)
            if cursor == "cursor_boa_v1":
                return httpx.Response(
                    200,
                    json={
                        "accounts": [
                            {
                                "account_id": "boa_chk_3145",
                                "name": "BOA Checking",
                                "mask": "3145",
                                "type": "depository",
                                "subtype": "checking",
                                "balances": {"current": 14777.94, "available": 14777.94, "limit": None},
                            }
                        ],
                        "added": [
                            {
                                "transaction_id": "boa_tx_1",
                                "account_id": "boa_chk_3145",
                                "date": "2026-12-01",
                                "amount": -5830.05,  # Plaid negative = inflow (+5830.05 in Sol)
                                "name": "UNITED AIRLINES PAYROLL",
                                "merchant_name": "United Airlines",
                                "pending": False,
                            },
                            {
                                "transaction_id": "boa_tx_2",
                                "account_id": "boa_chk_3145",
                                "date": "2026-12-01",
                                "amount": -1871.71,
                                "name": "EXPENSE REIMBURSEMENT",
                                "merchant_name": "United Airlines",
                                "pending": False,
                            },
                            {
                                "transaction_id": "boa_tx_3",
                                "account_id": "boa_chk_3145",
                                "date": "2026-12-02",
                                "amount": 2979.77,  # Plaid positive = outflow (-2979.77 in Sol)
                                "name": "MORTGAGE PAYMENT",
                                "merchant_name": "Mortgage",
                                "pending": False,
                            },
                        ],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor_boa_v1_p2",
                        "has_more": True,
                    },
                )
            if cursor == "cursor_boa_v1_p2":
                # Page 2 ONLY includes BOA Savings — BOA Checking from Page 1 MUST be retained!
                return httpx.Response(
                    200,
                    json={
                        "accounts": [
                            {
                                "account_id": "boa_sav_9999",
                                "name": "BOA Savings",
                                "mask": "9999",
                                "type": "depository",
                                "subtype": "savings",
                                "balances": {"current": 25000.00, "available": 25000.00, "limit": None},
                            }
                        ],
                        "added": [
                            {
                                "transaction_id": "boa_sav_tx_1",
                                "account_id": "boa_sav_9999",
                                "date": "2026-12-02",
                                "amount": -12.50,
                                "name": "INTEREST PAID",
                                "merchant_name": "Bank of America",
                                "pending": False,
                            }
                        ],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor_boa_v2",
                        "has_more": False,
                    },
                )

            # Scenario B: mid-pagination mutation retry from cursor_boa_v2
            if cursor == "cursor_boa_v2" and not mutation_triggered["done"]:
                return httpx.Response(
                    200,
                    json={
                        "accounts": [
                            {
                                "account_id": "boa_chk_3145",
                                "name": "BOA Checking",
                                "mask": "3145",
                                "type": "depository",
                                "subtype": "checking",
                                "balances": {"current": 99999.99, "available": 99999.99, "limit": None},
                            }
                        ],
                        "added": [
                            {
                                "transaction_id": "stale_discarded_tx",
                                "account_id": "boa_chk_3145",
                                "date": "2026-12-02",
                                "amount": 10.00,
                                "name": "STALE TX",
                                "pending": False,
                            }
                        ],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor_mutated_p2",
                        "has_more": True,
                    },
                )
            if cursor == "cursor_mutated_p2":
                mutation_triggered["done"] = True
                return httpx.Response(
                    400,
                    json={
                        "error_type": "TRANSACTIONS_ERROR",
                        "error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
                        "error_message": "Underlying transaction data changed during pagination",
                    },
                )
            if cursor == "cursor_boa_v2" and mutation_triggered["done"]:
                return httpx.Response(
                    200,
                    json={
                        "accounts": [
                            {
                                "account_id": "boa_chk_3145",
                                "name": "BOA Checking",
                                "mask": "3145",
                                "type": "depository",
                                "subtype": "checking",
                                "balances": {"current": 14750.00, "available": 14750.00, "limit": None},
                            }
                        ],
                        "added": [
                            {
                                "transaction_id": "fresh_retry_tx",
                                "account_id": "boa_chk_3145",
                                "date": "2026-12-02",
                                "amount": 27.94,
                                "name": "COFFEE SHOP",
                                "merchant_name": "Coffee Shop",
                                "pending": False,
                            }
                        ],
                        "modified": [],
                        "removed": [],
                        "next_cursor": "cursor_boa_v3",
                        "has_more": False,
                    },
                )

        if path == "/accounts/get":
            # Note: omits boa_chk_3145's available on first run to test non-null merge with /transactions/sync
            chk_current = 14750.00 if mutation_triggered["done"] else 14777.94
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "account_id": "boa_chk_3145",
                            "name": "BOA Checking",
                            "mask": "3145",
                            "type": "depository",
                            "subtype": "checking",
                            "balances": {"current": chk_current, "available": None, "limit": None},
                        },
                        {
                            "account_id": "boa_sav_9999",
                            "name": "BOA Savings",
                            "mask": "9999",
                            "type": "depository",
                            "subtype": "savings",
                            "balances": {"current": 25000.00, "available": 25000.00, "limit": None},
                        },
                    ]
                },
            )

        return httpx.Response(404, json={"error_message": f"Unexpected path {path}"})

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    plaid = PlaidProvider(settings=settings, http_client=mock_client)

    # Confirm /transactions/enrich and other paid endpoints are blocked
    for paid_ep in ("/accounts/balance/get", "/transactions/refresh", "/investments/refresh", "/transactions/enrich"):
        with pytest.raises(PlaidBillingGuardrailError):
            plaid._assert_endpoint_allowed(paid_ep)

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-prod-boa", key_file)
        cur_i = conn.execute(
            """
            INSERT INTO institutions (provider, external_item_id, name, logo_base64, encrypted_credentials, sync_cursor, status)
            VALUES ('plaid', 'item_boa_1', 'Bank of America', 'stub', ?, 'cursor_boa_v1', 'ok')
            """,
            (enc,),
        )
        inst_id = int(cur_i.lastrowid)
        cur_a = conn.execute(
            """
            INSERT INTO accounts (
                institution_id, external_account_id, name, mask, account_type, tracking_mode, sync_cadence
            ) VALUES (?, 'boa_chk_3145', 'BOA Checking', '3145', 'checking', 'transactions', 'daily')
            """,
            (inst_id,),
        )
        chk_id = int(cur_a.lastrowid)
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, source)
            VALUES (?, '2026-12-01', 10055.95, 10055.95, 'sync')
            """,
            (chk_id,),
        )

        with caplog.at_level(logging.INFO, logger="sol.sync"):
            res1 = sync_single_institution(
                conn, inst_id, provider=plaid, today=date(2026, 12, 2), daily_only=True
            )

        assert res1["status"] == "ok"
        assert res1["tx_added"] == 4
        assert res1["accounts_from_sync"] == 2
        assert res1["accounts_from_get"] == 2
        assert res1["plaid_last_update_at"] == "2026-12-02T14:30:00Z"
        assert res1["balance_updated_at"] is not None

        # Verify /transactions/sync ran BEFORE /accounts/get and zero paid endpoints were called
        assert called_paths == ["/transactions/sync", "/transactions/sync", "/accounts/get", "/item/get"]

        # Verify BOA Checking updated from 10055.95 -> 14777.94 and preserved non-null available from page 1
        accts = _list_accounts_with_latest_balance(conn)
        boa_chk = next(a for a in accts if a["external_account_id"] == "boa_chk_3145")
        boa_sav = next(a for a in accts if a["external_account_id"] == "boa_sav_9999")
        assert boa_chk["current_balance"] == 14777.94
        assert boa_chk["available_balance"] == 14777.94
        assert boa_chk["balance_updated_at"] is not None
        assert boa_sav["current_balance"] == 25000.00

        # Verify diagnostic log captured tx counts, sources, delta, and last_successful_update
        log_text = "\n".join(r.getMessage() for r in caplog.records)
        assert "tx added=4 modified=0 removed=0" in log_text
        assert "accounts from_sync=2 from_get=2" in log_text
        assert "10055.95->14777.94" in log_text
        assert "plaid_last_update_at=2026-12-02T14:30:00Z" in log_text

        # Scenario B: run next sync which hits TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION and retries
        called_paths.clear()
        res2 = sync_single_institution(
            conn, inst_id, provider=plaid, today=date(2026, 12, 2), daily_only=True
        )
        assert res2["status"] == "ok"
        assert res2["tx_added"] == 1
        # Stale page-1 transaction from failed attempt must NOT exist; fresh retry tx MUST exist
        assert conn.execute(
            "SELECT 1 FROM transactions WHERE external_tx_id = 'stale_discarded_tx'"
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM transactions WHERE external_tx_id = 'fresh_retry_tx'"
        ).fetchone() is not None
        # Balance reflects the retried sync (14750.00), NOT the discarded 99999.99
        boa_chk_after = next(
            a for a in _list_accounts_with_latest_balance(conn) if a["external_account_id"] == "boa_chk_3145"
        )
        assert boa_chk_after["current_balance"] == 14750.00
        assert conn.execute("SELECT sync_cursor FROM institutions WHERE id = ?", (inst_id,)).fetchone()[0] == "cursor_boa_v3"


def test_plaid_sync_null_balance_preservation_depository_fallback_and_atomicity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Verifies:
    1. Omitted (None) balance fields never overwrite existing numeric balances with null or 0.0.
    2. Explicit 0.0 balance DOES update the account balance to 0.0.
    3. Depository accounts with null current_balance and no prior balance fall back to available_balance.
    4. Atomic SAVEPOINT rolls back balances and cursor together if transaction apply raises an error.
    """
    from sol.backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider

    db_file = str(tmp_path / "plaid_null_atomic.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    class _SeqProvider(SyncProvider):
        def __init__(self, result: ProviderSyncResult):
            self._result = result

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            return self._result

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-test-null", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, sync_cursor, status)
                VALUES ('plaid', 'item_null_1', 'Test Bank', ?, 'cur_0', 'ok')
                """,
                (enc,),
            ).lastrowid
        )

        # 1. Initial sync: brand-new checking with current=None, available=2500.0 -> falls back to 2500.0;
        #    credit card with current=-500.0, available=9500.0, limit=10000.0
        sync_single_institution(
            conn,
            inst_id,
            provider=_SeqProvider(
                ProviderSyncResult(
                    accounts=[
                        NormalizedAccount(
                            external_account_id="chk_fallback",
                            name="Fallback Checking",
                            official_name=None,
                            mask="1001",
                            account_type="checking",
                            current_balance=None,
                            available_balance=2500.0,
                            credit_limit=None,
                        ),
                        NormalizedAccount(
                            external_account_id="crd_preserve",
                            name="Preserve Card",
                            official_name=None,
                            mask="2002",
                            account_type="credit",
                            current_balance=-500.0,
                            available_balance=9500.0,
                            credit_limit=10000.0,
                        ),
                    ],
                    next_cursor="cur_1",
                    status="ok",
                )
            ),
            today=date(2026, 12, 1),
            force_write=True,
        )

        chk_row = conn.execute(
            """
            SELECT ab.current_balance, ab.available_balance
            FROM accounts a JOIN account_balances ab ON ab.account_id = a.id
            WHERE a.external_account_id = 'chk_fallback'
            """
        ).fetchone()
        assert chk_row["current_balance"] == 2500.0
        assert chk_row["available_balance"] == 2500.0

        # 2. Next sync omits current_balance & credit_limit on crd_preserve -> existing numeric values preserved!
        sync_single_institution(
            conn,
            inst_id,
            provider=_SeqProvider(
                ProviderSyncResult(
                    accounts=[
                        NormalizedAccount(
                            external_account_id="crd_preserve",
                            name="Preserve Card",
                            official_name=None,
                            mask="2002",
                            account_type="credit",
                            current_balance=None,
                            available_balance=None,
                            credit_limit=None,
                        )
                    ],
                    next_cursor="cur_2",
                    status="ok",
                )
            ),
            today=date(2026, 12, 2),
            force_write=True,
        )
        crd_row = conn.execute(
            """
            SELECT ab.current_balance, ab.available_balance, ab.credit_limit
            FROM accounts a JOIN account_balances ab ON ab.account_id = a.id
            WHERE a.external_account_id = 'crd_preserve'
            ORDER BY ab.balance_date DESC LIMIT 1
            """
        ).fetchone()
        assert crd_row["current_balance"] == -500.0
        assert crd_row["available_balance"] == 9500.0
        assert crd_row["credit_limit"] == 10000.0

        # 3. Explicit 0.0 balance DOES update to 0.0 (paid-off card)
        sync_single_institution(
            conn,
            inst_id,
            provider=_SeqProvider(
                ProviderSyncResult(
                    accounts=[
                        NormalizedAccount(
                            external_account_id="crd_preserve",
                            name="Preserve Card",
                            official_name=None,
                            mask="2002",
                            account_type="credit",
                            current_balance=0.0,
                            available_balance=10000.0,
                            credit_limit=None,
                        )
                    ],
                    next_cursor="cur_3",
                    status="ok",
                )
            ),
            today=date(2026, 12, 2),
            force_write=True,
        )
        crd_zero = conn.execute(
            """
            SELECT ab.current_balance, ab.available_balance, ab.credit_limit
            FROM accounts a JOIN account_balances ab ON ab.account_id = a.id
            WHERE a.external_account_id = 'crd_preserve'
            ORDER BY ab.balance_date DESC LIMIT 1
            """
        ).fetchone()
        assert crd_zero["current_balance"] == 0.0
        assert crd_zero["available_balance"] == 10000.0
        assert crd_zero["credit_limit"] == 10000.0

        # 4. Atomicity: force an error inside _upsert_synced_transaction -> balance AND cursor roll back!
        import sol.backend.sync_service as sync_mod

        def _boom(*args, **kwargs):
            raise RuntimeError("Simulated mid-sync DB failure")

        monkeypatch.setattr(sync_mod, "_upsert_synced_transaction", _boom)
        with pytest.raises(RuntimeError, match="Simulated mid-sync DB failure"):
            sync_single_institution(
                conn,
                inst_id,
                provider=_SeqProvider(
                    ProviderSyncResult(
                        accounts=[
                            NormalizedAccount(
                                external_account_id="chk_fallback",
                                name="Fallback Checking",
                                official_name=None,
                                mask="1001",
                                account_type="checking",
                                current_balance=9999.0,
                                available_balance=9999.0,
                            )
                        ],
                        added=[
                            NormalizedTransaction(
                                external_tx_id="tx_boom_1",
                                external_account_id="chk_fallback",
                                tx_date="2026-12-02",
                                amount=-25.0,
                                merchant_raw="Boom Merchant",
                            )
                        ],
                        next_cursor="cur_4_should_rollback",
                        status="ok",
                    )
                ),
                today=date(2026, 12, 2),
                force_write=True,
            )

        # Balance must remain 2500.0 and cursor must remain cur_3
        chk_after_err = conn.execute(
            """
            SELECT ab.current_balance
            FROM accounts a JOIN account_balances ab ON ab.account_id = a.id
            WHERE a.external_account_id = 'chk_fallback'
            ORDER BY ab.balance_date DESC LIMIT 1
            """
        ).fetchone()
        assert chk_after_err["current_balance"] == 2500.0
        assert conn.execute("SELECT sync_cursor FROM institutions WHERE id = ?", (inst_id,)).fetchone()[0] == "cur_3"


def test_depository_prefers_available_balance_credit_stays_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sol.backend.budget_service import get_balance_history, get_net_worth_history
    from sol.backend.main import _list_accounts_with_latest_balance

    db_file = str(tmp_path / "dep_avail.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    with get_db(db_file) as conn:
        inst_id = int(
            conn.execute("INSERT INTO institutions (provider, name, status) VALUES ('plaid', 'Bank of America', 'ok')").lastrowid
        )
        chk_id = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, name, mask, account_type) VALUES (?, 'BOA Checking', '3145', 'checking')",
                (inst_id,),
            ).lastrowid
        )
        sav_null_avail_id = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, name, mask, account_type) VALUES (?, 'BOA Savings', '2917', 'savings')",
                (inst_id,),
            ).lastrowid
        )
        crd_id = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, name, mask, account_type) VALUES (?, 'BOA CCR', '8229', 'credit')",
                (inst_id,),
            ).lastrowid
        )

        # BOA Checking has posted 10055.95, available 14777.94 -> Sol should display 14777.94
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, source)
            VALUES (?, '2026-12-02', 10055.95, 14777.94, 'sync')
            """,
            (chk_id,),
        )
        # BOA Savings has available NULL -> falls back to current 1492.75
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, source)
            VALUES (?, '2026-12-02', 1492.75, NULL, 'sync')
            """,
            (sav_null_avail_id,),
        )
        # Credit card must strictly use current (-2594.96), NEVER available (3905.04)
        conn.execute(
            """
            INSERT INTO account_balances (account_id, balance_date, current_balance, available_balance, credit_limit, source)
            VALUES (?, '2026-12-02', -2594.96, 3905.04, 6500.00, 'sync')
            """,
            (crd_id,),
        )

        accts = {a["id"]: a for a in _list_accounts_with_latest_balance(conn)}
        assert accts[chk_id]["current_balance"] == 14777.94
        assert accts[chk_id]["posted_balance"] == 10055.95
        assert accts[chk_id]["available_balance"] == 14777.94
        assert accts[sav_null_avail_id]["current_balance"] == 1492.75
        assert accts[crd_id]["current_balance"] == -2594.96
        assert accts[crd_id]["available_balance"] == 3905.04

        nw = get_net_worth_history(conn)
        assert nw["current_assets"] == round(14777.94 + 1492.75, 2)
        assert nw["current_liabilities"] == -2594.96
        assert nw["current_net_worth"] == round(14777.94 + 1492.75 - 2594.96, 2)

        hist = get_balance_history(conn, account_ids=[chk_id])
        assert hist["snapshots"][0]["current_balance"] == 14777.94


def test_stuck_pending_csv_cutoff_in_place_reconcile_and_tombstone_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Reproduces and verifies the fix for stuck `Pending` transactions:
    1. CSV-imported `is_pending = 1` rows dated BEFORE `sync_start_date` (e.g. Nov 27-29 with
       cutoff Nov 30) resolve to `is_pending = 0` IN PLACE when Plaid's posted rows arrive,
       while posted historical rows before `sync_start_date` remain skipped.
    2. In-place pending->posted update preserves primary key `id`, `transfer_peer_tx_id`
       (`±$4,000.00` linked transfer), `category_id`, `merchant_clean`, and `is_reviewed = 1`,
       without colliding with `TxMatcher`.
    3. Multiple pending charges at the same merchant on the same card (`Rover -$45.00` and
       `Rover -$194.25`) both resolve cleanly via exact-cent priority matching.
    4. `POST /api/accounts/{id}/clear-deleted-tombstones` resets `institutions.sync_cursor = NULL`
       so unblocked transactions re-sync on cursor replay without duplicating older history.
    """
    from fastapi.testclient import TestClient
    from sol.backend.main import app
    from sol.backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider

    db_file = str(tmp_path / "stuck_pending.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-boa-pending", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, name, logo_base64, encrypted_credentials, sync_cursor, status)
                VALUES ('plaid', 'item_boa_pend', 'Bank of America', 'stub', ?, 'stale_tip_cursor', 'ok')
                """,
                (enc,),
            ).lastrowid
        )
        chk_id = int(
            conn.execute(
                """
                INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, sync_cadence, sync_start_date)
                VALUES (?, 'boa_chk_3145', 'BOA Checking', '3145', 'checking', 'daily', '2026-11-30')
                """,
                (inst_id,),
            ).lastrowid
        )
        ccr_id = int(
            conn.execute(
                """
                INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, sync_cadence, sync_start_date)
                VALUES (?, 'boa_ccr_8229', 'BOA CCR Online Shopping', '8229', 'credit', 'daily', '2026-11-30')
                """,
                (inst_id,),
            ).lastrowid
        )
        prm_id = int(
            conn.execute(
                """
                INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, sync_cadence, sync_start_date)
                VALUES (?, 'boa_prm_8623', 'BOA Premium Rewards', '8623', 'credit', 'daily', '2026-11-30')
                """,
                (inst_id,),
            ).lastrowid
        )

        grp_id = int(
            conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Pets & Food', 'expense', 'flex')").lastrowid
        )
        cat_rover = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Pets & Food', 'Rover', 'flex')",
                (grp_id,),
            ).lastrowid
        )
        cat_food = int(
            conn.execute(
                "INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Pets & Food', 'Restaurants', 'flex')",
                (grp_id,),
            ).lastrowid
        )

        # Seed CSV-imported Pending rows before cutoff (Nov 27-29), including linked ±$4,000 transfer & two Rover charges
        xfer_out_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    is_pending, is_reviewed, is_transfer, transfer_account_id
                ) VALUES (?, 'csv_boa_xfer_out', '2026-11-29', -4000.00, 'Bank Of America', 'Bank Of America', 1, 1, 1, ?)
                """,
                (chk_id, prm_id),
            ).lastrowid
        )
        xfer_in_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    is_pending, is_reviewed, is_transfer, transfer_account_id, transfer_peer_tx_id
                ) VALUES (?, 'csv_boa_xfer_in', '2026-11-29', 4000.00, 'Bank Of America', 'Bank Of America', 1, 1, 1, ?, ?)
                """,
                (prm_id, chk_id, xfer_out_id),
            ).lastrowid
        )
        conn.execute("UPDATE transactions SET transfer_peer_tx_id = ? WHERE id = ?", (xfer_in_id, xfer_out_id))

        # Simplifi transfer with different merchant text from Plaid ('Bank Of America' vs 'FIDELITY BROKERAGE')
        boa_4108_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    is_pending, is_reviewed, is_transfer
                ) VALUES (?, 'csv_boa_4108', '2026-11-28', 4108.28, 'Bank Of America', 'Bank Of America', 1, 1, 1)
                """,
                (chk_id,),
            ).lastrowid
        )
        # LongHorn on Nov 27 (before Nov 30 cutoff)
        lh_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    category_id, is_pending, is_reviewed
                ) VALUES (?, 'csv_lh_27', '2026-11-27', -63.13, 'LongHorn Steakhouse', 'LongHorn Steakhouse', ?, 1, 1)
                """,
                (prm_id, cat_food),
            ).lastrowid
        )
        # Two Rover pending rows on the same card (-194.25 and -45.00)
        rov1_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    category_id, is_pending, is_reviewed
                ) VALUES (?, 'csv_rov_194', '2026-11-29', -194.25, 'Rover', 'Rover', ?, 1, 1)
                """,
                (ccr_id, cat_rover),
            ).lastrowid
        )
        rov2_id = int(
            conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean,
                    category_id, is_pending, is_reviewed
                ) VALUES (?, 'csv_rov_45', '2026-11-29', -45.00, 'Rover', 'Rover', ?, 1, 1)
                """,
                (ccr_id, cat_rover),
            ).lastrowid
        )
        # Tombstone one Plaid ID on BOA CCR so we can test Reset Blocked Transactions
        conn.execute(
            "INSERT INTO deleted_external_tx_ids (external_tx_id, account_id) VALUES ('plaid_wendys_1694', ?)",
            (ccr_id,),
        )

    # Clear tombstones via API -> must clear deleted_external_tx_ids AND reset institutions.sync_cursor to NULL
    with TestClient(app) as client:
        clr = client.post(f"/api/accounts/{ccr_id}/clear-deleted-tombstones")
        assert clr.status_code == 200
        assert clr.json()["cleared"] == 1

    with get_db(db_file) as conn:
        assert conn.execute("SELECT sync_cursor FROM institutions WHERE id = ?", (inst_id,)).fetchone()[0] is None

        seen_cursors: List[Optional[str]] = []

        class _ReplayProvider(SyncProvider):
            def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
                seen_cursors.append(sync_cursor)
                return ProviderSyncResult(
                    accounts=[
                        NormalizedAccount("boa_chk_3145", "BOA Checking", None, "3145", "checking", 10055.95, 14777.94),
                        NormalizedAccount("boa_ccr_8229", "BOA CCR Online Shopping", None, "8229", "credit", -2594.96, 3905.04, 6500.0),
                        NormalizedAccount("boa_prm_8623", "BOA Premium Rewards", None, "8623", "credit", -3102.15, 6197.85, 9300.0),
                    ],
                    added=[
                        NormalizedTransaction("plaid_xfer_out_4k", "boa_chk_3145", "2026-11-29", -4000.00, "Online Banking payment to CRD 8623", is_pending=False),
                        NormalizedTransaction("plaid_xfer_in_4k", "boa_prm_8623", "2026-11-29", 4000.00, "ONLINE PAYMENT FROM CHK 3145", is_pending=False),
                        NormalizedTransaction("plaid_4108", "boa_chk_3145", "2026-11-28", 4108.28, "DES:ACH DEPOSIT ID:9912", is_pending=False),
                        NormalizedTransaction("plaid_lh_6313", "boa_prm_8623", "2026-11-29", -63.13, "LONGHORN STEAKHOUSE #5412", "LongHorn Steakhouse", is_pending=False),
                        NormalizedTransaction("plaid_rov_194", "boa_ccr_8229", "2026-11-30", -194.25, "ROVER.COM", "Rover", is_pending=False),
                        NormalizedTransaction("plaid_rov_45", "boa_ccr_8229", "2026-11-30", -45.00, "ROVER.COM", "Rover", is_pending=False),
                        NormalizedTransaction("plaid_wendys_1694", "boa_ccr_8229", "2026-11-30", -16.94, "WENDYS #0412", "Wendy's", is_pending=False),
                        # Old historical posted transactions from October/2025 -> MUST be skipped by cutoff / replay guard!
                        NormalizedTransaction("plaid_old_oct_1", "boa_chk_3145", "2026-10-12", -88.00, "OLD UTILITY BILL", is_pending=False),
                        NormalizedTransaction("plaid_old_2025", "boa_prm_8623", "2025-08-04", -120.00, "OLD HOTEL", is_pending=False),
                    ],
                    next_cursor="fresh_reconciled_cursor",
                    status="ok",
                )

        res = sync_single_institution(
            conn,
            inst_id,
            provider=_ReplayProvider(),
            today=date(2026, 12, 2),
            force_write=True,
            reset_cursor=True,
            reconcile_only_recent_days=14,
            unblocked_ext_ids={"plaid_wendys_1694"},
        )
        assert seen_cursors == [None]
        assert res["status"] == "ok"
        assert res["pending_resolved"] == 6
        assert res["tx_skipped_cutoff"] == 2

        # Every single pre-existing pending row must now be is_pending == 0 with SAME id & preserved user metadata!
        for orig_id in (xfer_out_id, xfer_in_id, boa_4108_id, lh_id, rov1_id, rov2_id):
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (orig_id,)).fetchone()
            assert row is not None
            assert row["is_pending"] == 0
            assert row["is_reviewed"] == 1

        # Linked transfer peer IDs must still point to each other!
        xo = conn.execute("SELECT transfer_peer_tx_id FROM transactions WHERE id = ?", (xfer_out_id,)).fetchone()
        xi = conn.execute("SELECT transfer_peer_tx_id FROM transactions WHERE id = ?", (xfer_in_id,)).fetchone()
        assert xo["transfer_peer_tx_id"] == xfer_in_id
        assert xi["transfer_peer_tx_id"] == xfer_out_id

        # Categories preserved on Rover & LongHorn, unblocked Wendy's imported, and old Oct/2025 skipped
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (rov1_id,)).fetchone()[0] == cat_rover
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (rov2_id,)).fetchone()[0] == cat_rover
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (lh_id,)).fetchone()[0] == cat_food
        assert conn.execute("SELECT 1 FROM transactions WHERE external_tx_id = 'plaid_wendys_1694'").fetchone() is not None
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 7


def test_plaid_3tier_health_and_classic_update_mode_link_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Verifies:
    1. /item/get persists last_failed_update, last_error_code, and last_error_message in SQLite
       (and clears last_error_code/message back to NULL when item.error becomes null).
    2. 3-tier health priority: action_required > failing > healthy.
    3. Update Mode /link/token/create omits `products`, retries without `redirect_uri` if Plaid
       rejects redirect_uri for a Classic item, and /api/plaid/link-token returns structured JSON errors.
    4. Zero paid Plaid endpoints are called.
    """
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient
    from sol.backend.main import _get_sync_health, app, compute_plaid_item_health

    db_file = str(tmp_path / "plaid_health_v1368.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("PLAID_CLIENT_ID", "cid_test")
    monkeypatch.setenv("PLAID_SECRET", "csec_test")
    monkeypatch.setenv("PLAID_ENV", "production")
    monkeypatch.setenv("PLAID_REDIRECT_URI", "https://sol.example.com/oauth")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    now = datetime(2026, 12, 2, 16, 0, 0, tzinfo=timezone.utc)
    assert compute_plaid_item_health(
        {
            "last_error_code": "ITEM_LOGIN_REQUIRED",
            "plaid_last_update_at": "2026-12-02T15:00:00Z",
            "plaid_last_failed_at": "2026-12-02T15:30:00Z",
        },
        now=now,
    )["state"] == "action_required"
    assert compute_plaid_item_health(
        {
            "last_error_code": None,
            "consent_expiration_time": "2026-12-06T00:00:00Z",
            "plaid_last_update_at": "2026-12-02T15:00:00Z",
        },
        now=now,
    )["state"] == "action_required"
    assert compute_plaid_item_health(
        {
            "last_error_code": None,
            "plaid_last_update_at": "2026-12-01T10:00:00Z",
            "plaid_last_failed_at": "2026-12-02T12:00:00Z",
        },
        now=now,
    )["state"] == "failing"
    assert compute_plaid_item_health(
        {
            "last_error_code": None,
            "plaid_last_update_at": "2026-11-29T10:00:00Z",
        },
        now=now,
    )["state"] == "failing"
    assert compute_plaid_item_health(
        {
            "last_error_code": None,
            "plaid_last_update_at": "2026-12-02T14:00:00Z",
            "plaid_last_failed_at": "2026-12-01T10:00:00Z",
        },
        now=now,
    )["state"] == "healthy"

    live_now = datetime.now(timezone.utc)
    t_old_ok = (live_now - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_fail_1 = (live_now - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_fail_2 = (live_now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t_rec_ok = (live_now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

    phase = {"step": "failing"}
    seen_link_payloads: List[Dict[str, Any]] = []
    seen_paths: List[str] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen_paths.append(path)
        body = json.loads(request.content.decode("utf-8"))

        if path == "/transactions/sync":
            return httpx.Response(
                200,
                json={"added": [], "modified": [], "removed": [], "accounts": [], "next_cursor": "c1", "has_more": False},
            )
        if path == "/accounts/get":
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "account_id": "aaa_crd_1",
                            "name": "AAA Card",
                            "mask": "2776",
                            "type": "credit",
                            "subtype": "credit card",
                            "balances": {"current": 1560.08, "available": 6739.00, "limit": 8300.0},
                        }
                    ]
                },
            )
        if path == "/item/get":
            if phase["step"] == "failing":
                return httpx.Response(
                    200,
                    json={
                        "item": {"item_id": "item_aaa_1", "error": None, "consent_expiration_time": None},
                        "status": {
                            "transactions": {
                                "last_successful_update": t_old_ok,
                                "last_failed_update": t_fail_1,
                            }
                        },
                    },
                )
            if phase["step"] == "error":
                return httpx.Response(
                    200,
                    json={
                        "item": {
                            "item_id": "item_aaa_1",
                            "error": {
                                "error_type": "ITEM_ERROR",
                                "error_code": "ITEM_LOGIN_REQUIRED",
                                "error_message": "the login details of this item have changed",
                            },
                            "consent_expiration_time": None,
                        },
                        "status": {
                            "transactions": {
                                "last_successful_update": t_old_ok,
                                "last_failed_update": t_fail_2,
                            }
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "item": {"item_id": "item_aaa_1", "error": None, "consent_expiration_time": None},
                    "status": {
                        "transactions": {
                            "last_successful_update": t_rec_ok,
                            "last_failed_update": t_fail_2,
                        }
                    },
                },
            )
        if path == "/link/token/create":
            seen_link_payloads.append(body)
            if "redirect_uri" in body:
                return httpx.Response(
                    400,
                    json={
                        "error_type": "INVALID_REQUEST",
                        "error_code": "INVALID_FIELD",
                        "error_message": "redirect_uri is not supported for this classic item",
                    },
                )
            return httpx.Response(200, json={"link_token": "link-update-aaa-123", "expiration": "2026-12-03T00:00:00Z"})
        return httpx.Response(404, json={"error_message": f"Unexpected {path}"})

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="cid_test",
        plaid_secret="csec_test",
        plaid_env="production",
        plaid_redirect_uri="https://sol.example.com/oauth",
    )
    plaid = PlaidProvider(settings=settings, http_client=mock_client)

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-aaa-1", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, name, logo_base64, encrypted_credentials, status)
                VALUES ('plaid', 'item_aaa_1', 'AAA Visa Signature Credit Card', 'stub', ?, 'ok')
                """,
                (enc,),
            ).lastrowid
        )

        # 1. Failing state from /item/get (last_failed_update > last_successful_update)
        sync_single_institution(conn, inst_id, provider=plaid, today=date(2026, 12, 2), force_write=True)
        h1 = _get_sync_health(conn)["institutions"][0]
        assert h1["plaid_last_failed_at"] == t_fail_1
        assert h1["last_error_code"] is None
        assert h1["health"]["state"] == "failing"

        # 2. Action Required from item.error
        phase["step"] = "error"
        sync_single_institution(conn, inst_id, provider=plaid, today=date(2026, 12, 2), force_write=True)
        h2 = _get_sync_health(conn)["institutions"][0]
        assert h2["last_error_code"] == "ITEM_LOGIN_REQUIRED"
        assert "changed" in (h2["last_error_message"] or "")
        assert h2["health"]["state"] == "action_required"

        # 3. Auto-reset back to Healthy when /item/get succeeds & item.error is null
        phase["step"] = "recovered"
        sync_single_institution(conn, inst_id, provider=plaid, today=date(2026, 12, 2), force_write=True)
        h3 = _get_sync_health(conn)["institutions"][0]
        assert h3["last_error_code"] is None
        assert h3["last_error_message"] is None
        assert h3["health"]["state"] == "healthy"

    # 4. Update Mode /link/token/create omits `products` & retries without `redirect_uri` for Classic item
    lt = plaid.create_link_token(access_token_for_update="access-aaa-1")
    assert lt["mode"] == "update"
    assert lt["link_token"] == "link-update-aaa-123"
    assert len(seen_link_payloads) == 2
    assert "products" not in seen_link_payloads[0]
    assert "products" not in seen_link_payloads[1]
    assert "redirect_uri" not in seen_link_payloads[1]

    # 5. /api/plaid/link-token returns structured error JSON on missing institution
    with TestClient(app) as client:
        r_missing = client.post("/api/plaid/link-token", json={"institution_id_for_update": 99999})
        assert r_missing.status_code == 404
        assert r_missing.json()["error_code"] == "INSTITUTION_NOT_FOUND"

    # Zero paid endpoints ever called
    for paid in ("/accounts/balance/get", "/transactions/refresh", "/investments/refresh", "/transactions/enrich"):
        assert paid not in seen_paths


def test_v13610_pending_toggle_reconcile_prune_and_alerts(temp_db: str):
    """
    Covers v1.36.10:
      1. Manual is_pending toggle via PATCH /api/transactions/{id} and MCP update_transaction.
      2. Reconcile (reset_cursor=True) prunes vanished Plaid pending holds, restores CSV alias
         if originally CSV-imported, and preserves active Plaid pending + CSV-only pending rows.
      3. Notification Bell (_collect_system_alerts) surfaces urgent failing Plaid items.
      4. Monthly-cadence institutions are exempt from >48h stale rule but still flag failed updates.
    """
    from datetime import datetime, timezone

    from fastapi.testclient import TestClient

    from sol.backend.crypto import encrypt_secret
    from sol.backend.db import get_db
    from sol.backend.main import (
        _collect_system_alerts,
        _dispatch_mcp_tool,
        _get_sync_health,
        app,
        compute_plaid_item_health,
    )
    from sol.backend.providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_single_institution

    db_file = temp_db
    key_file = str(Path(temp_db).parent / ".secret_key")

    # 1. Manual is_pending toggle via REST API & MCP
    with get_db(db_file) as conn:
        acct_id = int(
            conn.execute(
                "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('BOA Checking', 'checking', 'transactions', 'daily')"
            ).lastrowid
        )
        tx_id = int(
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending)
                VALUES (?, 'plaid_pend_toggle_1', '2026-12-01', -49.39, 'HUEY S MILLINGTON', 'Huey S Millington', 1)
                """,
                (acct_id,),
            ).lastrowid
        )

    with TestClient(app) as client:
        r_clear = client.patch(f"/api/transactions/{tx_id}", json={"is_pending": 0})
        assert r_clear.status_code == 200
        with get_db(db_file) as conn:
            assert int(conn.execute("SELECT is_pending FROM transactions WHERE id = ?", (tx_id,)).fetchone()["is_pending"]) == 0

    _dispatch_mcp_tool("update_transaction", {"tx_id": tx_id, "is_pending": 1})
    with get_db(db_file) as conn:
        assert int(conn.execute("SELECT is_pending FROM transactions WHERE id = ?", (tx_id,)).fetchone()["is_pending"]) == 1
    _dispatch_mcp_tool("update_transaction", {"tx_id": tx_id, "is_pending": 0})
    with get_db(db_file) as conn:
        assert int(conn.execute("SELECT is_pending FROM transactions WHERE id = ?", (tx_id,)).fetchone()["is_pending"]) == 0

    # 2. Reconcile (reset_cursor=True) prunes vanished Plaid pending holds
    class _ReconcileProvider(SyncProvider):
        provider_name = "plaid"

        def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount(
                        external_account_id="ext_boa_chk",
                        name="BOA Checking",
                        official_name="Bank of America Checking",
                        mask="3145",
                        account_type="checking",
                        current_balance=5000.0,
                        available_balance=4950.0,
                    )
                ],
                added=[
                    NormalizedTransaction(
                        external_tx_id="plaid_still_active_pend",
                        external_account_id="ext_boa_chk",
                        tx_date="2026-12-02",
                        amount=-12.50,
                        merchant_raw="COFFEE SHOP",
                        merchant_clean="Coffee Shop",
                        is_pending=True,
                    ),
                    NormalizedTransaction(
                        external_tx_id="plaid_posted_1",
                        external_account_id="ext_boa_chk",
                        tx_date="2026-12-01",
                        amount=-40.00,
                        merchant_raw="GROCERY",
                        merchant_clean="Grocery",
                        is_pending=False,
                    ),
                ],
                next_cursor="cur_reconciled",
                status="ok",
            )

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-boa-test", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (provider, external_item_id, name, product_scope, logo_base64, encrypted_credentials, status)
                VALUES ('plaid', 'item_boa_rec', 'Bank of America', 'transactions', 'stub', ?, 'ok')
                """,
                (enc,),
            ).lastrowid
        )
        plaid_acct_id = int(
            conn.execute(
                """
                INSERT INTO accounts (institution_id, external_account_id, name, mask, account_type, tracking_mode, sync_cadence)
                VALUES (?, 'ext_boa_chk', 'BOA Checking', '3145', 'checking', 'transactions', 'daily')
                """,
                (inst_id,),
            ).lastrowid
        )
        # Vanished Plaid-only hold (should be deleted)
        vanished_id = int(
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending)
                VALUES (?, 'plaid_vanished_hold', '2026-11-30', -25.00, 'GAS HOLD', 'Gas Hold', 1)
                """,
                (plaid_acct_id,),
            ).lastrowid
        )
        # Vanished Plaid hold that was originally CSV-imported (should restore csv_ alias & set is_pending=0)
        csv_orig_id = int(
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending)
                VALUES (?, 'plaid_vanished_csv_hold', '2026-11-29', -33.00, 'DINER', 'Diner', 1)
                """,
                (plaid_acct_id,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO transaction_aliases (alias, transaction_id) VALUES ('csv_orig_diner_1', ?)",
            (csv_orig_id,),
        )
        # Active Plaid pending (should remain pending)
        active_id = int(
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending)
                VALUES (?, 'plaid_still_active_pend', '2026-12-02', -12.50, 'COFFEE SHOP', 'Coffee Shop', 1)
                """,
                (plaid_acct_id,),
            ).lastrowid
        )
        # Pure CSV pending (should NOT be touched by Plaid reconcile pruning)
        csv_only_id = int(
            conn.execute(
                """
                INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending)
                VALUES (?, 'csv_only_pend_1', '2026-11-28', -19.99, 'MANUAL CSV', 'Manual CSV', 1)
                """,
                (plaid_acct_id,),
            ).lastrowid
        )

        res = sync_single_institution(
            conn,
            inst_id,
            provider=_ReconcileProvider(),
            today=date(2026, 12, 2),
            force_write=True,
            reset_cursor=True,
        )
        assert res["status"] == "ok"
        assert res["stale_pending_pruned"] == 2
        assert conn.execute("SELECT id FROM transactions WHERE id = ?", (vanished_id,)).fetchone() is None
        csv_restored = conn.execute("SELECT external_tx_id, is_pending FROM transactions WHERE id = ?", (csv_orig_id,)).fetchone()
        assert csv_restored["external_tx_id"] == "csv_orig_diner_1"
        assert int(csv_restored["is_pending"]) == 0
        assert int(conn.execute("SELECT is_pending FROM transactions WHERE id = ?", (active_id,)).fetchone()["is_pending"]) == 1
        assert int(conn.execute("SELECT is_pending FROM transactions WHERE id = ?", (csv_only_id,)).fetchone()["is_pending"]) == 1

    # 3 & 4. Monthly-cadence >48h stale exemption + Notification Bell failing alert
    now_dt = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
    # Monthly institution with last update 10 days ago and no failure -> Healthy
    h_monthly_stale = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": "2026-11-20T00:00:00Z",
            "plaid_last_failed_at": None,
            "has_daily_account": False,
        },
        now=now_dt,
    )
    assert h_monthly_stale["state"] == "healthy"

    # Daily institution with last update 10 days ago -> Failing
    h_daily_stale = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": "2026-11-20T00:00:00Z",
            "plaid_last_failed_at": None,
            "has_daily_account": True,
        },
        now=now_dt,
    )
    assert h_daily_stale["state"] == "failing"
    assert h_daily_stale["banner_urgent"] is True

    # Monthly institution with last_failed > last_success -> still Failing
    h_monthly_fail = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": "2026-11-20T00:00:00Z",
            "plaid_last_failed_at": "2026-12-02T00:00:00Z",
            "has_daily_account": False,
        },
        now=now_dt,
    )
    assert h_monthly_fail["state"] == "failing"
    assert h_monthly_fail["banner_urgent"] is True

    with get_db(db_file) as conn:
        td_inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, status,
                    plaid_last_update_at, plaid_last_failed_at
                ) VALUES (
                    'plaid', 'item_td_monthly', 'TD Auto Finance', 'transactions', 'ok',
                    '2026-11-20T00:00:00Z', '2026-12-02T00:00:00Z'
                )
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence, sync_day)
            VALUES (?, 'ext_td_loan', 'TD Auto Loan', 'loan', 'balance_only', 'monthly', 2)
            """,
            (td_inst_id,),
        )
        # Monthly-only institution without failure (stale >48h only) -> should be Healthy and NOT alert
        somerset_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, status,
                    plaid_last_update_at, plaid_last_failed_at
                ) VALUES (
                    'plaid', 'item_monthly_ok', 'Monthly Only Bank', 'transactions', 'ok',
                    '2026-11-20T00:00:00Z', NULL
                )
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence, sync_day)
            VALUES (?, 'ext_monthly_ok', 'Monthly Savings', 'savings', 'balance_only', 'monthly', 1)
            """,
            (somerset_id,),
        )

        sync_health = _get_sync_health(conn)
        by_id = {i["id"]: i for i in sync_health["institutions"]}
        assert by_id[td_inst_id]["has_daily_account"] is False
        assert by_id[td_inst_id]["health"]["state"] == "failing"
        assert by_id[somerset_id]["has_daily_account"] is False
        assert by_id[somerset_id]["health"]["state"] == "healthy"

        alerts_res = _collect_system_alerts(conn)
        alert_ids = {a["id"] for a in alerts_res["alerts"]}
        assert f"plaid-degraded-{td_inst_id}" in alert_ids
        assert f"plaid-degraded-{somerset_id}" not in alert_ids


def test_v13611_sync_daily_only_removals_and_per_institution_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Regression test for v1.36.11 #1 & #5:
    - #1: `daily_only=True` still processes `removed_external_tx_ids` for non-daily
      `transactions`-mode accounts on a mixed Plaid item (no ghost rows left behind).
    - #5: `sync_all_institutions` isolates a raising institution so subsequent banks
      still complete and commit cleanly.
    """
    from sol.backend.crypto import encrypt_secret
    from sol.backend.providers.base import NormalizedAccount, ProviderSyncResult, SyncProvider
    from sol.backend.sync_service import sync_all_institutions, sync_single_institution

    db_file = str(tmp_path / "v13611_sync.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)

    class _MixedRemovalAndFailureProvider(SyncProvider):
        provider_name = "plaid"

        def sync_institution(self, decrypted_credential: str, sync_cursor=None, product_scope="transactions"):
            if decrypted_credential == "tok_boom":
                raise RuntimeError("Simulated bank timeout")
            return ProviderSyncResult(
                accounts=[
                    NormalizedAccount("ext_d", "Daily Checking", None, "1111", "checking", 2000.0),
                    NormalizedAccount("ext_m", "Monthly Checking", None, "2222", "checking", 5000.0),
                ],
                added=[],
                modified=[],
                removed_external_tx_ids=["plaid_ghost_on_monthly"],
                next_cursor="cur_after_remove",
                status="ok",
            )

    provider = _MixedRemovalAndFailureProvider()
    with get_db(db_file) as conn:
        i_bad = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_bad', 'Failing Bank', ?, 'ok')",
                (encrypt_secret("tok_boom", key_file),),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_bad', 'Bad Checking', 'checking', 'transactions', 'daily')",
            (i_bad,),
        )

        i_ok = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_ok', 'Good Bank', ?, 'ok')",
                (encrypt_secret("tok_ok", key_file),),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_d', 'Daily Checking', 'checking', 'transactions', 'daily')",
            (i_ok,),
        )
        a_monthly = int(
            conn.execute(
                "INSERT INTO accounts (institution_id, external_account_id, name, account_type, tracking_mode, sync_cadence) VALUES (?, 'ext_m', 'Monthly Checking', 'checking', 'transactions', 'monthly')",
                (i_ok,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending) VALUES (?, 'plaid_ghost_on_monthly', '2026-12-01', -45.0, 'GHOST HOLD', 'Ghost Hold', 1)",
            (a_monthly,),
        )
        conn.commit()

        results = sync_all_institutions(conn, provider=provider, force_write=False, daily_only=True)
        by_id = {r["institution_id"]: r for r in results}
        assert by_id[i_bad]["status"] == "error"
        assert "Simulated bank timeout" in by_id[i_bad]["error"]
        assert by_id[i_ok]["status"] == "ok"
        assert by_id[i_ok]["tx_removed"] == 1
        # Ghost row on monthly-cadence account was removed despite daily_only=True
        assert conn.execute("SELECT id FROM transactions WHERE external_tx_id = 'plaid_ghost_on_monthly'").fetchone() is None


def test_v13611_cross_month_recurring_matching_anchor_default_and_date_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Regression test for v1.36.11 #2, #13, #14:
    - #2: A paycheck due on the 1st that posts Nov 29 assigns to December (not November).
    - #13: Yearly bills without anchor_date default anchor_date on create, and legacy
      anchor-less yearly rows occur once a year rather than every month.
    - #14: Recurring start_date and end_date bound monthly occurrences and next due date.
    """
    from fastapi.testclient import TestClient
    from sol.backend.budget_service import get_bill_occurrences_in_month, get_next_occurrence_date
    from sol.backend.main import app

    db_file = str(tmp_path / "v13611_recurring.db")
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with TestClient(app) as client:
        chk = client.post("/api/accounts", json={"name": "Checking", "account_type": "checking"}).json()["id"]

        # #2: Paycheck due 1st of month
        pay_id = client.post(
            "/api/bills",
            json={
                "name": "Airline Payroll",
                "expected_amount": 5000.0,
                "due_day": 1,
                "flow_type": "income",
                "account_id": chk,
                "match_merchant_regex": "airline payroll",
            },
        ).json()["id"]

        # Nov 1 paycheck posts Nov 1; Dec 1 paycheck posts early on Nov 29!
        client.post(
            "/api/transactions",
            json={"account_id": chk, "tx_date": "2026-11-01", "amount": 5000.0, "merchant_raw": "AIRLINE PAYROLL 1"},
        )
        client.post(
            "/api/transactions",
            json={"account_id": chk, "tx_date": "2026-11-29", "amount": 5200.0, "merchant_raw": "AIRLINE PAYROLL 2"},
        )

        b_nov = client.get("/api/budget?month=2026-11").json()
        b_dec = client.get("/api/budget?month=2026-12").json()
        nov_item = next(i for i in b_nov["income_section"]["items"] if i["id"] == pay_id)
        dec_item = next(i for i in b_dec["income_section"]["items"] if i["id"] == pay_id)
        assert nov_item["is_paid"] is True
        assert nov_item["actual_paid"] == pytest.approx(5000.0)
        assert dec_item["is_paid"] is True
        assert dec_item["actual_paid"] == pytest.approx(5200.0)

        # #13: Yearly bill created without anchor_date gets a defaulted anchor_date
        yr_resp = client.post(
            "/api/bills",
            json={"name": "Annual Prime", "expected_amount": 139.0, "frequency": "yearly", "due_day": 10},
        )
        assert yr_resp.status_code == 200
        yr_id = yr_resp.json()["id"]
        with get_db(db_file) as conn:
            yr_row = dict(conn.execute("SELECT * FROM bills WHERE id = ?", (yr_id,)).fetchone())
            assert yr_row["anchor_date"] is not None

        # Legacy yearly row with anchor_date=NULL only occurs in 1 month per year (not 12!)
        legacy_yearly = {"frequency": "yearly", "interval_count": 1, "due_day": 15, "anchor_date": None, "created_at": "2026-04-01"}
        occ_months = [m for m in range(1, 13) if get_bill_occurrences_in_month(legacy_yearly, f"2026-{m:02d}")]
        assert occ_months == [4]

        # #14: start_date and end_date bound occurrences & next occurrence
        bounded_id = client.post(
            "/api/bills",
            json={
                "name": "Seasonal Pool",
                "expected_amount": 100.0,
                "due_day": 10,
                "start_date": "2026-06-01",
                "end_date": "2026-08-31",
            },
        ).json()["id"]
        with get_db(db_file) as conn:
            b_row = dict(conn.execute("SELECT * FROM bills WHERE id = ?", (bounded_id,)).fetchone())
            assert get_bill_occurrences_in_month(b_row, "2026-05") == []
            assert get_bill_occurrences_in_month(b_row, "2026-06") == ["2026-06-10"]
            assert get_bill_occurrences_in_month(b_row, "2026-09") == []
            assert get_next_occurrence_date(b_row, today=date(2026, 9, 1)) is None


def test_v13611_rules_transfer_guard_reviewed_protection_and_consolidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Regression test for v1.36.11 #3, #4, #6, #7, #11:
    - #3: Transfer Override Guard preserves linked transfers (transfer_peer_tx_id) & CC payments.
    - #4: apply_rules_to_existing does not rename/reset reviewed bill-linked transactions.
    - #6: rule_matches_tx safely handles account_id=None without TypeError.
    - #7: Single-token Tier-2 bill ('Amazon', $12) enforces tighter tolerance & ±7d unpaid window.
    - #11: consolidate_redundant_bill_rules anchors exact patterns and preserves distinct rules.
    """
    from sol.backend.rules import (
        apply_rules_to_existing,
        consolidate_redundant_bill_rules,
        evaluate_transaction_enrichment,
        rule_matches_tx,
    )

    db_file = str(tmp_path / "v13611_rules.db")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    init_db(db_file)

    # #6: account_id=None with match_account_id returns False (no TypeError)
    assert rule_matches_tx(
        {"enabled": 1, "match_account_id": 5, "match_merchant_regex": "test"},
        {"account_id": None, "amount": -10.0, "merchant_raw": "TEST"},
    ) is False

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking', 'checking')").lastrowid)
        cc = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Sapphire', 'credit')").lastrowid)
        g = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Bills', 'expense', 'fixed')").lastrowid)
        c_bills = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Bills', 'General Bills', 'fixed')", (g,)).lastrowid)
        c_other = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Bills', 'Other', 'fixed')", (g,)).lastrowid)

        # #3: Non-transfer-shaped bill matching a CC payment or linked transfer preserves is_transfer=1
        b_cc = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex) VALUES ('Sapphire Payment', 1200.0, 15, ?, ?, 'sapphire')",
            (c_bills, chk),
        ).lastrowid)
        e_cc = evaluate_transaction_enrichment(
            conn,
            {
                "account_id": chk,
                "tx_date": "2026-11-15",
                "amount": -1200.0,
                "merchant_raw": "SAPPHIRE AUTOPAY",
                "is_transfer": 1,
                "transfer_account_id": cc,
                "transfer_peer_tx_id": 999,
            },
        )
        assert e_cc["bill_id"] == b_cc
        assert e_cc["is_transfer"] == 1
        assert e_cc["transfer_account_id"] == cc

        # #4: Already-reviewed bill-linked tx is NOT renamed or stripped of transfer flags on apply_rules_to_existing
        tx_rev_bill = int(conn.execute(
            """
            INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, bill_id, is_bill, is_transfer, is_reviewed)
            VALUES (?, '2026-11-15', -1200.0, 'SAPPHIRE AUTOPAY LONG DESCRIPTION HERE', 'My Custom Reviewed Name', ?, ?, 1, 1, 1)
            """,
            (chk, c_other, b_cc),
        ).lastrowid)
        apply_rules_to_existing(conn, only_uncategorized=False)
        rev_row = dict(conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_rev_bill,)).fetchone())
        assert rev_row["merchant_clean"] == "My Custom Reviewed Name"
        assert rev_row["category_id"] == c_other
        assert rev_row["is_transfer"] == 1

        # #7: Single-token small bill ('Amazon', $12, due day 15) rejects $25 purchase on day 2
        conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id) VALUES ('Amazon', 12.0, 15, ?, ?)",
            (c_bills, cc),
        )
        e_amz_far = evaluate_transaction_enrichment(
            conn,
            {"account_id": cc, "tx_date": "2026-11-02", "amount": -25.0, "merchant_raw": "AMAZON MKTPLACE"},
        )
        assert e_amz_far["bill_id"] is None

        # #11: Exact rule anchors as ^...$; rule with distinct category is preserved
        b_exact = int(conn.execute("INSERT INTO bills (name, expected_amount, due_day, category_id) VALUES ('Hulu', 18.0, 5, ?)", (c_bills,)).lastrowid)
        r_exact = int(conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, set_bill_id, set_is_bill, enabled) VALUES (10, 'exact', 'Hulu', ?, 1, 1)",
            (b_exact,),
        ).lastrowid)
        r_distinct_cat = int(conn.execute(
            "INSERT INTO rules (priority, match_type, match_merchant_regex, set_category_id, set_bill_id, set_is_bill, enabled) VALUES (20, 'contains', 'hulu', ?, ?, 1, 1)",
            (c_other, b_exact),
        ).lastrowid)
        cons = consolidate_redundant_bill_rules(conn)
        assert r_exact in cons["deleted_rule_ids"]
        assert r_distinct_cat not in cons["deleted_rule_ids"]
        b_exact_row = conn.execute("SELECT match_merchant_regex FROM bills WHERE id = ?", (b_exact,)).fetchone()
        assert b_exact_row["match_merchant_regex"] == "^Hulu$"


def test_v13611_transfers_pending_income_discovery_and_watchdogs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Regression test for v1.36.11 #8, #9, #10, #12, #15, #16:
    - #8: auto_link_transfers skips keyword-less checking->checking links & respects reviewed categories.
    - #9: Plaid pending match rejects mismatched merchant even on unique exact cents.
    - #10: >= $250 inflow does NOT default to Other Income.
    - #12: discover_recurring_suggestions drops stale cancelled subs & detects 1st/15th semi-monthly.
    - #15: Price-hike watchdog respects bill max_amount.
    - #16: Overdue autopay skips income bills and unhealthy Plaid institutions.
    """
    from sol.backend.main import _collect_system_alerts
    from sol.backend.smart_enrichment import discover_recurring_suggestions, smart_guess_category_id
    from sol.backend.sync_service import _find_smart_pending_match
    from sol.backend.transfer_service import auto_link_transfers

    db_file = str(tmp_path / "v13611_quality.db")
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    with get_db(db_file) as conn:
        seed_default_categories(conn)
        inst_bad = int(
            conn.execute(
                "INSERT INTO institutions (provider, external_item_id, name, status, last_error_code) VALUES ('plaid', 'item_err_1', 'Broken Bank', 'needs_reauth', 'ITEM_LOGIN_REQUIRED')"
            ).lastrowid
        )
        chk1 = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking A', 'checking')").lastrowid)
        chk2 = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Checking B', 'checking')").lastrowid)
        cc = int(conn.execute("INSERT INTO accounts (name, account_type) VALUES ('Visa Card', 'credit')").lastrowid)
        chk_bad = int(conn.execute("INSERT INTO accounts (institution_id, name, account_type) VALUES (?, 'Broken Checking', 'checking')", (inst_bad,)).lastrowid)
        groc_id = int(conn.execute("SELECT id FROM categories WHERE name = 'Groceries'").fetchone()["id"])

        # #8: Checking -> Checking round-number without transfer keywords must NOT auto-link
        conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, '2026-11-20', -100.0, 'LOCAL HARDWARE STORE', 'Local Hardware')", (chk1,))
        conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, '2026-11-21', 100.0, 'REIMBURSEMENT', 'Reimbursement')", (chk2,))
        assert auto_link_transfers(conn)["linked_pairs"] == 0

        # #8: Reviewed transfer pair keeps its explicit category
        t_out = int(conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, '2026-11-22', -250.0, 'VISA AUTOPAY', 'Visa Autopay', ?, 1)", (chk1, groc_id)).lastrowid)
        t_in = int(conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id, is_reviewed) VALUES (?, '2026-11-22', 250.0, 'PAYMENT THANK YOU', 'Payment Thank You', NULL, 0)", (cc,)).lastrowid)
        assert auto_link_transfers(conn)["linked_pairs"] == 1
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (t_out,)).fetchone()["category_id"] == groc_id
        assert conn.execute("SELECT category_id FROM transactions WHERE id = ?", (t_in,)).fetchone()["category_id"] is not None

        # #9: Plaid pending match must NOT merge two unrelated merchants just because cents match
        from sol.backend.providers.base import NormalizedTransaction
        conn.execute("INSERT INTO transactions (account_id, external_tx_id, tx_date, amount, merchant_raw, merchant_clean, is_pending) VALUES (?, 'plaid_p_abc', '2026-11-25', -33.47, 'TRADER JOES #100', 'Trader Joes', 1)", (cc,))
        no_match = _find_smart_pending_match(
            conn,
            account_id=cc,
            ntx=NormalizedTransaction(
                external_tx_id="plaid_post_shell",
                external_account_id="ext_cc",
                tx_date="2026-11-26",
                amount=-33.47,
                merchant_raw="SHELL OIL 5555",
                merchant_clean="Shell",
                is_pending=False,
            ),
        )
        assert no_match is None

        # #10: >= $250 inflow does NOT auto-label as Other Income
        cat_lookup = [dict(r) for r in conn.execute("SELECT id, group_name, name, budget_bucket FROM categories").fetchall()]
        assert smart_guess_category_id(conn, "RANDOM DEPOSIT 999", "Random Deposit", 500.0, cat_lookup=cat_lookup) is None

        # #12: Stale cancelled sub skipped; semi-monthly 1st/15th paycheck detected as monthly_days=[1, 15]
        for dt in ("2026-01-10", "2026-02-10", "2026-03-10", "2026-04-10"):
            conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, ?, -19.99, 'OLD CANCELLED GYM', 'Old Cancelled Gym')", (cc, dt))
        for dt in ("2026-10-01", "2026-10-15", "2026-11-01", "2026-11-15"):
            conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, ?, 4500.0, 'ACME PAYROLL', 'Acme Payroll')", (chk1, dt))
        sugs = discover_recurring_suggestions(conn, lookback_days=400, today=date(2026, 11, 28))
        by_name = {s["name"]: s for s in sugs}
        assert "Old Cancelled Gym" not in by_name
        assert "Paycheck Direct Deposit" in by_name
        assert by_name["Paycheck Direct Deposit"]["frequency"] == "monthly"
        assert by_name["Paycheck Direct Deposit"]["monthly_days"] == [1, 15]

        # #15 & #16: Watchdog respects max_amount, skips income overdue, and skips unhealthy Plaid bank
        b_var = int(conn.execute("INSERT INTO bills (name, expected_amount, max_amount, due_day, account_id, is_autopay, is_active) VALUES ('Electric', 100.0, 200.0, 20, ?, 1, 1)", (chk1,)).lastrowid)
        conn.execute("INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, bill_id, is_bill) VALUES (?, '2026-11-20', -175.0, 'ELECTRIC CO', 'Electric', ?, 1)", (chk1, b_var))
        b_inc = int(conn.execute("INSERT INTO bills (name, expected_amount, due_day, account_id, flow_type, is_autopay, is_active) VALUES ('Side Income', 500.0, 10, ?, 'income', 1, 1)", (chk1,)).lastrowid)
        b_broken = int(conn.execute("INSERT INTO bills (name, expected_amount, due_day, account_id, is_autopay, is_active) VALUES ('Broken Bank Bill', 80.0, 10, ?, 1, 1)", (chk_bad,)).lastrowid)

        alerts = _collect_system_alerts(conn, today=date(2026, 11, 28))["alerts"]
        alert_ids = {a["id"] for a in alerts}
        assert not any(aid.startswith(f"watchdog-hike-{b_var}-") for aid in alert_ids)
        assert not any(aid.startswith(f"watchdog-overdue-{b_inc}-") for aid in alert_ids)
        assert not any(aid.startswith(f"watchdog-overdue-{b_broken}-") for aid in alert_ids)








def test_v13612_r1_r9_followup_review_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Regression tests for v1.36.12 (follow-up review R1-R9):
    - R1: New checking outflow 'CHASE CREDIT CRD AUTOPAY' matching a recurring 'Bills' item stays is_transfer=1.
    - R2/R3: Sync All exception persists error to institutions + sync_logs + plaid_last_error, and commits inside lock.
    - R4: Editing amount on a legacy yearly bill without anchor_date does NOT stamp today's month onto anchor_date.
    - R6: Bill past end_date (or before start_date) does NOT match transactions in rules.py; MCP schema exposes start_date/end_date.
    - R8: Weekly bills match consecutive weeks via Tier 3 (account + exact amount) without week 1 blocking week 2.
    - R9: $100 checking purchase + $100 credit-card refund within 5 days with no transfer keyword does NOT auto-link as a transfer.
    """
    from fastapi.testclient import TestClient

    from sol.backend import main
    from sol.backend.crypto import encrypt_secret
    from sol.backend.mcp_service import MCP_TOOLS
    from sol.backend.providers.base import NormalizedAccount, ProviderSyncResult, SyncProvider
    from sol.backend.rules import evaluate_transaction_enrichment
    from sol.backend.sync_service import sync_all_institutions
    from sol.backend.transfer_service import auto_link_transfers

    db_file = str(tmp_path / "v13612_fixes.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    # R6 (MCP schema check)
    by_name = {t["name"]: t["inputSchema"]["properties"] for t in MCP_TOOLS}
    assert "start_date" in by_name["create_recurring_bill"]
    assert "end_date" in by_name["create_recurring_bill"]
    assert "start_date" in by_name["update_recurring_bill"]
    assert "end_date" in by_name["update_recurring_bill"]

    with get_db(db_file) as conn:
        chk = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('BOA Checking', 'checking', '3145')").lastrowid)
        cc = int(conn.execute("INSERT INTO accounts (name, account_type, mask) VALUES ('Chase Sapphire', 'credit', '9012')").lastrowid)
        g_bills = int(conn.execute("INSERT INTO category_groups (name, section, budget_bucket) VALUES ('Bills', 'expense', 'fixed')").lastrowid)
        c_bill = int(conn.execute("INSERT INTO categories (group_id, group_name, name, budget_bucket) VALUES (?, 'Bills', 'Bills', 'fixed')", (g_bills,)).lastrowid)

        # R1: New Chase CC autopay matching a recurring item in 'Bills' category stays is_transfer=1 (tracked card)
        b_cc = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, flow_type) VALUES ('Chase Card Autopay', 500.0, 15, ?, ?, 'chase credit crd', 'expense')",
            (c_bill, chk),
        ).lastrowid)
        enr_cc = evaluate_transaction_enrichment(
            conn,
            {
                "account_id": chk,
                "tx_date": "2026-12-15",
                "amount": -500.0,
                "merchant_raw": "CHASE CREDIT CRD AUTOPAY",
                "is_transfer": 0,
            },
        )
        assert enr_cc["bill_id"] == b_cc
        assert enr_cc["is_transfer"] == 1
        assert enr_cc["transfer_account_id"] == cc

        # I3: CC autopay to an UNTRACKED card (e.g. Discover not in Sol) MUST NOT be hidden as a transfer
        b_untracked_cc = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, flow_type) VALUES ('Discover Card Payment', 250.0, 20, ?, ?, 'discover credit crd', 'expense')",
            (c_bill, chk),
        ).lastrowid)
        enr_untracked = evaluate_transaction_enrichment(
            conn,
            {
                "account_id": chk,
                "tx_date": "2026-12-20",
                "amount": -250.0,
                "merchant_raw": "DISCOVER CREDIT CRD AUTOPAY",
                "is_transfer": 0,
            },
        )
        assert enr_untracked["bill_id"] == b_untracked_cc
        assert enr_untracked["is_transfer"] == 0
        assert enr_untracked["transfer_account_id"] is None

        # R6: Bill past end_date does NOT match new transactions
        b_ended = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, category_id, account_id, match_merchant_regex, start_date, end_date, flow_type) VALUES ('Old Gym', 50.0, 10, ?, ?, 'old gym', '2026-01-01', '2026-06-30', 'expense')",
            (c_bill, chk),
        ).lastrowid)
        enr_in_range = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-06-10", "amount": -50.0, "merchant_raw": "OLD GYM LLC"},
        )
        enr_past_end = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-07-10", "amount": -50.0, "merchant_raw": "OLD GYM LLC"},
        )
        assert enr_in_range["bill_id"] == b_ended
        assert enr_past_end["bill_id"] is None

        # R8: Weekly bill matches consecutive weeks via Tier 3 (account + exact amount)
        b_wk = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, frequency, interval_count, anchor_date, category_id, account_id, flow_type) VALUES ('Weekly Lawn', 45.0, 1, 'weekly', 1, '2026-11-02', ?, ?, 'expense')",
            (c_bill, chk),
        ).lastrowid)
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-11-02', -45.0, 'LOCAL SVC #1', 'Local Svc', 1, ?)",
            (chk, b_wk),
        )
        enr_wk2 = evaluate_transaction_enrichment(
            conn,
            {"account_id": chk, "tx_date": "2026-11-09", "amount": -45.0, "merchant_raw": "LOCAL SVC #2"},
        )
        assert enr_wk2["bill_id"] == b_wk

        # R9: $100 checking purchase + $100 credit-card refund within 5 days does NOT auto-link
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, '2026-11-10', -100.0, 'TARGET STORE #123', 'Target')",
            (chk,),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean) VALUES (?, '2026-11-12', 100.0, 'AMAZON REFUND', 'Amazon')",
            (cc,),
        )
        assert auto_link_transfers(conn)["linked_pairs"] == 0

        # R2: sync_all_institutions persists exception onto institutions & sync_logs
        inst_bad = int(conn.execute(
            "INSERT INTO institutions (provider, external_item_id, name, encrypted_credentials, status) VALUES ('plaid', 'item_bad', 'Flaky Bank', ?, 'ok')",
            (encrypt_secret("tok_bad", key_file),),
        ).lastrowid)
        conn.execute(
            "INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence) VALUES (?, 'ext_bad', 'Flaky Checking', 'checking', 'daily')",
            (inst_bad,),
        )
        conn.commit()

        class _BoomProvider(SyncProvider):
            provider_name = "plaid"

            def sync_institution(self, decrypted_credential, sync_cursor=None, product_scope="transactions"):
                raise RuntimeError("Plaid 503 upstream timeout")

        sres = sync_all_institutions(conn, provider=_BoomProvider(), daily_only=True)
        assert len(sres) == 1 and sres[0]["status"] == "error"
        inst_row = conn.execute("SELECT status, last_error FROM institutions WHERE id = ?", (inst_bad,)).fetchone()
        assert inst_row["status"] == "error"
        assert "503" in (inst_row["last_error"] or "")
        log_row = conn.execute("SELECT status, message FROM sync_logs WHERE institution_id = ? ORDER BY id DESC LIMIT 1", (inst_bad,)).fetchone()
        assert log_row is not None and log_row["status"] == "error"

    # R4: Editing amount on a legacy yearly bill without anchor_date keeps anchor_date NULL
    with get_db(db_file) as conn:
        yr_id = int(conn.execute(
            "INSERT INTO bills (name, expected_amount, due_day, frequency, interval_count, anchor_date, created_at) VALUES ('Annual Domain', 15.0, 10, 'yearly', 1, NULL, '2026-03-10 00:00:00')"
        ).lastrowid)

    with TestClient(main.app) as client:
        r_upd = client.patch(f"/api/bills/{yr_id}", json={"expected_amount": 18.0})
        assert r_upd.status_code == 200
        with get_db(db_file) as conn:
            row = conn.execute("SELECT expected_amount, anchor_date FROM bills WHERE id = ?", (yr_id,)).fetchone()
            assert row["expected_amount"] == pytest.approx(18.0)
            assert row["anchor_date"] is None


def test_v13615_plaid_alert_tiers_grace_window_and_no_duplicates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """
    Regression tests for v1.36.13-v1.36.15 Plaid health & bell alerts (N1, B2, C1, C2, D2, D3):
    - Real login error (ITEM_LOGIN_REQUIRED / needs_reauth) -> red action_required + red non-dismissible bell alert.
    - Transient Plaid outage (INSTITUTION_DOWN) or transient status='error' with recent success (<24h) ->
      amber Failing on bank card, NO bell alert yet (24h grace window).
    - Same transient error after >24h -> amber Failing + single non-dismissible amber warning in bell (no duplicate).
    - Global plaid_last_error (link/API errors) stays independent and dismissible.
    """
    from datetime import datetime, timedelta, timezone

    from sol.backend.main import _collect_system_alerts, compute_plaid_item_health

    db_file = str(tmp_path / "v13615_alerts.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    now = datetime.now(timezone.utc)
    recent_ok = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_ok = (now - timedelta(hours=26)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Unit checks on compute_plaid_item_health
    h_reauth = compute_plaid_item_health(
        {"status": "needs_reauth", "last_error_code": "ITEM_LOGIN_REQUIRED", "plaid_last_update_at": recent_ok},
        now=now,
    )
    assert h_reauth["state"] == "action_required" and h_reauth["banner_urgent"] is True

    h_down_recent = compute_plaid_item_health(
        {"status": "error", "last_error_code": "INSTITUTION_DOWN", "last_error_message": "Bank maintenance", "plaid_last_update_at": recent_ok},
        now=now,
    )
    assert h_down_recent["state"] == "failing" and h_down_recent["banner_urgent"] is False

    h_down_stale = compute_plaid_item_health(
        {"status": "error", "last_error_code": "INSTITUTION_DOWN", "last_error_message": "Bank maintenance", "plaid_last_update_at": stale_ok},
        now=now,
    )
    assert h_down_stale["state"] == "failing" and h_down_stale["banner_urgent"] is True

    with get_db(db_file) as conn:
        # 1. Re-login bank (red, non-dismissible)
        i_reauth = int(conn.execute(
            "INSERT INTO institutions (provider, external_item_id, name, status, last_error_code, plaid_last_update_at) VALUES ('plaid', 'item_r', 'Chase', 'needs_reauth', 'ITEM_LOGIN_REQUIRED', ?)",
            (recent_ok,),
        ).lastrowid)
        # 2. Recent transient blip (<24h) -> amber card only, quiet in bell
        i_blip = int(conn.execute(
            "INSERT INTO institutions (provider, external_item_id, name, status, last_error, last_error_code, plaid_last_update_at) VALUES ('plaid', 'item_b', 'Ally', 'error', 'Temporary timeout', 'INSTITUTION_DOWN', ?)",
            (recent_ok,),
        ).lastrowid)
        # 3. Persistent transient outage (>24h) -> single amber non-dismissible warning in bell
        i_outage = int(conn.execute(
            "INSERT INTO institutions (provider, external_item_id, name, status, last_error, last_error_code, plaid_last_update_at) VALUES ('plaid', 'item_o', 'Citi', 'error', 'Rate limited', 'RATE_LIMIT_EXCEEDED', ?)",
            (stale_ok,),
        ).lastrowid)
        # Independent API/link error in plaid_last_error -> red dismissible alert
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('plaid_last_error', 'Link token failed') ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )

        alerts = _collect_system_alerts(conn)["alerts"]
        by_id = {a["id"]: a for a in alerts}

        assert by_id[f"plaid-inst-{i_reauth}"]["severity"] == "error"
        assert by_id[f"plaid-inst-{i_reauth}"]["dismissible"] is False

        assert f"plaid-inst-{i_blip}" not in by_id

        assert by_id[f"plaid-inst-{i_outage}"]["severity"] == "warning"
        assert by_id[f"plaid-inst-{i_outage}"]["dismissible"] is False
        assert "plaid-sync-error" not in by_id

        assert by_id["plaid-api-error"]["severity"] == "error"
        assert by_id["plaid-api-error"]["dismissible"] is True


def test_v13626_granular_plaid_failure_modes_and_institution_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """
    Comprehensive test for v1.36.26 granular Plaid failure modes and $0 institution status enrichment:
    - Unit checks for every compute_plaid_item_health mode & action_hint/needs_reconnect flags
    - End-to-end /item/get extraction (institution_id, update_type, error_type, error_code_reason, suggested_action)
    - Conditional free /institutions/get_by_id (include_status=true) only when failing/errored/stale, auto-clearing on recovery
    - Zero paid endpoints ever called
    - _collect_system_alerts preserves alert IDs and enriches titles/details
    """
    from datetime import datetime, timedelta, timezone

    from sol.backend.main import _collect_system_alerts, _get_sync_health, compute_plaid_item_health

    db_file = str(tmp_path / "v13626_modes.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    now = datetime(2026, 12, 11, 17, 0, 0, tzinfo=timezone.utc)
    recent_ok = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent_fail = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_26h = (now - timedelta(hours=26)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale_52h = (now - timedelta(hours=52)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. Unit checks for all granular modes
    h_oauth_revoked = compute_plaid_item_health(
        {
            "status": "needs_reauth",
            "last_error_code": "ITEM_LOGIN_REQUIRED",
            "last_error_reason": "OAUTH_USER_REVOKED",
            "plaid_last_update_at": recent_ok,
        },
        now=now,
    )
    assert h_oauth_revoked["state"] == "action_required"
    assert h_oauth_revoked["mode"] == "auth_required"
    assert h_oauth_revoked["label"] == "Auth Required"
    assert h_oauth_revoked["needs_reconnect"] is True
    assert "revoked" in h_oauth_revoked["reason"].lower()

    h_bad_creds = compute_plaid_item_health(
        {"status": "needs_reauth", "last_error_code": "INVALID_CREDENTIALS", "plaid_last_update_at": recent_ok},
        now=now,
    )
    assert h_bad_creds["mode"] == "auth_required" and h_bad_creds["needs_reconnect"] is True

    for code in ("ITEM_LOCKED", "PASSWORD_RESET_REQUIRED", "USER_SETUP_REQUIRED"):
        h_bank_act = compute_plaid_item_health({"status": "needs_reauth", "last_error_code": code}, now=now)
        assert h_bank_act["state"] == "action_required"
        assert h_bank_act["mode"] == "bank_action_required"
        assert h_bank_act["label"] == "Bank Action Needed"
        assert h_bank_act["needs_reconnect"] is True

    for code in ("ACCESS_NOT_GRANTED", "NO_ACCOUNTS", "USER_PERMISSION_REVOKED"):
        h_perm = compute_plaid_item_health({"status": "needs_reauth", "last_error_code": code}, now=now)
        assert h_perm["state"] == "action_required"
        assert h_perm["mode"] == "permissions_required"
        assert h_perm["label"] == "Permissions Needed"
        assert h_perm["needs_reconnect"] is True

    h_consent_err = compute_plaid_item_health(
        {
            "status": "needs_reauth",
            "last_error_code": "ITEM_LOGIN_REQUIRED",
            "last_error_reason": "OAUTH_CONSENT_EXPIRED",
        },
        now=now,
    )
    assert h_consent_err["mode"] == "consent_expiring"
    assert h_consent_err["label"] == "Consent Expired"
    assert h_consent_err["needs_reconnect"] is True

    h_consent_soon = compute_plaid_item_health(
        {"status": "ok", "consent_expiration_time": (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")},
        now=now,
    )
    assert h_consent_soon["mode"] == "consent_expiring" and h_consent_soon["state"] == "action_required"

    for code in ("MFA_NOT_SUPPORTED", "INSTITUTION_NO_LONGER_SUPPORTED"):
        h_unsup = compute_plaid_item_health({"status": "error", "last_error_code": code}, now=now)
        assert h_unsup["state"] == "action_required"
        assert h_unsup["mode"] == "unsupported"
        assert h_unsup["label"] == "Unsupported"
        assert h_unsup["needs_reconnect"] is False

    # manual_2fa: healthy when recently synced, failing/manual_2fa when newer failure or >24h stale
    h_manual_2fa_ok = compute_plaid_item_health(
        {"status": "ok", "plaid_update_type": "user_present_required", "plaid_last_update_at": recent_ok},
        now=now,
    )
    assert h_manual_2fa_ok["state"] == "healthy"

    h_manual_2fa_fail = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_update_type": "user_present_required",
            "plaid_last_update_at": recent_ok,
            "plaid_last_failed_at": recent_fail,
        },
        now=now,
    )
    assert h_manual_2fa_fail["state"] == "failing"
    assert h_manual_2fa_fail["mode"] == "manual_2fa"
    assert h_manual_2fa_fail["label"] == "Manual 2FA"
    assert h_manual_2fa_fail["needs_reconnect"] is True
    assert h_manual_2fa_fail["banner_urgent"] is False

    h_manual_2fa_stale = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_update_type": "user_present_required",
            "plaid_last_update_at": stale_26h,
        },
        now=now,
    )
    assert h_manual_2fa_stale["mode"] == "manual_2fa" and h_manual_2fa_stale["banner_urgent"] is True

    # bank_outage via INSTITUTION_DOWN and via institution_status incident/DEGRADED/DELAYED/STOPPED
    h_outage_code = compute_plaid_item_health(
        {"status": "error", "last_error_code": "INSTITUTION_DOWN", "plaid_last_update_at": recent_ok},
        now=now,
    )
    assert h_outage_code["mode"] == "bank_outage" and h_outage_code["needs_reconnect"] is False

    h_incident = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": recent_ok,
            "plaid_last_failed_at": recent_fail,
            "plaid_institution_status_json": json.dumps(
                {
                    "product_status": "DEGRADED",
                    "error_plaid": 0.05,
                    "error_institution": 0.65,
                    "active_incident": {"title": "Schwab maintenance window", "status": "INVESTIGATING"},
                }
            ),
        },
        now=now,
    )
    assert h_incident["mode"] == "bank_outage"
    assert "Schwab maintenance window" in h_incident["reason"]
    assert h_incident["needs_reconnect"] is False

    h_delayed = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": recent_ok,
            "plaid_last_failed_at": recent_fail,
            "plaid_institution_status_json": json.dumps({"product_status": "HEALTHY", "refresh_interval": "DELAYED"}),
        },
        now=now,
    )
    assert h_delayed["mode"] == "bank_outage" and h_delayed["label"] == "Update Delayed"

    h_stopped = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": recent_ok,
            "plaid_last_failed_at": recent_fail,
            "plaid_institution_status_json": json.dumps({"product_status": "HEALTHY", "refresh_interval": "STOPPED"}),
        },
        now=now,
    )
    assert h_stopped["mode"] == "bank_outage" and h_stopped["label"] == "Bank Outage"

    # plaid_issue via RATE_LIMIT_EXCEEDED and via error_plaid > error_institution
    h_rate_limit = compute_plaid_item_health(
        {"status": "error", "last_error_code": "RATE_LIMIT_EXCEEDED", "plaid_last_update_at": stale_26h},
        now=now,
    )
    assert h_rate_limit["mode"] == "plaid_issue" and h_rate_limit["label"] == "Plaid Issue"
    assert h_rate_limit["banner_urgent"] is True

    h_plaid_fault = compute_plaid_item_health(
        {
            "status": "ok",
            "plaid_last_update_at": recent_ok,
            "plaid_last_failed_at": recent_fail,
            "plaid_institution_status_json": json.dumps(
                {"product_status": "DEGRADED", "success": 0.4, "error_plaid": 0.55, "error_institution": 0.05}
            ),
        },
        now=now,
    )
    assert h_plaid_fault["mode"] == "plaid_issue" and h_plaid_fault["label"] == "Plaid Issue"

    # retry_pending respects 24h grace window
    h_retry_recent = compute_plaid_item_health(
        {"status": "ok", "plaid_last_update_at": recent_ok, "plaid_last_failed_at": recent_fail},
        now=now,
    )
    assert h_retry_recent["mode"] == "retry_pending"
    assert h_retry_recent["label"] == "Retry Pending"
    assert h_retry_recent["needs_reconnect"] is False
    assert h_retry_recent["banner_urgent"] is False

    h_retry_old = compute_plaid_item_health(
        {"status": "ok", "plaid_last_update_at": stale_26h, "plaid_last_failed_at": recent_fail},
        now=now,
    )
    assert h_retry_old["mode"] == "retry_pending" and h_retry_old["banner_urgent"] is True

    # stale (>48h without failure)
    h_stale = compute_plaid_item_health({"status": "ok", "plaid_last_update_at": stale_52h}, now=now)
    assert h_stale["mode"] == "stale" and h_stale["label"] == "Stale (>48h)"

    # 2. End-to-end sync flow with /item/get + conditional /institutions/get_by_id include_status
    live_now = datetime.now(timezone.utc)
    live_stale_ok = (live_now - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    live_recent_fail = (live_now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    live_recent_ok = (live_now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    live_today = live_now.date()

    phase = {"step": "incident"}
    seen_paths: List[str] = []
    seen_inst_reqs: List[Dict[str, Any]] = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen_paths.append(path)
        body = json.loads(request.content.decode("utf-8"))

        if path == "/investments/holdings/get":
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "account_id": "schwab_401k_1",
                            "name": "Schwab 401k",
                            "mask": "9012",
                            "type": "investment",
                            "subtype": "401k",
                            "balances": {"current": 42000.0},
                        }
                    ],
                    "holdings": [],
                    "securities": [],
                },
            )
        if path == "/transactions/sync":
            if phase["step"] == "bank_locked":
                return httpx.Response(
                    400,
                    json={
                        "error_type": "ITEM_ERROR",
                        "error_code": "ITEM_LOCKED",
                        "error_code_reason": None,
                        "error_message": "the account is locked",
                        "display_message": "Account locked at bank",
                        "suggested_action": "Unlock on bank website then reconnect",
                    },
                )
            return httpx.Response(
                200,
                json={"added": [], "modified": [], "removed": [], "accounts": [], "next_cursor": "c_ok", "has_more": False},
            )
        if path == "/accounts/get":
            return httpx.Response(200, json={"accounts": []})
        if path == "/item/get":
            if phase["step"] == "incident":
                return httpx.Response(
                    200,
                    json={
                        "item": {
                            "item_id": "item_schwab_1",
                            "institution_id": "ins_schwab_rpc",
                            "update_type": "background",
                            "error": None,
                            "consent_expiration_time": None,
                        },
                        "status": {
                            "investments": {
                                "last_successful_update": live_stale_ok,
                                "last_failed_update": live_recent_fail,
                            }
                        },
                    },
                )
            if phase["step"] == "recovered":
                return httpx.Response(
                    200,
                    json={
                        "item": {
                            "item_id": "item_schwab_1",
                            "institution_id": "ins_schwab_rpc",
                            "update_type": "background",
                            "error": None,
                            "consent_expiration_time": None,
                        },
                        "status": {
                            "investments": {
                                "last_successful_update": live_recent_ok,
                                "last_failed_update": live_recent_fail,
                            }
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "item": {
                        "item_id": "item_oauth_1",
                        "institution_id": "ins_chase_test",
                        "update_type": "user_present_required",
                        "error": {
                            "error_type": "OAUTH_ERROR",
                            "error_code": "ITEM_LOGIN_REQUIRED",
                            "error_code_reason": "OAUTH_USER_REVOKED",
                            "error_message": "oauth token revoked",
                            "display_message": "You revoked OAuth access",
                            "suggested_action": "Reconnect via Plaid Link",
                        },
                        "consent_expiration_time": None,
                    },
                    "status": {
                        "transactions": {
                            "last_successful_update": live_stale_ok,
                            "last_failed_update": live_recent_fail,
                        }
                    },
                },
            )
        if path == "/institutions/get_by_id":
            seen_inst_reqs.append(body)
            return httpx.Response(
                200,
                json={
                    "institution": {
                        "institution_id": body.get("institution_id"),
                        "oauth": False,
                        "connection_availability": "SUPPORTED",
                        "status": {
                            "investments_updates": {
                                "status": "DEGRADED",
                                "last_status_change": live_recent_fail,
                                "breakdown": {
                                    "success": 0.45,
                                    "error_plaid": 0.05,
                                    "error_institution": 0.50,
                                    "refresh_interval": "NORMAL",
                                },
                            },
                            "health_incidents": [
                                {
                                    "title": "Schwab Retirement Center connectivity degraded",
                                    "start_date": live_stale_ok,
                                    "end_date": None,
                                    "incident_updates": [
                                        {
                                            "status": "INVESTIGATING",
                                            "description": "Investigating timeouts",
                                            "updated_date": live_recent_fail,
                                        }
                                    ],
                                }
                            ],
                        },
                    }
                },
            )
        return httpx.Response(404, json={"error_message": f"Unexpected {path}"})

    mock_client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    settings = Settings(
        database_path=db_file,
        secret_key_path=key_file,
        plaid_client_id="cid_test",
        plaid_secret="csec_test",
        plaid_env="production",
    )
    plaid = PlaidProvider(settings=settings, http_client=mock_client)

    with get_db(db_file) as conn:
        enc = encrypt_secret("access-schwab-1", key_file)
        inst_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, logo_base64, encrypted_credentials, status
                ) VALUES ('plaid', 'item_schwab_1', 'Charles Schwab - Retirement Plan Center', 'investments', 'stub', ?, 'ok')
                """,
                (enc,),
            ).lastrowid
        )

        # A. Failing background update triggers 1 free /institutions/get_by_id include_status call
        sync_single_institution(conn, inst_id, provider=plaid, today=live_today, force_write=True)
        assert len(seen_inst_reqs) == 1
        assert seen_inst_reqs[0]["options"] == {"include_status": True}

        sh1 = _get_sync_health(conn)["institutions"][0]
        assert sh1["plaid_institution_id"] == "ins_schwab_rpc"
        assert sh1["plaid_update_type"] == "background"
        assert sh1["plaid_institution_status"]["product_status"] == "DEGRADED"
        assert sh1["plaid_institution_status"]["active_incident"]["title"] == "Schwab Retirement Center connectivity degraded"
        assert sh1["health"]["state"] == "failing"
        assert sh1["health"]["mode"] == "bank_outage"
        assert sh1["health"]["label"] == "Bank Outage"
        assert "Schwab Retirement Center connectivity degraded" in sh1["health"]["reason"]

        alerts_inc = _collect_system_alerts(conn)["alerts"]
        by_id_inc = {a["id"]: a for a in alerts_inc}
        assert f"plaid-degraded-{inst_id}" in by_id_inc
        assert "Bank Outage" in by_id_inc[f"plaid-degraded-{inst_id}"]["title"]
        assert "Schwab Retirement Center connectivity degraded" in by_id_inc[f"plaid-degraded-{inst_id}"]["detail"]

        # B. Recovery auto-clears plaid_institution_status_json & skips /institutions/get_by_id
        phase["step"] = "recovered"
        sync_single_institution(conn, inst_id, provider=plaid, today=live_today, force_write=True)
        assert len(seen_inst_reqs) == 1  # No extra /institutions/get_by_id call on healthy sync!
        sh2 = _get_sync_health(conn)["institutions"][0]
        assert sh2["plaid_institution_status"] is None
        assert sh2["health"]["state"] == "healthy"
        assert sh2["health"]["mode"] == "healthy"

        # C. Item error details (error_type, error_code_reason, suggested_action) from /item/get & PlaidApiError
        enc2 = encrypt_secret("access-oauth-1", key_file)
        inst2_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, logo_base64, encrypted_credentials, status
                ) VALUES ('plaid', 'item_oauth_1', 'Chase', 'transactions', 'stub', ?, 'ok')
                """,
                (enc2,),
            ).lastrowid
        )
        phase["step"] = "oauth_revoked"
        sync_single_institution(conn, inst2_id, provider=plaid, today=live_today, force_write=True)
        sh_oauth = {i["id"]: i for i in _get_sync_health(conn)["institutions"]}[inst2_id]
        assert sh_oauth["plaid_update_type"] == "user_present_required"
        assert sh_oauth["last_error_type"] == "OAUTH_ERROR"
        assert sh_oauth["last_error_reason"] == "OAUTH_USER_REVOKED"
        assert sh_oauth["last_suggested_action"] == "Reconnect via Plaid Link"
        assert sh_oauth["health"]["mode"] == "auth_required"

        alerts_oauth = {a["id"]: a for a in _collect_system_alerts(conn)["alerts"]}
        assert f"plaid-inst-{inst2_id}" in alerts_oauth
        assert "Auth Required" in alerts_oauth[f"plaid-inst-{inst2_id}"]["title"]
        assert "Reconnect via Plaid Link" in alerts_oauth[f"plaid-inst-{inst2_id}"]["detail"]

        # D. PlaidApiError during /transactions/sync persists suggested_action & bank_action_required
        phase["step"] = "bank_locked"
        sync_single_institution(conn, inst2_id, provider=plaid, today=live_today, force_write=True)
        sh_locked = {i["id"]: i for i in _get_sync_health(conn)["institutions"]}[inst2_id]
        assert sh_locked["last_error_code"] == "ITEM_LOCKED"
        assert sh_locked["last_suggested_action"] == "Unlock on bank website then reconnect"
        assert sh_locked["health"]["mode"] == "bank_action_required"
        assert sh_locked["health"]["label"] == "Bank Action Needed"

    # Zero paid endpoints ever called
    for paid in ("/accounts/balance/get", "/transactions/refresh", "/investments/refresh", "/transactions/enrich"):
        assert paid not in seen_paths


def test_plaid_v13631_outage_threshold_and_market_day_stale(tmp_path, monkeypatch):
    """
    v1.36.31:
    - Brokerage (`investments`) stale checks count US Eastern weekday hours (>72h), avoiding weekend false alarms.
    - Mildly degraded institution feeds (`DEGRADED` with >=75% success, no active incident) do not mask
      prolonged item failures as `Bank Outage` -> `Reconnect Suggested` after >48h (transactions) / >72 weekday h (investments).
    - `_collect_system_alerts` selects `product_scope` and skips weekend brokerage false alarms.
    """
    from datetime import datetime, timedelta, timezone

    import sol.backend.main as main_mod
    from sol.backend.main import _collect_system_alerts, compute_plaid_item_health
    from sol.backend.providers.plaid_provider import (
        _should_fetch_institution_status,
        elapsed_weekday_seconds,
        is_plaid_update_stale,
    )

    db_file = str(tmp_path / "v13631_health.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    monkeypatch.setenv("SYNC_ENABLED", "false")
    init_db(db_file)

    # 1. elapsed_weekday_seconds & is_plaid_update_stale
    # Fri Dec 11 8:19 PM EST (2026-12-12T01:19:21Z) -> Sun Dec 13 11:15 PM EST (2026-12-14T04:15:00Z)
    fri_evening_ok = datetime(2026, 12, 12, 1, 19, 21, tzinfo=timezone.utc)
    sun_night_now = datetime(2026, 12, 14, 4, 15, 0, tzinfo=timezone.utc)
    wk_secs_weekend = elapsed_weekday_seconds(fri_evening_ok, sun_night_now)
    assert 3.5 * 3600 < wk_secs_weekend < 4.0 * 3600
    assert is_plaid_update_stale(fri_evening_ok, sun_night_now, "investments") is False
    assert is_plaid_update_stale(fri_evening_ok, sun_night_now, "transactions") is True

    # Fri Dec 11 5:00 PM EST (22:00Z) -> Tue Dec 15 11:00 PM EST (2026-12-16T04:00:00Z) = 54 weekday hours
    fri_5pm_ok = datetime(2026, 12, 11, 22, 0, 0, tzinfo=timezone.utc)
    tue_11pm_now = datetime(2026, 12, 16, 4, 0, 0, tzinfo=timezone.utc)
    assert round(elapsed_weekday_seconds(fri_5pm_ok, tue_11pm_now) / 3600, 1) == 54.0
    assert is_plaid_update_stale(fri_5pm_ok, tue_11pm_now, "investments") is False

    # Wed Dec 9 2:00 PM EST (19:00Z) -> Mon Dec 14 4:00 PM EST (21:00Z) = 74 weekday hours -> stale for investments
    wed_2pm_ok = datetime(2026, 12, 9, 19, 0, 0, tzinfo=timezone.utc)
    mon_4pm_now = datetime(2026, 12, 14, 21, 0, 0, tzinfo=timezone.utc)
    assert round(elapsed_weekday_seconds(wed_2pm_ok, mon_4pm_now) / 3600, 1) == 74.0
    assert is_plaid_update_stale(wed_2pm_ok, mon_4pm_now, "investments") is True

    # 2. compute_plaid_item_health for investments
    h_inv_weekend = compute_plaid_item_health(
        {
            "status": "ok",
            "product_scope": "investments",
            "plaid_last_update_at": "2026-12-12T01:19:21Z",
            "has_daily_account": True,
        },
        now=sun_night_now,
    )
    assert h_inv_weekend["state"] == "healthy"

    h_inv_stale = compute_plaid_item_health(
        {
            "status": "ok",
            "product_scope": "investments",
            "plaid_last_update_at": "2026-12-09T19:00:00Z",
            "has_daily_account": True,
        },
        now=mon_4pm_now,
    )
    assert h_inv_stale["state"] == "failing"
    assert h_inv_stale["mode"] == "stale"
    assert h_inv_stale["label"] == "Stale (>3 market days)"
    assert h_inv_stale["banner_urgent"] is True

    # 3. _collect_system_alerts DB integration (Sunday night: investments healthy, transactions stale alerts)
    class _FrozenSunDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return sun_night_now if tz is not None else sun_night_now.replace(tzinfo=None)

    monkeypatch.setattr(main_mod, "datetime", _FrozenSunDT)
    with get_db(db_file) as conn:
        fid_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, status, plaid_last_update_at
                ) VALUES ('plaid', 'item_fid_wknd', 'Fidelity', 'investments', 'ok', '2026-12-12T01:19:21Z')
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence)
            VALUES (?, 'fid_acct_1', 'Fidelity Brokerage', 'investment', 'daily')
            """,
            (fid_id,),
        )
        tx_bank_id = int(
            conn.execute(
                """
                INSERT INTO institutions (
                    provider, external_item_id, name, product_scope, status, plaid_last_update_at
                ) VALUES ('plaid', 'item_chk_stale', 'Old Bank', 'transactions', 'ok', '2026-12-12T00:00:00Z')
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO accounts (institution_id, external_account_id, name, account_type, sync_cadence)
            VALUES (?, 'chk_acct_1', 'Old Checking', 'checking', 'daily')
            """,
            (tx_bank_id,),
        )

        alerts_by_id = {a["id"]: a for a in _collect_system_alerts(conn)["alerts"]}
        assert f"plaid-inst-{fid_id}" not in alerts_by_id
        assert f"plaid-degraded-{fid_id}" not in alerts_by_id
        assert f"plaid-degraded-{tx_bank_id}" in alerts_by_id
        assert "Stale (>48h)" in alerts_by_id[f"plaid-degraded-{tx_bank_id}"]["title"]
    monkeypatch.undo()

    # 4. AAA Visa / Comenity scenario: DEGRADED at 90% success, NORMAL refresh, no active_incident
    comenity_status = json.dumps(
        {
            "product_status": "DEGRADED",
            "success": 0.90,
            "error_plaid": 0.02,
            "error_institution": 0.08,
            "refresh_interval": "NORMAL",
            "active_incident": None,
        }
    )
    ref_now = datetime(2026, 12, 14, 4, 15, 0, tzinfo=timezone.utc)
    upd_59h_ago = (ref_now - timedelta(hours=59)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fail_23h_ago = (ref_now - timedelta(hours=23)).strftime("%Y-%m-%dT%H:%M:%SZ")
    upd_26h_ago = (ref_now - timedelta(hours=26)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fail_2h_ago = (ref_now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

    h_aaa_prolonged = compute_plaid_item_health(
        {
            "status": "ok",
            "product_scope": "transactions",
            "plaid_last_update_at": upd_59h_ago,
            "plaid_last_failed_at": fail_23h_ago,
            "plaid_institution_status_json": comenity_status,
            "has_daily_account": True,
        },
        now=ref_now,
    )
    assert h_aaa_prolonged["state"] == "failing"
    assert h_aaa_prolonged["mode"] == "reconnect_suggested"
    assert h_aaa_prolonged["label"] == "Reconnect Suggested"
    assert h_aaa_prolonged["needs_reconnect"] is True
    assert h_aaa_prolonged["banner_urgent"] is True
    assert "90%" in h_aaa_prolonged["reason"]

    h_aaa_recent = compute_plaid_item_health(
        {
            "status": "ok",
            "product_scope": "transactions",
            "plaid_last_update_at": upd_26h_ago,
            "plaid_last_failed_at": fail_2h_ago,
            "plaid_institution_status_json": comenity_status,
            "has_daily_account": True,
        },
        now=ref_now,
    )
    assert h_aaa_recent["mode"] == "retry_pending"
    assert h_aaa_recent["needs_reconnect"] is False
    assert h_aaa_recent["banner_urgent"] is True

    h_aaa_monthly = compute_plaid_item_health(
        {
            "status": "ok",
            "product_scope": "transactions",
            "plaid_last_update_at": upd_59h_ago,
            "plaid_last_failed_at": fail_23h_ago,
            "plaid_institution_status_json": comenity_status,
            "has_daily_account": False,
        },
        now=ref_now,
    )
    assert h_aaa_monthly["mode"] == "retry_pending"
    assert h_aaa_monthly["needs_reconnect"] is False

    # Real outages (<75% DEGRADED, DOWN, or active_incident) still trigger bank_outage
    for bad_payload in (
        {"product_status": "DEGRADED", "success": 0.60, "error_plaid": 0.05, "error_institution": 0.35},
        {"product_status": "DOWN", "success": 0.10, "error_plaid": 0.0, "error_institution": 0.90},
        {
            "product_status": "DEGRADED",
            "success": 0.90,
            "active_incident": {"title": "Comenity outage", "status": "INVESTIGATING"},
        },
    ):
        h_real_outage = compute_plaid_item_health(
            {
                "status": "ok",
                "product_scope": "transactions",
                "plaid_last_update_at": upd_59h_ago,
                "plaid_last_failed_at": fail_23h_ago,
                "plaid_institution_status_json": json.dumps(bad_payload),
                "has_daily_account": True,
            },
            now=ref_now,
        )
        assert h_real_outage["mode"] == "bank_outage"
        assert h_real_outage["needs_reconnect"] is False

    # 5. _should_fetch_institution_status honors investments market-day window
    assert (
        _should_fetch_institution_status(
            {"plaid_last_update_at": "2026-12-12T01:19:21Z"},
            now=sun_night_now,
            product_scope="investments",
        )
        is False
    )
    assert (
        _should_fetch_institution_status(
            {"plaid_last_update_at": "2026-12-09T19:00:00Z"},
            now=mon_4pm_now,
            product_scope="investments",
        )
        is True
    )


