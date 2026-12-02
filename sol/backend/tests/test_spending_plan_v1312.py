from pathlib import Path

import pytest

from sol.backend.budget_service import get_monthly_budget_view, upsert_monthly_budget
from sol.backend.db import get_db, init_db


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    db_file = str(tmp_path / "test_budget_v1312.db")
    key_file = str(tmp_path / ".secret_key")
    monkeypatch.setenv("DATABASE_PATH", db_file)
    monkeypatch.setenv("SECRET_KEY_PATH", key_file)
    init_db(db_file)
    return db_file


def test_spending_plan_actual_recurring_income_non_recurring_spend_and_cashflow(temp_db: str):
    """v1.31.2: Verify effective_recurring_income, total_non_recurring_spent, and actual cash flow."""
    with get_db(temp_db) as conn:
        acct_id = conn.execute(
            "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('Checking', 'checking', 'transactions', 'manual')"
        ).lastrowid
        grp_id = conn.execute(
            "INSERT INTO category_groups (name, section, budget_mode, budget_bucket, include_in_budget) VALUES ('Living', 'expense', 'subcategory', 'flex', 1)"
        ).lastrowid
        cat_planned = conn.execute(
            "INSERT INTO categories (group_id, group_name, name, budget_bucket, include_in_budget) VALUES (?, 'Living', 'Groceries', 'flex', 1)",
            (grp_id,),
        ).lastrowid
        cat_hidden = conn.execute(
            "INSERT INTO categories (group_id, group_name, name, budget_bucket, include_in_budget) VALUES (?, 'Living', 'Misc Hidden', 'flex', 0)",
            (grp_id,),
        ).lastrowid

        inc_bill_id = conn.execute(
            """
            INSERT INTO bills (name, flow_type, expected_amount, due_day, frequency, interval_count, monthly_days, is_active)
            VALUES ('Paycheck', 'income', 5100.0, 1, 'monthly', 1, '[1, 16]', 1)
            """
        ).lastrowid
        exp_bill_id = conn.execute(
            """
            INSERT INTO bills (name, flow_type, expected_amount, due_day, frequency, interval_count, is_active)
            VALUES ('Mortgage', 'expense', 2000.0, 1, 'monthly', 1, 1)
            """
        ).lastrowid

        upsert_monthly_budget(conn, "2026-11", "category", 7000.0, category_id=cat_planned)

        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-11-01', 5699.32, 'PAYROLL 1', 'Payroll', 1, ?)",
            (acct_id, inc_bill_id),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-11-16', 7759.28, 'PAYROLL 2', 'Payroll', 1, ?)",
            (acct_id, inc_bill_id),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-11-01', -2000.00, 'MORTGAGE', 'Mortgage', 1, ?)",
            (acct_id, exp_bill_id),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-10', -6766.00, 'WHOLE FOODS', 'Whole Foods', ?)",
            (acct_id, cat_planned),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, category_id) VALUES (?, '2026-11-12', -395.92, 'MISC SHOP', 'Misc Shop', ?)",
            (acct_id, cat_hidden),
        )

        plan = get_monthly_budget_view(conn, "2026-11")
        wf = plan["waterfall"]
        assert wf["planned_recurring_income"] == 10200.0
        assert wf["actual_recurring_income"] == 13458.6
        assert wf["effective_recurring_income"] == 13458.6
        assert plan["income_section"]["effective_total"] == 13458.6
        assert wf["total_category_spent"] == 6766.0
        assert wf["other_unplanned_spent"] == 395.92
        assert wf["total_non_recurring_spent"] == 7161.92
        assert wf["total_all_spent"] == 9161.92
        assert wf["net_cash_flow_actual"] == round(13458.6 - 9161.92, 2)


def test_spending_plan_partial_month_actual_plus_remaining_expected(temp_db: str):
    """v1.36.3: 1 of 2 paychecks received above estimate ($5,830.05 + $5,100 = $10,930.05) and variable paid bill."""
    with get_db(temp_db) as conn:
        acct_id = conn.execute(
            "INSERT INTO accounts (name, account_type, tracking_mode, sync_cadence) VALUES ('Checking', 'checking', 'transactions', 'manual')"
        ).lastrowid
        inc_bill_id = conn.execute(
            """
            INSERT INTO bills (name, flow_type, expected_amount, due_day, frequency, interval_count, monthly_days, is_active)
            VALUES ('United Paycheck', 'income', 5100.0, 1, 'monthly', 1, '[1, 16]', 1)
            """
        ).lastrowid
        util_bill_id = conn.execute(
            """
            INSERT INTO bills (name, flow_type, expected_amount, due_day, frequency, interval_count, is_active)
            VALUES ('PSEG', 'expense', 185.0, 1, 'monthly', 1, 1)
            """
        ).lastrowid
        conn.execute(
            """
            INSERT INTO bills (name, flow_type, expected_amount, due_day, frequency, interval_count, is_active)
            VALUES ('Optimum', 'expense', 70.0, 8, 'monthly', 1, 1)
            """
        )

        # Dec 1 paycheck arrives higher than $5,100; Dec 16 paycheck still upcoming
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-12-01', 5830.05, 'UNITED AIRLINES', 'United Paycheck', 1, ?)",
            (acct_id, inc_bill_id),
        )
        # PSEG arrives at $210 instead of $185; Optimum ($70) still upcoming
        conn.execute(
            "INSERT INTO transactions (account_id, tx_date, amount, merchant_raw, merchant_clean, is_bill, bill_id) VALUES (?, '2026-12-01', -210.00, 'PSEG', 'PSEG', 1, ?)",
            (acct_id, util_bill_id),
        )

        plan = get_monthly_budget_view(conn, "2026-12")
        wf = plan["waterfall"]
        assert wf["actual_recurring_income"] == pytest.approx(5830.05)
        assert wf["remaining_recurring_income"] == pytest.approx(5100.00)
        assert wf["effective_recurring_income"] == pytest.approx(10930.05)
        assert wf["income_basis"] == pytest.approx(10930.05)
        assert wf["actual_bills_paid"] == pytest.approx(210.00)
        assert wf["remaining_unpaid_bills"] == pytest.approx(70.00)
        assert wf["effective_bills_total"] == pytest.approx(280.00)
