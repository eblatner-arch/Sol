# Changelog

## 1.3.0
- **Forgiving Monarch / Simplifi CSV Importer:** Auto-maps all Monarch transaction columns (`Date, Merchant, Category, Account, Original Statement, Notes, Amount, Tags, Owner, Reviewed, Reviewed At, Reviewed By, Pending, Id`), Simplifi and bank CSVs, with an interactive Column Mapper fallback. Monarch's clean merchant and category names are kept as-is (including slashes like `Property Tax/Sewer`).
- **Skip Unknown Accounts:** Transaction and Balance CSV importers skip rows whose `Account` doesn't exist in Sol and report how many rows were skipped for each account name.
- **Monarch Balance History Import:** Imports `Date, Balance, Account` CSVs.
- **Zero Default Categories:** New installs start with no categories, so categories come straight from your CSV. Adds **Delete All Categories** (transactions become Uncategorized) and an optional **Load Starter Categories** button.
- **Dedicated Categories Settings Page:** Manage categories outside the Spending Plan. Each group and category has an `In Spending Plan` / `Reports Only` toggle. Spending in hidden categories rolls into an **Other Spending (Not in Plan)** card, with 1-tap **+ Add to Plan**.
- **Monarch & Simplifi Exporters:** Download one combined CSV plus a separate CSV for every account, as `.zip` bundles in Monarch format (transactions + balances) or Simplifi format (full export + manual-import template).

## 1.2.0
- **Touch Swipe Actions & Review Queue:** Swipe right to mark transactions Reviewed, swipe left for quick Categorize / Split / Hide actions, plus dedicated `Needs Review` filter and batch `Review All`.
- **Cross-Account Transfer Matching & Unlinking:** Auto-pairs opposite-sign transfers across distinct accounts within ±5 days (`⇄ Linked`) with 1-tap Unlink (`transfer_unlinked = 1` prevents future syncs/CSV imports from re-linking).
- **Smart Merchant Enrichment & Directory:** Built-in POS noise cleaner, 70+ brand monogram avatars + corner category icons, heuristic fallback auto-categorization when no custom rule exists, Merchant Renaming Rules (`set_merchant`), and a Merchants Directory for bulk rename/merge.
- **Granular Hide Controls & Split Transactions:** Separate *Hide from Budget* (`exclude_from_budget`), *Hide from Reports* (`exclude_from_reports`), and *Hide Everywhere* (`is_hidden`) flags, plus multi-row Split Transactions preserving parent `external_tx_id` deduplication.
- **Searchable Reports Explorer & UI Plaid Config:** Live merchant/category/account search in Reports with drill-down swipeable transactions, UI-configurable encrypted Plaid credentials, and a built-in Local Bank Sync Simulator.

## 1.0.0
- Initial release of **Sol Household Budget** Home Assistant OS Add-on.
- SQLite WAL ledger (`/data/budget.db`) with Fernet-encrypted credentials (`/data/.secret_key`).
- Top-of-budget **Fixed Bills & Subscriptions** waterfall (subtracted from income; excluded from category budgets below while included in Category **Reports**).
- Flexible **Category Groups & Subcategories** supporting either Group-level or Subcategory-level budgets (`Flex` or `Fixed`).
- Drag-and-drop **CSV Importer** with Monarch, Simplifi, Chase, Amex, Capital One, and Generic presets + deterministic hash deduplication.
- **30-Second Monthly Balance Check-In** + forward-filled **Net Worth** trend chart.
- **Plaid SyncProvider** enforcing strict billing & 10-Item Lifetime Trial guardrails (`/transactions/sync`, `/investments/holdings/get`, free `/accounts/get`, Update Mode re-auth, hard block on paid per-call refresh/balance endpoints).
