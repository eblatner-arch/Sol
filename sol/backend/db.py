import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Generator, Optional

from .config import resolve_database_path


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS institutions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,              -- 'plaid' | 'manual'
    external_item_id TEXT UNIQUE,
    plaid_institution_id TEXT,           -- e.g. 'ins_3' for duplicate-link guard
    product_scope TEXT DEFAULT 'transactions', -- 'transactions' | 'investments'
    name TEXT NOT NULL,
    logo_base64 TEXT,                    -- Cached 152x152 PNG logo from Plaid /institutions metadata
    primary_color TEXT,                  -- Official hex brand color from Plaid /institutions metadata
    encrypted_credentials TEXT,          -- Fernet-encrypted Plaid access_token
    sync_cursor TEXT,                    -- Plaid /transactions/sync cursor
    status TEXT DEFAULT 'ok',            -- 'ok' | 'needs_reauth' | 'error'
    last_error TEXT,
    last_error_code TEXT,
    last_error_message TEXT,
    last_synced_at TEXT,
    plaid_last_update_at TEXT,
    plaid_last_failed_at TEXT,
    consent_expiration_time TEXT,
    plaid_update_type TEXT,
    last_error_type TEXT,
    last_error_reason TEXT,
    last_suggested_action TEXT,
    plaid_institution_status_json TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    institution_id INTEGER REFERENCES institutions(id) ON DELETE SET NULL,
    external_account_id TEXT UNIQUE,
    name TEXT NOT NULL,
    official_name TEXT,
    mask TEXT,
    account_type TEXT NOT NULL,          -- 'checking' | 'savings' | 'credit' | 'investment' | 'loan' | 'asset'
    tracking_mode TEXT DEFAULT 'transactions', -- 'transactions' | 'balance_only'
    sync_cadence TEXT DEFAULT 'daily',   -- 'daily' | 'weekly' | 'monthly' | 'manual'
    sync_day INTEGER DEFAULT 1,          -- Day of month (1-28) when sync_cadence = 'monthly'
    sync_start_date TEXT,                -- Optional 'YYYY-MM-DD' cutoff; Plaid skips older transactions
    last_written_month TEXT,             -- 'YYYY-MM' for catch-up logic if sync_day fails
    last_written_date TEXT,              -- 'YYYY-MM-DD' for weekly 7-day cadence tracking
    balance_updated_at TEXT,             -- UTC ISO timestamp when latest balance was written
    owner TEXT DEFAULT 'Joint',
    is_hidden INTEGER DEFAULT 0,
    is_closed INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT,                      -- Optional 'YYYY-MM-DD' date the account was closed
    pre_close_state TEXT,                -- JSON snapshot of prior sync_cadence & same-day balance for clean reopen
    sort_order INTEGER NOT NULL DEFAULT 0,
    zillow_zpid TEXT,                    -- Optional Zillow ZPID for automated weekly Zestimate sync
    zillow_url TEXT,                     -- Optional Zillow property URL
    property_meta TEXT,                  -- Optional JSON metadata (address, specs, rent_zestimate, last_sold_price)
    display_group TEXT,                  -- Optional override for Home/Picker group label
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS account_balances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    balance_date TEXT NOT NULL,          -- 'YYYY-MM-DD'
    current_balance REAL NOT NULL,       -- Positive for assets, negative for liabilities/credit owed
    available_balance REAL,
    credit_limit REAL,
    source TEXT DEFAULT 'sync',          -- 'sync' | 'manual' | 'csv'
    balance_updated_at TEXT,             -- UTC ISO timestamp when this balance snapshot was written
    UNIQUE(account_id, balance_date)
);

CREATE TABLE IF NOT EXISTS category_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    icon TEXT,
    section TEXT NOT NULL DEFAULT 'expense',      -- 'expense' | 'income' | 'transfer' | 'ignored'
    budget_mode TEXT NOT NULL DEFAULT 'subcategory', -- 'group' | 'subcategory'
    budget_bucket TEXT NOT NULL DEFAULT 'flex',   -- 'flex' | 'fixed' | 'income' | 'transfer' | 'ignored'
    include_in_budget INTEGER NOT NULL DEFAULT 1, -- 1 = shown in Spending Plan, 0 = Reports/Ledger only
    sort_order INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER REFERENCES category_groups(id) ON DELETE CASCADE,
    group_name TEXT NOT NULL,            -- e.g. 'Food', 'Entertainment'
    name TEXT NOT NULL,
    icon TEXT,
    budget_bucket TEXT DEFAULT 'flex',   -- 'fixed' | 'flex' | 'income' | 'transfer' | 'ignored'
    include_in_budget INTEGER NOT NULL DEFAULT 1, -- 1 = shown in Spending Plan, 0 = Reports/Ledger only
    sort_order INTEGER DEFAULT 0,
    UNIQUE(group_name, name)
);

CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    expected_amount REAL NOT NULL,       -- Positive planned amount per occurrence
    due_day INTEGER DEFAULT 1,           -- 1..31
    frequency TEXT NOT NULL DEFAULT 'monthly', -- 'weekly' | 'monthly' | 'yearly' | 'custom_dates'
    interval_count INTEGER NOT NULL DEFAULT 1, -- e.g. every 1 week, every 2 weeks, every 3 months
    anchor_date TEXT,                    -- Optional 'YYYY-MM-DD' start/reference due date
    start_date TEXT,                     -- Optional 'YYYY-MM-DD' inclusive start date
    end_date TEXT,                       -- Optional 'YYYY-MM-DD' inclusive end date (loan payoff / cancelled sub)
    custom_dates TEXT DEFAULT '[]',      -- JSON list of 'YYYY-MM-DD' dates when frequency='custom_dates'
    monthly_days TEXT DEFAULT '[]',      -- JSON list of day-of-month ints 1..31 when frequency='monthly'
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    transfer_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    match_merchant_regex TEXT,
    is_autopay INTEGER DEFAULT 1,
    is_subscription INTEGER DEFAULT 0,   -- 0 = Bill, 1 = Subscription
    flow_type TEXT NOT NULL DEFAULT 'expense', -- 'expense' | 'income'
    min_amount REAL,
    max_amount REAL,
    exclude_merchant_contains TEXT,
    auto_mark_reviewed INTEGER DEFAULT 0,
    custom_dates_repeat TEXT NOT NULL DEFAULT 'none',
    exclude_from_budget INTEGER DEFAULT 0,
    exclude_from_reports INTEGER DEFAULT 0,
    include_transfer_in_budget INTEGER DEFAULT 0,
    include_transfer_in_reports INTEGER DEFAULT 0,
    is_active INTEGER DEFAULT 1,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS bill_skips (
    bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
    month TEXT NOT NULL,                 -- 'YYYY-MM'
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (bill_id, month)
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    external_tx_id TEXT UNIQUE,          -- Provider transaction ID or deterministic CSV hash
    pending_external_tx_id TEXT,
    tx_date TEXT NOT NULL,               -- 'YYYY-MM-DD'
    amount REAL NOT NULL,                -- Outflow negative, inflow positive
    merchant_raw TEXT,
    merchant_clean TEXT,
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    is_bill INTEGER DEFAULT 0,           -- 1 = Bill/Sub (top of budget, excluded from category budget below, included in Reports!)
    bill_id INTEGER REFERENCES bills(id) ON DELETE SET NULL,
    is_pending INTEGER DEFAULT 0,
    is_reviewed INTEGER DEFAULT 0,       -- 0 = Needs Review, 1 = Reviewed (Monarch/Simplifi swipe workflow)
    is_transfer INTEGER DEFAULT 0,       -- Excluded from spending & income totals unless explicitly opted in
    transfer_peer_tx_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    transfer_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    transfer_unlinked INTEGER DEFAULT 0, -- 1 = User manually unlinked; never auto-relink!
    is_hidden INTEGER DEFAULT 0,         -- Excluded from both budget & reports
    exclude_from_budget INTEGER DEFAULT 0,  -- Hide from Spending Plan / Budget only
    exclude_from_reports INTEGER DEFAULT 0, -- Hide from Cash Flow & Reports only
    include_transfer_in_budget INTEGER DEFAULT 0,  -- Opt a transfer into Spending Plan / Budget
    include_transfer_in_reports INTEGER DEFAULT 0, -- Opt a transfer into Cash Flow & Reports
    is_split_parent INTEGER DEFAULT 0,   -- 1 when split into child rows (keeps external_tx_id for dedup!)
    split_parent_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
    tags TEXT DEFAULT '',
    notes TEXT,
    merchant_logo_url TEXT,
    merchant_website TEXT,
    counterparty_name TEXT,
    payment_channel TEXT,
    raw_payload TEXT,                    -- Original JSON/CSV row for safe re-parsing
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS transaction_aliases (
    alias TEXT PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_tx_aliases_tx_id ON transaction_aliases(transaction_id);

CREATE TABLE IF NOT EXISTS deleted_external_tx_ids (
    external_tx_id TEXT PRIMARY KEY,
    account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
    dismissed_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_deleted_ext_acct ON deleted_external_tx_ids(account_id);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    priority INTEGER NOT NULL DEFAULT 100,
    match_type TEXT NOT NULL DEFAULT 'regex', -- 'contains' | 'exact' | 'regex'
    match_merchant_regex TEXT,
    exclude_merchant_contains TEXT,
    direction TEXT NOT NULL DEFAULT 'any', -- 'any' | 'expense' | 'income'
    match_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    min_amount REAL,
    max_amount REAL,
    set_merchant TEXT,
    set_category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    set_transfer_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    set_is_bill INTEGER,
    set_bill_id INTEGER REFERENCES bills(id) ON DELETE SET NULL,
    set_is_transfer INTEGER,
    set_is_hidden INTEGER,
    set_exclude_from_budget INTEGER,
    set_exclude_from_reports INTEGER,
    set_is_reviewed INTEGER,
    set_tags TEXT,
    enabled INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS monthly_budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    month TEXT NOT NULL,                 -- 'YYYY-MM'
    scope_type TEXT NOT NULL,            -- 'category' | 'group' | 'bucket' | 'income' | 'bill'
    category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    group_id INTEGER REFERENCES category_groups(id) ON DELETE CASCADE,
    bill_id INTEGER REFERENCES bills(id) ON DELETE CASCADE,
    bucket_name TEXT,                    -- e.g. 'flex' | 'income'
    planned_amount REAL NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_monthly_budgets_uniq
ON monthly_budgets(
    month,
    scope_type,
    COALESCE(category_id, 0),
    COALESCE(group_id, 0),
    COALESCE(bill_id, 0),
    COALESCE(bucket_name, '')
);

CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(tx_date DESC);
CREATE INDEX IF NOT EXISTS idx_transactions_account ON transactions(account_id);
CREATE INDEX IF NOT EXISTS idx_transactions_category ON transactions(category_id);
CREATE INDEX IF NOT EXISTS idx_transactions_split_parent ON transactions(split_parent_id);
CREATE INDEX IF NOT EXISTS idx_account_balances_date ON account_balances(balance_date DESC);

CREATE TABLE IF NOT EXISTS sync_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    institution_id INTEGER REFERENCES institutions(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    tx_added INTEGER DEFAULT 0,
    tx_modified INTEGER DEFAULT 0,
    tx_removed INTEGER DEFAULT 0,
    balances_written INTEGER DEFAULT 0,
    message TEXT
);

CREATE TABLE IF NOT EXISTS investment_holdings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    security_id TEXT NOT NULL,
    ticker_symbol TEXT,
    security_name TEXT NOT NULL,
    security_type TEXT,
    quantity REAL NOT NULL DEFAULT 0,
    institution_price REAL,
    institution_value REAL NOT NULL DEFAULT 0,
    cost_basis REAL,
    iso_currency_code TEXT DEFAULT 'USD',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(account_id, security_id)
);

CREATE INDEX IF NOT EXISTS idx_investment_holdings_account ON investment_holdings(account_id);
"""


DEFAULT_CATEGORY_TREE = [
    {
        "name": "Income",
        "icon": "💰",
        "section": "income",
        "budget_mode": "group",
        "budget_bucket": "income",
        "sort_order": 1,
        "subcategories": [
            ("Paycheck & Salary", "income", "💵"),
            ("Bonus & Commission", "income", "🎉"),
            ("Interest & Dividends", "income", "📈"),
            ("Other Income", "income", "💸"),
        ],
    },
    {
        "name": "Housing",
        "icon": "🏠",
        "section": "expense",
        "budget_mode": "subcategory",
        "budget_bucket": "fixed",
        "sort_order": 10,
        "subcategories": [
            ("Mortgage & Rent", "fixed", "🏡"),
            ("Utilities (Electric, Water, Gas)", "fixed", "⚡"),
            ("Internet & Phone", "fixed", "🌐"),
            ("Home Maintenance & Supplies", "flex", "🧰"),
        ],
    },
    {
        "name": "Food",
        "icon": "🍽️",
        "section": "expense",
        "budget_mode": "group",
        "budget_bucket": "flex",
        "sort_order": 20,
        "subcategories": [
            ("Groceries", "flex", "🛒"),
            ("Restaurants", "flex", "🍝"),
            ("Coffee & Cafes", "flex", "☕"),
        ],
    },
    {
        "name": "Auto & Transport",
        "icon": "🚗",
        "section": "expense",
        "budget_mode": "subcategory",
        "budget_bucket": "flex",
        "sort_order": 30,
        "subcategories": [
            ("Gas & EV Charging", "flex", "⛽"),
            ("Auto Insurance", "fixed", "🛡️"),
            ("Auto Payment & Service", "fixed", "🔧"),
            ("Parking, Tolls & Transit", "flex", "🅿️"),
        ],
    },
    {
        "name": "Entertainment",
        "icon": "🎬",
        "section": "expense",
        "budget_mode": "group",
        "budget_bucket": "flex",
        "sort_order": 40,
        "subcategories": [
            ("Movies, Concerts & Events", "flex", "🎟️"),
            ("Streaming & Subscriptions", "flex", "📺"),
            ("Hobbies & Games", "flex", "🎮"),
        ],
    },
    {
        "name": "Shopping & Household",
        "icon": "🛍️",
        "section": "expense",
        "budget_mode": "group",
        "budget_bucket": "flex",
        "sort_order": 50,
        "subcategories": [
            ("Household Essentials", "flex", "🧴"),
            ("Clothing & Gear", "flex", "👕"),
            ("Electronics & Home Goods", "flex", "💻"),
            ("Gifts & Giving", "flex", "🎁"),
        ],
    },
    {
        "name": "Health & Wellness",
        "icon": "💪",
        "section": "expense",
        "budget_mode": "subcategory",
        "budget_bucket": "flex",
        "sort_order": 60,
        "subcategories": [
            ("Medical, Dental & Pharmacy", "flex", "🩺"),
            ("Fitness & Gym", "fixed", "🧗"),
            ("Personal Care", "flex", "✨"),
        ],
    },
    {
        "name": "Travel & Lifestyle",
        "icon": "✈️",
        "section": "expense",
        "budget_mode": "group",
        "budget_bucket": "flex",
        "sort_order": 70,
        "subcategories": [
            ("Flights & Lodging", "flex", "🛫"),
            ("Vacation Dining & Activities", "flex", "🏖️"),
            ("Pets & Family", "flex", "🐾"),
        ],
    },
    {
        "name": "Transfers & Ignored",
        "icon": "⇄",
        "section": "transfer",
        "budget_mode": "group",
        "budget_bucket": "transfer",
        "sort_order": 90,
        "subcategories": [
            ("Credit Card Payment", "transfer", "💳"),
            ("Account Transfer", "transfer", "⇄"),
            ("Reimbursable / Ignored", "ignored", "🙈"),
        ],
    },
]


def connect_db(db_path: Optional[str] = None) -> sqlite3.Connection:
    resolved = db_path or resolve_database_path()
    Path(resolved).resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(resolved, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


@contextmanager
def get_db(db_path: Optional[str] = None) -> Generator[sqlite3.Connection, None, None]:
    conn = connect_db(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def seed_default_categories(conn: sqlite3.Connection, include_in_budget: int = 1) -> Dict[str, int]:
    """
    Explicitly seeds starter household Category Groups & Subcategories (used by Demo Seed
    or when the user clicks 'Load Starter Categories' in Settings -> Categories).
    """
    groups_created = 0
    cats_created = 0
    for grp_def in DEFAULT_CATEGORY_TREE:
        existing_grp = conn.execute(
            "SELECT id FROM category_groups WHERE lower(name) = lower(?)",
            (grp_def["name"],),
        ).fetchone()
        grp_in_budget = include_in_budget if grp_def["section"] == "expense" else 0
        if existing_grp:
            group_id = int(existing_grp["id"])
        else:
            cur = conn.execute(
                """
                INSERT INTO category_groups (name, icon, section, budget_mode, budget_bucket, include_in_budget, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grp_def["name"],
                    grp_def["icon"],
                    grp_def["section"],
                    grp_def["budget_mode"],
                    grp_def["budget_bucket"],
                    grp_in_budget,
                    grp_def["sort_order"],
                ),
            )
            group_id = int(cur.lastrowid)
            groups_created += 1

        for sub_idx, (sub_name, sub_bucket, sub_icon) in enumerate(grp_def["subcategories"]):
            existing_cat = conn.execute(
                "SELECT id FROM categories WHERE group_id = ? AND lower(name) = lower(?)",
                (group_id, sub_name),
            ).fetchone()
            if not existing_cat:
                cat_in_budget = include_in_budget if sub_bucket in ("flex", "fixed") else 0
                conn.execute(
                    """
                    INSERT INTO categories (group_id, group_name, name, icon, budget_bucket, include_in_budget, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        group_id,
                        grp_def["name"],
                        sub_name,
                        sub_icon,
                        sub_bucket,
                        cat_in_budget,
                        (sub_idx + 1) * 10,
                    ),
                )
                cats_created += 1

    return {"groups_created": groups_created, "categories_created": cats_created}


def delete_all_categories(conn: sqlite3.Connection) -> Dict[str, int]:
    """
    Safely removes all categories & category groups while preserving transactions, bills,
    and rules (unlinking their category_id to NULL) so the user can pull clean categories
    directly from a Monarch / Simplifi CSV or build their own from scratch.
    """
    cat_count = conn.execute("SELECT COUNT(*) AS cnt FROM categories").fetchone()["cnt"]
    grp_count = conn.execute("SELECT COUNT(*) AS cnt FROM category_groups").fetchone()["cnt"]

    conn.execute("UPDATE transactions SET category_id = NULL WHERE category_id IS NOT NULL")
    conn.execute("UPDATE bills SET category_id = NULL WHERE category_id IS NOT NULL")
    conn.execute("UPDATE rules SET set_category_id = NULL WHERE set_category_id IS NOT NULL")
    conn.execute("DELETE FROM monthly_budgets WHERE scope_type IN ('category', 'group')")
    conn.execute("DELETE FROM categories")
    conn.execute("DELETE FROM category_groups")

    return {"deleted_categories": int(cat_count), "deleted_groups": int(grp_count)}


def init_db(db_path: Optional[str] = None) -> None:
    """
    Initializes SQLite WAL tables and forward-compatible column migrations.
    Starts with ZERO pre-seeded categories on fresh installs so CSV imports from
    Monarch Money / Quicken Simplifi can populate the user's exact category list cleanly.
    """
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)

        # Forward-compatible column migrations
        _ensure_column(conn, "institutions", "plaid_institution_id", "TEXT")
        _ensure_column(conn, "institutions", "product_scope", "TEXT DEFAULT 'transactions'")
        _ensure_column(conn, "institutions", "logo_base64", "TEXT")
        _ensure_column(conn, "institutions", "primary_color", "TEXT")
        _ensure_column(conn, "institutions", "plaid_last_update_at", "TEXT")
        _ensure_column(conn, "institutions", "plaid_last_failed_at", "TEXT")
        _ensure_column(conn, "institutions", "consent_expiration_time", "TEXT")
        _ensure_column(conn, "institutions", "last_error_code", "TEXT")
        _ensure_column(conn, "institutions", "last_error_message", "TEXT")
        _ensure_column(conn, "institutions", "plaid_update_type", "TEXT")
        _ensure_column(conn, "institutions", "last_error_type", "TEXT")
        _ensure_column(conn, "institutions", "last_error_reason", "TEXT")
        _ensure_column(conn, "institutions", "last_suggested_action", "TEXT")
        _ensure_column(conn, "institutions", "plaid_institution_status_json", "TEXT")
        _ensure_column(conn, "accounts", "official_name", "TEXT")
        _ensure_column(conn, "accounts", "mask", "TEXT")
        _ensure_column(conn, "accounts", "owner", "TEXT DEFAULT 'Joint'")
        _ensure_column(conn, "accounts", "sync_start_date", "TEXT")
        _ensure_column(conn, "accounts", "is_closed", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "accounts", "closed_at", "TEXT")
        _ensure_column(conn, "accounts", "pre_close_state", "TEXT")
        _ensure_column(conn, "accounts", "sort_order", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "accounts", "zillow_zpid", "TEXT")
        _ensure_column(conn, "accounts", "zillow_url", "TEXT")
        _ensure_column(conn, "accounts", "property_meta", "TEXT")
        _ensure_column(conn, "accounts", "display_group", "TEXT")
        _ensure_column(conn, "accounts", "last_written_date", "TEXT")
        _ensure_column(conn, "accounts", "balance_updated_at", "TEXT")
        _ensure_column(conn, "account_balances", "balance_updated_at", "TEXT")
        _ensure_column(conn, "category_groups", "icon", "TEXT")
        _ensure_column(conn, "category_groups", "include_in_budget", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "categories", "group_id", "INTEGER REFERENCES category_groups(id) ON DELETE CASCADE")
        _ensure_column(conn, "categories", "icon", "TEXT")
        _ensure_column(conn, "categories", "include_in_budget", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "bills", "frequency", "TEXT NOT NULL DEFAULT 'monthly'")
        _ensure_column(conn, "bills", "interval_count", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "bills", "anchor_date", "TEXT")
        _ensure_column(conn, "bills", "start_date", "TEXT")
        _ensure_column(conn, "bills", "end_date", "TEXT")
        _ensure_column(conn, "bills", "custom_dates", "TEXT DEFAULT '[]'")
        _ensure_column(conn, "bills", "exclude_from_budget", "INTEGER DEFAULT 0")
        _ensure_column(conn, "bills", "exclude_from_reports", "INTEGER DEFAULT 0")
        _ensure_column(conn, "bills", "include_transfer_in_budget", "INTEGER DEFAULT 0")
        _ensure_column(conn, "bills", "include_transfer_in_reports", "INTEGER DEFAULT 0")
        _ensure_column(conn, "bills", "transfer_account_id", "INTEGER REFERENCES accounts(id) ON DELETE SET NULL")
        _ensure_column(conn, "bills", "flow_type", "TEXT NOT NULL DEFAULT 'expense'")
        _ensure_column(conn, "bills", "monthly_days", "TEXT DEFAULT '[]'")
        _ensure_column(conn, "bills", "min_amount", "REAL")
        _ensure_column(conn, "bills", "max_amount", "REAL")
        _ensure_column(conn, "bills", "exclude_merchant_contains", "TEXT")
        _ensure_column(conn, "bills", "auto_mark_reviewed", "INTEGER DEFAULT 0")
        _ensure_column(conn, "bills", "custom_dates_repeat", "TEXT NOT NULL DEFAULT 'none'")
        _ensure_column(conn, "transactions", "pending_external_tx_id", "TEXT")
        _ensure_column(conn, "transactions", "is_bill", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "bill_id", "INTEGER REFERENCES bills(id) ON DELETE SET NULL")
        _ensure_column(conn, "transactions", "is_reviewed", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "transfer_peer_tx_id", "INTEGER REFERENCES transactions(id) ON DELETE SET NULL")
        _ensure_column(conn, "transactions", "transfer_account_id", "INTEGER REFERENCES accounts(id) ON DELETE SET NULL")
        _ensure_column(conn, "rules", "match_type", "TEXT NOT NULL DEFAULT 'regex'")
        _ensure_column(conn, "rules", "exclude_merchant_contains", "TEXT")
        _ensure_column(conn, "transactions", "transfer_unlinked", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "exclude_from_budget", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "exclude_from_reports", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "include_transfer_in_budget", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "include_transfer_in_reports", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "is_split_parent", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "split_parent_id", "INTEGER REFERENCES transactions(id) ON DELETE CASCADE")
        _ensure_column(conn, "transactions", "tags", "TEXT DEFAULT ''")
        _ensure_column(conn, "transactions", "merchant_logo_url", "TEXT")
        _ensure_column(conn, "transactions", "merchant_website", "TEXT")
        _ensure_column(conn, "transactions", "counterparty_name", "TEXT")
        _ensure_column(conn, "transactions", "payment_channel", "TEXT")
        _ensure_column(conn, "rules", "set_is_bill", "INTEGER")
        _ensure_column(conn, "rules", "set_bill_id", "INTEGER REFERENCES bills(id) ON DELETE SET NULL")
        _ensure_column(conn, "rules", "set_tags", "TEXT")
        _ensure_column(conn, "rules", "set_exclude_from_budget", "INTEGER")
        _ensure_column(conn, "rules", "set_exclude_from_reports", "INTEGER")
        _ensure_column(conn, "rules", "set_is_reviewed", "INTEGER")
        _ensure_column(conn, "rules", "direction", "TEXT NOT NULL DEFAULT 'any'")
        _ensure_column(conn, "rules", "set_transfer_account_id", "INTEGER REFERENCES accounts(id) ON DELETE SET NULL")
        _ensure_column(conn, "monthly_budgets", "group_id", "INTEGER REFERENCES category_groups(id) ON DELETE CASCADE")
        _ensure_column(conn, "monthly_budgets", "bill_id", "INTEGER REFERENCES bills(id) ON DELETE CASCADE")

        # One-time migration: switch existing Zillow properties from monthly -> weekly (~4 calls/mo)
        migrated = conn.execute(
            "SELECT 1 FROM app_settings WHERE key = 'zillow_weekly_default_v1'"
        ).fetchone()
        if not migrated:
            conn.execute(
                """
                UPDATE accounts
                SET sync_cadence = 'weekly'
                WHERE zillow_zpid IS NOT NULL
                  AND TRIM(zillow_zpid) != ''
                  AND COALESCE(is_closed, 0) = 0
                  AND sync_cadence = 'monthly'
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('zillow_weekly_default_v1', '1')"
            )
