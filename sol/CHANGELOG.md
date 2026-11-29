# Changelog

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
