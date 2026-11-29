import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional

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
    encrypted_credentials TEXT,          -- Fernet-encrypted Plaid access_token
    sync_cursor TEXT,                    -- Plaid /transactions/sync cursor
    status TEXT DEFAULT 'ok',            -- 'ok' | 'needs_reauth' | 'error'
    last_error TEXT,
    last_synced_at TEXT,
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
    sync_cadence TEXT DEFAULT 'daily',   -- 'daily' | 'monthly' | 'manual'
    sync_day INTEGER DEFAULT 1,          -- Day of month (1-28) when sync_cadence = 'monthly'
    last_written_month TEXT,             -- 'YYYY-MM' for catch-up logic if sync_day fails
    owner TEXT DEFAULT 'Joint',
    is_hidden INTEGER DEFAULT 0,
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
    UNIQUE(account_id, balance_date)
);

CREATE TABLE IF NOT EXISTS category_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    icon TEXT,
    section TEXT NOT NULL DEFAULT 'expense',      -- 'expense' | 'income' | 'transfer' | 'ignored'
    budget_mode TEXT NOT NULL DEFAULT 'subcategory', -- 'group' | 'subcategory'
    budget_bucket TEXT NOT NULL DEFAULT 'flex',   -- 'flex' | 'fixed' | 'income' | 'transfer' | 'ignored'
    sort_order INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER REFERENCES category_groups(id) ON DELETE CASCADE,
    group_name TEXT NOT NULL,            -- e.g. 'Food', 'Entertainment'
    name TEXT NOT NULL,
    icon TEXT,
    budget_bucket TEXT DEFAULT 'flex',   -- 'fixed' | 'flex' | 'income' | 'transfer' | 'ignored'
    sort_order INTEGER DEFAULT 0,
    UNIQUE(group_name, name)
);

CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    expected_amount REAL NOT NULL,       -- Positive monthly planned bill/sub amount
    due_day INTEGER DEFAULT 1,           -- 1..31
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    match_merchant_regex TEXT,
    is_autopay INTEGER DEFAULT 1,
    is_subscription INTEGER DEFAULT 0,   -- 0 = Fixed Bill, 1 = Recurring Subscription
    is_active INTEGER DEFAULT 1,
    sort_order INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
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
    is_transfer INTEGER DEFAULT 0,       -- Excluded from spending & income totals
    transfer_peer_tx_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    transfer_unlinked INTEGER DEFAULT 0, -- 1 = User manually unlinked; never auto-relink!
    is_hidden INTEGER DEFAULT 0,         -- Excluded from both budget & reports
    exclude_from_budget INTEGER DEFAULT 0,  -- Hide from Spending Plan / Budget only
    exclude_from_reports INTEGER DEFAULT 0, -- Hide from Cash Flow & Reports only
    is_split_parent INTEGER DEFAULT 0,   -- 1 when split into child rows (keeps external_tx_id for dedup!)
    split_parent_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
    tags TEXT DEFAULT '',
    notes TEXT,
    raw_payload TEXT,                    -- Original JSON/CSV row for safe re-parsing
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    priority INTEGER NOT NULL DEFAULT 100,
    match_merchant_regex TEXT,
    match_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    min_amount REAL,
    max_amount REAL,
    set_merchant TEXT,
    set_category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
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


def init_db(db_path: Optional[str] = None) -> None:
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)

        # Forward-compatible column migrations
        _ensure_column(conn, "institutions", "plaid_institution_id", "TEXT")
        _ensure_column(conn, "institutions", "product_scope", "TEXT DEFAULT 'transactions'")
        _ensure_column(conn, "accounts", "official_name", "TEXT")
        _ensure_column(conn, "accounts", "mask", "TEXT")
        _ensure_column(conn, "accounts", "owner", "TEXT DEFAULT 'Joint'")
        _ensure_column(conn, "category_groups", "icon", "TEXT")
        _ensure_column(conn, "categories", "group_id", "INTEGER REFERENCES category_groups(id) ON DELETE CASCADE")
        _ensure_column(conn, "categories", "icon", "TEXT")
        _ensure_column(conn, "transactions", "pending_external_tx_id", "TEXT")
        _ensure_column(conn, "transactions", "is_bill", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "bill_id", "INTEGER REFERENCES bills(id) ON DELETE SET NULL")
        _ensure_column(conn, "transactions", "is_reviewed", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "transfer_peer_tx_id", "INTEGER REFERENCES transactions(id) ON DELETE SET NULL")
        _ensure_column(conn, "transactions", "transfer_unlinked", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "exclude_from_budget", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "exclude_from_reports", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "is_split_parent", "INTEGER DEFAULT 0")
        _ensure_column(conn, "transactions", "split_parent_id", "INTEGER REFERENCES transactions(id) ON DELETE CASCADE")
        _ensure_column(conn, "transactions", "tags", "TEXT DEFAULT ''")
        _ensure_column(conn, "rules", "set_is_bill", "INTEGER")
        _ensure_column(conn, "rules", "set_bill_id", "INTEGER REFERENCES bills(id) ON DELETE SET NULL")
        _ensure_column(conn, "rules", "set_tags", "TEXT")
        _ensure_column(conn, "rules", "set_exclude_from_budget", "INTEGER")
        _ensure_column(conn, "rules", "set_exclude_from_reports", "INTEGER")
        _ensure_column(conn, "rules", "set_is_reviewed", "INTEGER")
        _ensure_column(conn, "monthly_budgets", "group_id", "INTEGER REFERENCES category_groups(id) ON DELETE CASCADE")
        _ensure_column(conn, "monthly_budgets", "bill_id", "INTEGER REFERENCES bills(id) ON DELETE CASCADE")

        # Seed default household Category Groups & Subcategories on fresh DB
        existing_count = conn.execute("SELECT COUNT(*) AS cnt FROM category_groups").fetchone()["cnt"]
        if existing_count == 0:
            for grp_def in DEFAULT_CATEGORY_TREE:
                cur = conn.execute(
                    """
                    INSERT INTO category_groups (name, icon, section, budget_mode, budget_bucket, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        grp_def["name"],
                        grp_def["icon"],
                        grp_def["section"],
                        grp_def["budget_mode"],
                        grp_def["budget_bucket"],
                        grp_def["sort_order"],
                    ),
                )
                group_id = cur.lastrowid
                for sub_idx, (sub_name, sub_bucket, sub_icon) in enumerate(grp_def["subcategories"]):
                    conn.execute(
                        """
                        INSERT INTO categories (group_id, group_name, name, icon, budget_bucket, sort_order)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (group_id, grp_def["name"], sub_name, sub_icon, sub_bucket, (sub_idx + 1) * 10),
                    )
