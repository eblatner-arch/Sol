# Changelog

## 1.36.31

- **Plaid Outage Threshold (`Reconnect Suggested`) & Market-Day Brokerage Stale Window:** Stopped misclassifying healthy-ish bank feeds (`DEGRADED` at `>=75%` success, such as Comenity/AAA Visa at 90% when MFA expires) as `Bank Outage`; after >48h of missed updates while the bank feed is healthy, Sol now shows `Reconnect Suggested` (`needs_reconnect: true`), while recent failures stay `Retry Pending`. Switched Brokerage (`investments`) stale detection and institution-status polling from 48 wall-clock hours to **>72 US weekday/market hours** (excluding weekends in `America/New_York`), fixed `product_scope` selection in notification alert checks, extended Update Mode reconnect toasts for unchanged stale timestamps, and logged `plaid_update_type` + `inst_status` per sync.

## 1.36.30

- **Charcoal App Icon Background (`#1B1E24`):** Updated the HAOS add-on, iOS Home Screen, PWA, and Chrome favicon backgrounds from `#0D0F12` to `#1B1E24` to match the dark-mode sidebar `.brand-icon` surface, and bumped icon cache-busters (`?v=3`).

## 1.36.29

- **Dark High-Resolution Icon (HAOS, iOS & Chrome):** Replaced the bright light icon and 256px HAOS add-on icons (`sol/icon.png`, `sol/logo.png`) with a deep `#0D0F12` dark geometric sun-horizon icon, upscaled `apple-touch-icon.png` and `sol/icon.png`/`sol/logo.png` to supersampled `512×512` PNGs for sharp Retina iOS Home Screen rendering, and cache-busted icon URLs across `index.html` and `manifest.json`.

## 1.36.28

- **Warm Modern Palette & Visual Polish:** Applied the Warm Modern color system (quiet stone sidebar, refined light/dark surface contrast with zero purple, muted terracotta and sage semantic accents, softer `10px/14px/20px` radii, calmed `700`-weight display headings, removed glowing button/icon shadows and `✨` UI sparkles) while preserving the existing compact UI density.
- **Permanent Sol Geometric Icon:** Replaced the old app icon across the sidebar brand lockup (adaptive Light/Dark inline SVG), SVG favicon (`icon.svg`), PWA manifest (`icon-192.png`, `icon-512.png`), and iOS Home Screen (`apple-touch-icon.png`) with the clean rising-sun horizon mark.

## 1.36.27

- **UI Copy Cleanup:** Removed verbose panel subtitles, tutorial blurbs, and redundant helper text across 20 frontend files while preserving live data subtitles, accessibility labels, and critical safety/billing warnings.

## 1.36.26

- **Granular Plaid Sync Failure Modes & `$0` Institution Status Diagnostics:** Replaced generic `Failing` / `Action Required` labels with specific Plaid diagnostic states (`Auth Required`, `Bank Action Needed`, `Permissions Needed`, `Consent Expiring`, `Unsupported`, `Manual 2FA`, `Bank Outage`, `Plaid Issue`, `Retry Pending`, `Update Delayed`, `Stale (>48h)`, `Sync Error`), persisted `/item/get` `update_type` (`user_present_required`), `error_type`, `error_code_reason`, and `suggested_action`, enriched failing/stale items via free (`$0`) `/institutions/get_by_id` (`include_status: true`) health breakdowns and active incidents (auto-clearing on recovery), surfaced actionable guidance sub-lines in **Settings → Accounts & Sync** and notification alerts, and clarified async refresh behavior after Update Mode reconnects.

## 1.36.25

- **Dedicated Accounts Tab:** Added an **Accounts** tab directly below **Home** and above **Spending Plan** in both the desktop sidebar and mobile hamburger drawer, backed by a shared `AccountsPanel` component with Reorder mode, Credit Card utilization bars, `Graph ›` shortcuts, and account tap-through.

## 1.36.24

- **Multiple Plaid Logins per Bank & Trial Cap Removal:** Removed the duplicate-institution and Plaid Trial Item cap blocks so separate household logins at the same bank (e.g., two Chase logins) can be linked and synced independently, removed all Plaid Trial UI references and plan selectors in Settings, and always enabled Disconnect (`/item/remove`) while keeping all paid per-call Plaid endpoint billing guardrails intact.

## 1.36.23

- **Incremental Scroll Rendering on Transactions:** Renders the first 50 posted transactions immediately on open and automatically appends 50 more as you scroll (400px preload margin via `IntersectionObserver`, plus a tap-to-load fallback), eliminating the brief tap freeze on large accounts.

## 1.36.22

- **Instant Account & Tab Switching (0ms Cache Fallback + Per-Account Prefetch):** Upgraded `getCachedTransactions` to derive an instant filtered slice from the cached unfiltered transactions feed on cache misses, expanded background prefetching to warm per-account transaction feeds, per-account balance histories, and Recurring/Settings endpoints in throttled batches, added cached initialization on `AccountHistoryView`, and eliminated the cold-load "No matching transactions" flash in `TransactionsView`.

## 1.36.21

- **Hide `via <Bank>` Counterparty Labels on Transfers:** Removed `financial_institution` from Plaid intermediary counterparty extraction and hid `via <Counterparty>` labels on transfer transactions in the Transactions list and Transaction Inspector, while preserving real payment intermediaries (e.g., DoorDash, PayPal, Square) on regular purchases.

## 1.36.20

- **Blank Default Memo on Split Transactions:** Removed the default `Part 1` / `Part 2` (and backend `Split 1/2` fallback) memo text when splitting a transaction so each split row's memo field starts blank unless you enter one.
- **Restore Scroll Position on Back Navigation:** Saving your scroll offset before navigating into an account or sub-view and restoring it when tapping the Back button (or browser Back), instead of jumping back to the top of the Home page.

## 1.36.17

- **Exclude Recurring Income from Family Financial Guide & Add Autopay Toggle:** Filtered `flow_type = 'income'` (such as paychecks) out of the Family Financial Guide PDF/HTML and `Recurring-Bills-and-Subscriptions.csv` so Section 2 and monthly/annual bill totals reflect expenses only; added an **Autopay** checkbox directly in **Recurring → Edit** so bills requiring manual approval can be toggled to **Manual Pay** in one tap.

## 1.36.16

- **Full PDF Family Financial Guide:** Replaced `00-START-HERE-Family-Financial-Guide.html` with a native, print-ready PDF (`00-START-HERE-Family-Financial-Guide.pdf` generated via ReportLab) in both Google Drive daily backups and the Emergency Mirror folder, plus `GET /api/export/family-guide.pdf` in **Settings → Exports & Backups**, so Google Drive previews it cleanly on both desktop and mobile instead of showing raw HTML source.

## 1.36.15

- **Zero Duplicate Sync Alerts & 24-Hour Bell Grace Window (D2, D3, D4):** Removed the redundant `plaid_sync_last_error` global alert so bank sync errors live solely on each institution (auto-clearing on its next clean sync without duplicating or touching link/API errors); applied the 24-hour `banner_urgent` grace window to transient bank/Plaid sync errors in the notification bell so a brief 3 AM blip stays quiet while still showing amber **Failing** in Settings; removed the unused client-side health fallback in `SettingsView.jsx`.

## 1.36.14

- **Plaid Alert Accuracy & Separate Sync Errors (C1, C2, C3):** Removed the non-functional dismiss button on per-bank amber **sync failing** alerts (they clear automatically on the next clean sync); downgraded temporary Plaid outage/rate-limit codes (`INSTITUTION_DOWN`, `INSTITUTION_NOT_RESPONDING`, `RATE_LIMIT_EXCEEDED`, `INTERNAL_SERVER_ERROR`, `PLANNED_MAINTENANCE`, `PRODUCT_NOT_READY`) from red **Action Required** to amber **Failing**; split Sync All errors into `plaid_sync_last_error` so clean scheduled syncs auto-clear old sync errors without wiping link/disconnect errors or being blocked by 0-account failed links.

## 1.36.13

- **Transient Sync Health & Per-Bank Startup Reconcile (N1, N2):** Reserved red **Action Required** for real Plaid item/login errors (`last_error_code`, `needs_reauth`, or expiring consent) while transient sync exceptions show amber **Failing**; tracked startup pending-reconcile completion per institution so one bank needing re-login never forces healthy banks to re-run on restart.
- **Local Dates, Sync Query Efficiency, Error Labels & Docs (N3, N4, I1, I4):** Switched **Recurring** date defaults from UTC (`toISOString()`) to local time; included `institution_name` in sync's preloaded `open_accounts` to avoid extra DB queries during credit-card transfer checks; included the bank name on single-bank sync failure toasts/returns; updated `DOCS.md` to point Cloudflare Tunnel at Sol's internal HAOS add-on hostname (`http://<addon-hostname>:8000`).

## 1.36.12

- **Home Assistant Ingress & Closed LAN Port 8000:** Enabled Home Assistant Ingress (`ingress: true`, `ingress_port: 8000`, sidebar panel) so local access is gated behind HAOS login, and disabled host LAN port `8000/tcp` by default (`null`) while keeping internal Docker networking available for Cloudflare Tunnel.
- **Credit-Card Payment Transfer Guard (R1, I3):** Runs internal account-mask and tracked credit-card autopay detection before Stage 2's Transfer Override Guard so new credit-card payments (e.g. `CHASE CREDIT CRD AUTOPAY`) matching a tracked credit card in Sol stay marked as transfers, while payments to untracked cards remain budgeted expenses.
- **Sync All Failure Persistence & Toast Reporting (R2, R3, R7):** Commits institution syncs inside `_get_institution_lock` before releasing the lock, persists unexpected per-bank sync exceptions onto `institutions` / `sync_logs` and `plaid_last_error`, surfaces failed banks clearly in the **Settings** Sync All toast instead of reporting success, and isolates each bank in `_startup_reconcile_stuck_pending`.
- **Recurring Schedules, Weekly Matching & Transfer Precision (R4–R9, I2):** Stopped `PATCH /api/bills/{id}` and the **Recurring** edit sheet from filling missing `anchor_date` with today's date (preserving legacy yearly bill months and keeping monthly bills in prior months' Spending Plans); wired `monthly_days` into **Recurring** suggestion acceptance (`Days 1, 15`); added `start_date` / `end_date` inputs to **Recurring** UI, MCP tool schemas, and `_bill_eligible` transaction matching; narrowed the Tier-2/Tier-3 already-paid slot window for weekly bills so adjacent weeks match cleanly; prevented keyword-less checking outflow + credit-card refund pairs from false-linking as transfers.

## 1.36.11

- **Zero Dropped Transactions on Hourly `daily_only` Syncs (#1):** `daily_only` now gates institution selection and balance writes only — transactions, removals, and reconcile stale-pending pruning process for all `transactions`-mode accounts on a synced Plaid Item so advancing `next_cursor` never permanently drops events or leaves ghost rows.
- **Cross-Month Recurring Bill & Paycheck Matching (#2):** Replaced calendar-month (`YYYY-MM`) bucketing in Spending Plan (`get_monthly_budget_view`), Tier-3 recurring matching, and overdue watchdogs with nearest-occurrence matching within ±7 days across month boundaries so a paycheck posting Nov 29 for a Dec 1 due date lands in December instead of doubling November.
- **Transfer Override Guard & Reviewed-Transaction Protection (#3, #4, #6):** Preserved already-linked transfers (`transfer_peer_tx_id`) and credit-card payment transfers in the Transfer Override Guard; fixed `apply_rules_to_existing` so reviewed transactions are never re-enriched, renamed, or stripped of transfers by a carried-over `bill_id`; guarded `rule_matches_tx` against `account_id=None` to eliminate 500s on `/api/categories/suggestions`.
- **Per-Institution Sync Isolation, Short SQLite Locks & Mutex (#5):** Added per-institution `threading.Lock` serialization, per-institution `try/except` error isolation, and per-institution DB commits across `sync_all_institutions`, `sync_due_daily_institutions`, `/api/sync/run`, and the background scheduler so one failing bank never aborts others or holds a multi-bank write lock across Plaid HTTP calls.
- **Tighter Matching, Transfers, Pending Merge & Enrichment (#7, #8, #9, #10, #11):** Fixed the dead single-char truncation branch and added tighter small-bill tolerances plus ±7d unpaid checks for single-token Tier-2 bill names; optimized `auto_link_transfers` to O(N) with a 60-day default window, narrowed keyword-less cross-account matching to checking/savings → credit/investment/loan, and respected `is_reviewed = 1` categories; restricted merchant-agnostic pending matching to CSV/manual rows, fixed `has_custom_merchant`, and returned `"modified"` on pending→posted settlement; removed the `>= $250` → `Other Income` fallback; preserved distinct patterns, categories, merchants, transfer targets, and anchored `exact` rules during bill-rule consolidation.
- **Recurring Detection, Schedules & Watchdog Accuracy (#12, #13, #14, #15, #16):** Added staleness cutoff and semi-monthly (e.g. 1st/15th) detection to `discover_recurring_suggestions`; defaulted `anchor_date` for weekly/yearly/multi-month recurring items (and fixed legacy anchor-less yearly rows); added `start_date` and `end_date` bounds on recurring bills; suppressed price-hike alerts within a bill's `max_amount`; limited overdue autopay alerts to expenses, checked prior-month occurrences cleanly, and suppressed false overdue alerts when the bill's bank connection is unhealthy.

## 1.36.10

- **Manual `Pending / Posted` Toggle (UI, API & MCP):** Added `is_pending` to `PATCH /api/transactions/{tx_id}`, the Sol MCP `update_transaction` tool, and a **Pending (Unposted)** checkbox in **Transaction Inspector** so stuck CSV-imported or manual pending rows can be marked Posted in one tap.
- **Reconcile Prunes Disappeared Plaid Pending Holds:** During **Reconcile** (`reset_cursor=True`), Sol now detects Plaid-sourced `is_pending = 1` rows on synced accounts that are no longer present in Plaid's full replay (such as dropped authorization holds) and deletes them (or restores CSV aliases as posted when originally CSV-imported), reporting `dropped pending removed` in the toast and sync log.
- **Notification Bell Matches Degraded Bank Syncs:** Wired `compute_plaid_item_health()` into `_collect_system_alerts()` so Plaid items in the amber **Failing** state (`last_failed_update > last_successful_update` or >48h stale) appear in the topbar Notification Bell alongside the Home/Settings banner instead of showing *All systems healthy*.
- **Monthly-Cadence Stale Exemption:** Exempted monthly/manual-only Plaid institutions (such as TD Auto Finance and Somerset Regal Bank) from the 48-hour stale warning in `compute_plaid_item_health()` while still alerting immediately on actual failed background updates or hard errors.

## 1.36.9

- **Classic Item Reconnect Modal Fix:** Update Mode `/link/token/create` now passes `update: { account_selection_enabled: true }` (with automatic fallback if an institution rejects it) so clicking **Reconnect** on a healthy Classic (non-OAuth) item like AAA Visa opens the interactive Plaid Link modal instead of Plaid auto-succeeding and closing in a brief flash. Also destroys the Link handler cleanly on exit/success and clarifies the toast if Plaid auto-verifies a healthy connection without requiring re-login.

## 1.36.8

- **3-Tier Plaid Sync Health (`Healthy` / `Failing` / `Action Required`):**
  - Persists `last_error_code`, `last_error_message`, `plaid_last_failed_at`, `plaid_last_update_at`, and `consent_expiration_time` from existing free `/item/get` responses (zero extra Plaid calls) and automatically clears `last_error_code`/`last_error_message` when `item.error` resolves to `null`.
  - Evaluates connection health in priority order: **Action Required** (red: `last_error_code` present or consent expiring within 7 days), **Failing** (amber: `last_failed_update > last_successful_update` or >48h stale), and **Healthy** (green), showing `Last failed: Xh ago`, `Stale (>48h)`, or `Error: <code>` on connection cards and surfacing urgent/degraded (>24h) items in a top-level banner.
- **Fix Silent Reconnect Failure on Classic Items:**
  - `PlaidProvider.create_link_token` strictly omits `products` in Update Mode, logs full Plaid error details, and automatically retries without `redirect_uri` if Plaid rejects `redirect_uri` on a Classic (non-OAuth) item.
  - `/api/plaid/link-token` returns structured JSON errors (`error_type`, `error_code`, `error_message`), `plaidLink.js` waits for Plaid Link's `onLoad` ready event before invoking `open()`, and `SettingsView.jsx` disables double-clicks with an `Opening...` state and surfaces every `onExit(err, metadata)` error visibly.

## 1.36.7

- **Fix Stuck `Pending` Transactions & Blocked-Transaction Resets:**
  - **Pre-Cutoff Pending → Posted Resolution:** `sync_start_date` (*Ignore Plaid Before*) no longer blocks Plaid's posted update for transactions that were already imported as `Pending` on or before the cutoff date (while still skipping posted older history).
  - **In-Place Pending → Posted Updates:** Settling a pending row now updates the existing row **in place** instead of `DELETE` + `INSERT`, preserving its database ID, `⇄ Linked` transfer peers (`transfer_peer_tx_id`), Simplifi/user categories, custom merchant names, notes, and `✓` reviewed state, with exact-cent priority matching when multiple charges exist at the same merchant (e.g. multiple `Rover` charges).
  - **Reset Blocked Transactions Now Re-Syncs:** Clicking **blocked · Reset** (`POST /api/accounts/{id}/clear-deleted-tombstones`) now resets `sync_cursor` on that Plaid institution and immediately runs a safe `$0` `/transactions/sync` reconciliation replay instead of leaving the cursor past the unblocked transactions.
  - **Automatic Startup Reconciliation + `Reconcile` Button:** On startup, Sol runs a one-time `$0` `/transactions/sync` cursor replay for any Plaid institution with stuck `Pending` rows (guarded against re-importing old history), adds a **Reconcile** button next to **Sync** in **Settings → Connected Banks**, and logs `pending_resolved` + any remaining `still_pending` rows to HAOS add-on logs.

## 1.36.6

- **Prefer `available` Balance for Checking & Savings:** Checking and savings accounts now display Plaid's `available_balance` (falling back to `current_balance` when `null`) across Dashboard, Net Worth, Accounts, Settings, Balance History, and Emergency Binder — matching Bank of America's live headline balance immediately while deposits/bills are pending, while preserving raw posted `current_balance` in SQLite. Credit cards, loans, and investments continue to strictly use `current_balance`.

## 1.36.5

- **HAOS Add-on Sync Balance Diagnostics Logging:** Attached an `INFO` stdout handler to the `sol.sync` logger so every Plaid sync prints to Home Assistant add-on logs with per-Item tx counts, `accounts from_sync` vs. `from_get`, `plaid_last_update_at`, and per-account raw Plaid `current`/`available` balances vs. stored DB balance/date (including future-date row warnings and skip reasons). Also surfaces `accts sync=X/get=Y` in **Settings → Sync Logs**.

## 1.36.4

- **Fix Stale Account Balances During Plaid `/transactions/sync`:**
  - Collect `response.accounts[].balances` across **every** page of `/transactions/sync` (`has_more` pagination) and restart cleanly from the original cursor with cleared buffers on `TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION`.
  - Run a free (`$0`) `POST /accounts/get` cached-balance fallback **after** `/transactions/sync` completes whenever transactions change or an active account was absent from `response.accounts` (keeping all paid per-call endpoints `/accounts/balance/get`, `/transactions/refresh`, `/investments/refresh`, and `/transactions/enrich` strictly blocked).
  - Persist account balances, transactions, holdings, and `sync_cursor` atomically inside a SQLite `SAVEPOINT`, never overwriting existing numeric balances with `null` when a field is omitted, falling back to `available` only when `current` is `null` on depository accounts, and recording `balance_updated_at` timestamps.
  - Added structured per-Item sync diagnostic logging (`added`/`modified`/`removed`, accounts from `/transactions/sync` vs. `/accounts/get`, previous → new balances, and Plaid's `last_successful_update` from `/item/get`).

## 1.36.3

- **Actual + Remaining Expected Recurring Totals:** Fixed Spending Plan **Recurring Income**, **Income**, **Recurring Due**, and **Recurring** parent-row totals so multi-occurrence items (like semi-monthly paychecks) sum **actual received/paid occurrences + expected amount for each remaining unpaid occurrence** instead of capping against the monthly baseline (e.g. `+$5,830.05` received on Dec 1 + `+$5,100.00` expected on Dec 16 now totals `+$10,930.05` instead of `+$10,200`).

## 1.36.2

- **Indented Multi-Occurrence Sub-Tiles in Recurring:** Recurring items occurring multiple times per month (such as semi-monthly paychecks or weekly bills) now automatically expand into indented per-occurrence sub-tiles showing exact per-date **Paid / Received** vs **Upcoming** status and amount, with a collapse toggle (`1/2 paid ▾`) and 1-tap editing from any tile.
- **Repeat Yearly & Repeat Monthly on Pick Dates:** Added **One-Time | Repeat Yearly | Repeat Monthly** repeat modes for custom picked dates (`custom_dates_repeat`), with automatic end-of-month clamping (e.g., Day 31 slides back to Feb 28/29 and Apr 30).

## 1.36.1

- **Recurring Screen Crash Fix:** Fixed a hook declaration order bug (`Cannot access 'D' before initialization`) in **Recurring** where `useEffect` referenced `allRecurring` before initialization, and added the missing `formatMoney` import in `App.jsx` for recurring price-hike alerts.

## 1.36.0

- **3-Tier Smart Recurring Matching & Guardrails:** Rebuilt recurring bill/subscription/paycheck matching with scoring across Tier 1 (`match_merchant_regex`), Tier 2 (truncated ACH/merchant token matching like `ACH HOLD SOMERSET REGAL B` → `Somerset Regal Bank`), and Tier 3 (account + amount + unpaid due-window), plus `min_amount`, `max_amount`, `exclude_merchant_contains`, `auto_mark_reviewed`, and a Transfer Override Guard that prevents non-transfer recurring bills/paychecks from being hidden as Plaid `TRANSFER_OUT`.
- **Automatic Bill-Rule Consolidation:** Redundant `set_bill_id` shadow rules now migrate their guardrails (`min_amount`, `max_amount`, `exclude_merchant_contains`, `auto_mark_reviewed`) directly onto **Recurring** definitions and clean up automatically on startup (or via **Merge Bill Rules** / `consolidate_bill_rules` MCP).
- **Smarter Rules & Transfers:** Added transaction `direction` (`any`, `expense`, `income`), comma-separated multi-term `contains` matching, Plaid `counterparty_name` fallback matching, `set_transfer_account_id` rule actions, 1-tap *"Always categorize X as Y?"* banners after quick-categorizing, and preservation of manual edits on reviewed transactions when re-running rules.
- **Zero-API ($0) Categorization, Cleaning & Transfer Intelligence:** Added learned historical merchant alias resolution, expanded ACH/Zelle/CashApp noise stripping + brand-safe cleaning, account-mask internal transfer detection (e.g. `Acct# 8623`, `Brk 1385`, `XXXXXX3145`), 5-pass account-aware/amount-band/small-refund smart categorization, tip-tolerant pending→posted merging, auto-detected **Recurring** suggestions, and 3 dismissible **Sol Watchdog** alerts (price hikes with 1-tap target updates, overdue autopays, and unreviewed duplicate charges).

## 1.35.12

- **Multi-Select Categories & Groups in Reports:** Updated Sol's searchable **CategoryPicker** and `/api/reports` (`category_ids`, `group_ids`) so you can select any combination of multiple subcategories and/or whole category groups in **Reports** at once.

## 1.35.11

- **Reports Category & Group Picker:** Replaced the native **All Category Groups** dropdown in **Reports** with Sol's searchable **CategoryPicker** so you can filter cleanly by an entire group (**All <Group>**) or drill down to a specific subcategory.
- **Reports Custom Date Range Picker:** Added a **Dates** toggle button (`From` / `To`) in **Reports** alongside the **1M | Last Month | 3M | 6M | YTD | 1Y** presets, backed by `start_date` and `end_date` filtering on `/api/reports`.

## 1.35.10

- **Month Stepper Restricted to Spending Plan & Recurring:** Removed the top-right month picker from **Home**, **Transactions**, and **Reports** so it only appears on **Spending Plan** and **Recurring** where a monthly selector makes sense.
- **Unfiltered Transactions Ledger:** Removed automatic month filtering on **Transactions** (and the *Show all months* filter checkbox) so the ledger always shows your full transaction stream unless you explicitly filter by date range, search, account, or category.
- **Standalone Reports Range Presets:** Anchored **Reports** directly to the current calendar month with **1M**, **Last Month**, **3M**, **6M**, **YTD**, and **1Y** range presets.

## 1.35.9

- **Permanent Account Delete Button:** Added a **Delete** button directly on every account card in **Settings → Accounts** (including Plaid and closed accounts) so duplicate or unwanted accounts and their snapshots, transactions, and holdings can be permanently deleted from Sol.
- **Plaid Resync Disclaimer:** Deleting a Plaid account now shows a confirmation warning noting that the account will come back on the next sync if Plaid is still fetching it from the bank (and advising to uncheck it via **Reconnect** first).

## 1.35.8

- **Per-Institution 60-Minute Sync Fix:** Fixed the background scheduler (`sync_due_daily_institutions`) so each open Plaid institution with `daily` accounts is evaluated against its **own** `last_synced_at` timestamp (rather than one shared global timestamp across all banks) — preventing manual syncs or add-on restarts on one bank from delaying hourly syncs on your other banks.
- **Custom Display Group per Account:** Added a **Display Group (Home)** selector (`display_group`) in **Settings → Accounts → Edit** so any account (such as an `ML Cash MMF` money market account) can be placed in **Cash & Banking** (or any Home group) without changing its underlying `account_type` or losing its investment holdings/graph view.

## 1.35.7

- **Investments Navigation Tab:** Added an **Investments** tab directly below **Transactions** in the sidebar / mobile hamburger menu that opens the combined **All Investments** balance graph and holdings view.

## 1.35.6

- **Dynamic Ticker Returns (`1D | 1M | YTD | 1Y`) + Total Portfolio Gain:** Added a `Total | 1D | 1M | YTD | 1Y` selector in the **Holdings** header (`GET /api/investments/ticker-returns`, 1-hour cached Yahoo Finance chart quotes) to view pure ticker `%` change for public ETFs/stocks without distortion from buys/sells, plus combined unrealized gain/loss in the Holdings header on **Total** (while leaving non-tickered 401(k) trusts and cash sweeps clean).

## 1.35.5

- **Chase Blue Octagon Icon:** Added a crisp built-in Chase blue octagon mark in `AccountIcon` so Chase accounts and connected institutions always show the Chase logo instead of Plaid's gold-star placeholder image.

## 1.35.4

- **Investment Holdings View ($0 Extra):** Persisted security holdings (`ticker_symbol`, `security_name`, `quantity`, `institution_price`, `institution_value`, `cost_basis`) from Plaid's `/investments/holdings/get` response into a new `investment_holdings` table and displayed a **Holdings** panel (with portfolio % weights and unrealized gain/loss) directly below the investment balance graph.
- **Collapsible Balance Snapshots:** Hid the **Balance Snapshots** list by default on investment views (expandable in 1 tap via **Show Snapshots**) so holdings and the chart stay front-and-center.

## 1.35.3

- **Plaid-to-Plaid Account Takeover + Auto-Disconnect:** `Take Over Account…` (in **Settings → Accounts**) now lets a newly connected Plaid account take over an existing Plaid account (as well as manual accounts) — preserving its name, balance history, transactions (with cross-login deduplication), bills, and rules — and optionally disconnects the old Plaid login (`/item/remove`) when no other accounts remain on it to stop the duplicate monthly Plaid fee.
- **Smarter Bank Logo Matching:** Updated Plaid `/institutions/search` logo lookup to fall back to the parent brand name (e.g., `Charles Schwab - Retirement Plan Center` → `Charles Schwab`) and require exact, prefix, or whole-word name matches instead of accepting unrelated first search candidates.

## 1.35.2

- **+ Add Investment Button:** Restored a dedicated **+ Add Investment** button next to **+ Add Bank** in **Settings → Accounts & Sync** (`product_scope: "investments"` via `/investments/holdings/get`) for connecting brokerages, 401(k)s, and invested HSAs.

## 1.35.1

- **Mobile Connected Banks Layout Fix:** Grouped the institution icon and status/timestamp text inside `.institution-row` with `flex: 1 1 220px` so the `Reconnect` / `Sync` / `Disconnect` buttons wrap cleanly onto a second row on narrow phone screens instead of squeezing the text column.
- **Default Timezone Update:** Changed the default `timezone` in `sol/config.yaml` from `America/Los_Angeles` to `America/New_York` so nightly syncs and Google Drive backup date folders match Eastern Time by default.

## 1.35.0

- **60-Minute Background Syncs for Daily Plaid Items ($0):** Added configurable `daily_sync_interval_minutes` (default **60 minutes**, selectable `30m / 60m / 2h / 4h / Nightly only` in **Settings → Accounts & Sync → API Keys & Schedule** and HAOS add-on options) so `daily` Plaid items refresh hourly in the background and push live SSE updates without touching `monthly`/`manual` 2FA institutions.
- **Merchant Logos, Counterparties & Payment Channel ($0):** Extracted free `logo_url`, `website`, `counterparties[]` (e.g., `via DoorDash` / `via PayPal`), and `payment_channel` (`In Store` / `Online`) from `/transactions/sync` with startup backfill for existing Plaid rows, historical merchant-name logo propagation onto older CSV transactions, `onError` monogram fallbacks across **Transactions**, **Transaction Inspector**, and **Settings → Merchants**.
- **Bank Sync Health & OAuth Consent Countdown ($0):** Added free `/item/get` polling during sync to track Plaid's `last_successful_update`, `last_failed_update`, and `consent_expiration_time`, surfacing **Bank updated** timestamps and consent countdown badges in **Settings → Accounts & Sync** plus a 14-day expiring-consent warning alert in the topbar bell.
- **Credit Card Limits & Utilization Bars ($0):** Surfaced `credit_used` and `utilization_pct` from cached `/accounts/get` limits, adding a group utilization summary pill (`X% of $Yk`) and per-card 4px color-coded utilization bars in **Home → Accounts → Credit Cards** and **Settings → Accounts**.

## 1.34.1

- Auto-created transfer counterparts (`manual_xfer_*`) now adopt Plaid's merchant name, raw description, and posted date when Plaid downloads the real transaction.

## 1.34.0

- **Smart Auto-Categorization (Past Merchant History + Full Plaid PFC v1/v2 Mapping):** Upgraded `smart_enrichment.py` and `sync_service.py` so incoming transactions without a custom rule or matching recurring bill now auto-categorize in order:
  1. **Past Merchant History:** Learns from how you've consistently categorized that exact merchant before (≥ 60% share with matching sign direction) so repeat places like Wendy's or local spots automatically land in your exact category.
  2. **Full Plaid `personal_finance_category` (PFC v1 & v2):** Reads Plaid's `personal_finance_category` (`detailed` first, then `primary`) from `raw_payload` on sync and during **Categorize Uncategorized**, mapping all 16 primary and 120+ detailed categories cleanly onto your Sol categories with group-aware collision avoidance (e.g., `Auto & Transport › Gas` vs. `Bills & Utilities › Gas`).
  3. **Expanded Built-In Merchant List:** Added major dining and fast-food chains as a fallback for CSV/manual entries without Plaid metadata.

## 1.33.1

- **Weekly Zillow Property Sync Cadence:** Switched Zillow property Zestimate refreshes from monthly to **weekly** (`7`-day interval via `last_written_date`, ~4 API calls/month, well under RapidAPI's 20/month limit) and migrated existing open Zillow properties automatically.

## 1.33.0

- **Circular Bank & Institution Logos (Monarch-Style):** Added a reusable circular `AccountIcon` across **Home → Accounts**, **Settings → Accounts & Sync** (connected banks and account cards), **Balance History**, and **Account Picker**.
- **Automatic Official Plaid Logos ($0 Metadata):** Added `logo_base64` and `primary_color` caching on `institutions` using Plaid's free `/institutions/get_by_id` and `/institutions/search` endpoints (`include_optional_metadata: true`). Sol automatically fetches official 152×152 bank logos on startup for existing Plaid and manual banks, on every new link/sync, and on demand via **Refresh Logos** (`POST /api/institutions/refresh-logos`).
- **Crisp Built-In Fallbacks:** Added a circular Zillow Blue SVG icon for Zillow properties, recognizable brand circles for 35+ major US banks and brokerages, and clean account-type icons for custom manual accounts.

## 1.32.2

- **Instant Background Tab Prefetching:** Added an in-memory GET prefetch cache and in-flight deduplication in `api.js` that automatically preloads **Transactions**, **Duplicates**, **Reports**, **Settings** (institutions, rules, merchants), and **Balance History** in the background right after the Home screen loads (and re-warms automatically on month switch or live SSE updates), so switching tabs renders immediately with zero blank flash.

## 1.32.1

- **iOS 26/27 PWA Top-Edge Blur Fix:** Switched `.topbar` to a solid opaque background (`var(--bg-canvas)`, removing translucent `backdrop-filter`), restored `apple-mobile-web-app-status-bar-style` to `default`, and added a standalone-mode `.ios-statusbar-guard` backing strip that settles to `top: 0` on first frame to eliminate iOS's progressive blur over the header text.

## 1.32.0

- **iOS PWA Dark-Mode Status Bar Fix:** Switched `apple-mobile-web-app-status-bar-style` to `black-translucent` in `index.html`, added an inline pre-paint theme script to prevent white flashes on launch, and synced `<meta name="theme-color">` with Sol's dark (`#0b0e14`) and light (`#faf7f2`) themes.
- **Plaid Production — OAuth Redirect URI Support:** Added optional HTTPS `plaid_redirect_uri` configuration in **Settings → Accounts & Sync → API Keys & Schedule**, passed `redirect_uri` in `/link/token/create`, and wired up automatic `receivedRedirectUri` resumption in `App.jsx` / `plaidLink.js` for mobile/PWA OAuth banks (Chase, Bank of America, Capital One).
- **Plaid Production — Unlimited Plan & Safe Bank Disconnect:** Added a **Plaid Plan** selector (**Production Unlimited** vs. **10-Item Trial Cap**) and a **Disconnect** action (`POST /api/institutions/{id}/disconnect`) in Unlimited Production mode that calls Plaid `/item/remove` to stop monthly per-Item billing while converting the bank's accounts cleanly to manual (preserving all transaction and balance history).

## 1.31.2

- **Spending Plan — Recurring Income Actuals:** Updated the Recurring Income card header total to reflect actual received income (matching the top-level Income basis and individual received paychecks).
- **Spending Plan — Spending Header & Not-in-Plan Totals:** Renamed `CATEGORIES · $X OF $Y` to `Spending · $X of $Y` and included **Other Spending (Not in Plan)** in the spent total (`total_non_recurring_spent`) so it reflects all non-recurring spending.
- **Spending Plan — Compact Cash Flow Comparison:** Added an **Actual Income vs. Actual Spend** and **Net Cash Flow** (surplus/deficit) summary strip directly inside the Spending Plan card.
- **iOS PWA Navigation & Drawer Stability:** Removed custom `useEdgeSwipeBack`, added a non-passive left-edge `touchstart` guard and standalone-mode `replaceState` history handling to prevent accidental iOS PWA swipe-back navigation, and locked `.mobile-drawer` to mobile viewports with immediate reset on navigation to eliminate overlapping double-sidebar glitches.
- **Net Worth Chart — True Calendar Timeframe Ranges (3M, 6M, 1Y):** Replaced point-count slicing with calendar-date cutoffs relative to the latest snapshot date, updating the delta pill and x-axis labels accurately.
- **Net Worth Chart — Smooth ALL Curve:** Added monthly/weekly downsampling for dense historical snapshots (preserving the first and latest snapshot), monotone cubic spline interpolation (`Fritsch-Carlson`), and clean hover/endpoint-only markers on dense series.
=======
## 1.31.2

- Auto-created transfer counterparts (`manual_xfer_*`) now adopt Plaid's merchant name, raw description, and posted date when Plaid downloads the real transaction.
>>>>>>> 6f15994 (v1.31.2: Let Plaid merchant name and posted date replace auto-created manual_xfer placeholders)

## 1.31.1

- Budget income now rises to actual received income when it exceeds the plan (no more stuck planned value; the income box only saves when you edit it).
- Recurring incomes/bills/subscriptions with multiple dates in a month are split into individual tiles (Budget lists + Transactions recurring strip), each matched to its own transaction.

## 1.31.0
- **Multi-Day Monthly Recurring Schedules (e.g. 1st & 16th) with End-of-Month Clamping:**
  - Added `monthly_days` (`1..31` multi-day list) on recurring Bills, Subscriptions, and Recurring Income across the database, budget engine, API, and MCP server (`create_recurring_bill` / `update_recurring_bill`).
  - Added a tactile **1–31 Day(s) of Month** tap grid in **Recurring** so you can pick 1, 2, 3, or any number of days per month (such as **1 & 16** for semi-monthly paychecks). Any day beyond a month’s length (e.g. `30` in February) automatically snaps to the last day of that month (`Feb 28` / `Feb 29`).

## 1.30.0
- **Live Matching Transactions Preview on Rules, User-Friendly Amount Conditions, & Full MCP Server Parity (48 Tools):**
  - **Live Matching Transactions List on Rules:** Both **Transaction Inspector → Rule** and **Settings → Rules** now render a scrollable list of matching transactions (date, merchant, account, category, and signed amount) right below the match count, updating live as you adjust criteria.
  - **User-Friendly Rule Amount Conditions:** Added an **Amount Condition** picker (**Any amount**, **Equal to (=)**, **Greater than (≥)**, **Less than (≤)**, **Between**) and optional **Match Account** in both Transaction Inspector → Rule and Settings → Rules, with readable badges (`= $100`, `≥ $50`, `≤ $25`) in the Rules table.
  - **Full MCP Server Parity (48 Tools):** Added `preview_rule`, `get_category_suggestions`, `skip_recurring_bill`, and `sync_transfers` MCP tools, and updated `create_transaction`, `update_transaction`, `create_recurring_bill`, and `update_recurring_bill` schemas with `flow_type`, `transfer_account_id`, `include_transfer_in_budget`, `include_transfer_in_reports`, `exclude_from_budget`, and `exclude_from_reports`.

## 1.29.0
- **Critical Transactions Screen Fix, Separate Real Estate & Loans, Smart Account Clicks, Recurring Income, & Budget Cleanup:**
  - **Fixed Blank / Locked Transactions Screen:** Fixed a `ReferenceError` in `App.jsx` (`budget={dashboard?.budget}`) that crashed the Transactions tab in `v1.27.0`/`v1.28.0`.
  - **Separated Real Estate from Loans:** Split `Real Estate & Loans` into two dedicated account groups — **Real Estate & Assets** and **Loans & Mortgages** — across Home, Account Picker, and saved group ordering (with seamless migration of existing saved order).
  - **Open Transactions When Account Has Transactions:** Accounts (including loans) now include `tx_count` and only navigate to the Balance History graph when they have **0 transactions**; any account with transactions opens its Transactions view.
  - **Fixed Phantom `$3,000` Budgeted Total:** Removed the legacy uneditable `bucket='flex'` override in `budget_service.py` so **Budgeted** always equals the exact sum of the budgeted categories & groups below.
  - **Removed `⚡ 30s Check-In` Button:** Removed the top-right Check-In shortcut from the Household Net Worth card on Home.
  - **Recurring Income in Budget & Recurring:** Added `flow_type` (`expense` | `income`) to recurring schedules so you can track recurring paychecks/deposits, auto-match positive deposits, filter by **Income** in Recurring, and see **Recurring Income** directly in the Spending Plan’s Income section.

## 1.28.0
- **User-Friendly Rules (`Contains`, `Exact Match`, `Does Not Contain`) & Unified Searchable Category + Account Pickers Everywhere:**
  - **User-Friendly Rule Matching (`match_type` + `exclude_merchant_contains`):** Rules now support **Contains**, **Exact Match**, and **Regex (Advanced)** plus an optional **Does Not Contain** field (supports comma-separated exclusions, e.g., `Contains: Tesla` + `Does Not Contain: subscription` matches `Tesla` and `Tesla Supercharger` without matching `Tesla Subscription`). Existing regex rules remain 100% compatible.
  - **Unified Searchable `CategoryPicker` Everywhere:** Upgraded every remaining legacy category dropdown across the entire app — **Rules Editor**, **Create Rule (Inspector)**, **Split Transaction**, **Bulk Categorize**, **Transaction Filters**, **Add Manual Transaction**, and **Merchant Rename** — to the new searchable, keyboard-aware `CategoryPicker`.
  - **New Searchable, Grouped `AccountPicker` Everywhere:** Built `AccountPicker` matching `CategoryPicker` (grouped by Cash, Credit, Investments, Loans with search, last-4 masks, and institution names) and replaced every legacy account dropdown across **Transaction Inspector**, **Edit Recurring**, **Transaction Filters**, **Add Manual Transaction**, **Reports**, **Rules Editor**, and **CSV / Balance Imports**.

## 1.27.1
- **Removed Auto-Generated Transfer Notes:** Auto-created transfer counterpart transactions (`manual_xfer_*`) no longer populate `"Linked transfer with <Account>"` in the Notes field (leaving Notes blank unless the source transaction already had a note).

## 1.27.0
- **Recurring Calendar View, Skip-This-Month, Horizontal Recurring Strip in Transactions, & Backup-Safe MCP Settings:**
  - **MCP & Cloudflare Settings Excluded from Backups & Preserved on Restore:** `build_full_backup_archive` now strips `mcp_%` keys from backup snapshots so Cloudflare Access AUD, team domain, public URL, and OAuth tokens are never stored in backups, while `restore_from_backup_bytes` snapshots and re-applies live `mcp_%` settings across restores so restoring an older backup never disconnects MCP / Cloudflare Access.
  - **Skip a Recurring Bill for This Month (`POST /api/bills/{id}/skip`):** Added 1-tap **Skip / Unskip** controls on Recurring rows, Calendar day cards, the Edit Recurring sheet, and the Transactions recurring rail. Skipped bills are removed from that month’s planned & remaining totals while staying intact for future months.
  - **Recurring Calendar View:** Added a **List | Calendar** toggle on the **Recurring** tab displaying a monthly 7-column schedule with color-coded status dots (Paid / Due / Skipped / Transfer), daily totals, and an interactive selected-day breakdown panel.
  - **Horizontal Recurring Strip in Transactions:** Added a sideways-scrolling **Recurring** card rail at the top of the **Transactions** tab that automatically filters down to the selected account (matching either `account_id` or `transfer_account_id`) when viewing a specific account.

## 1.26.1
- **iOS Keyboard-Aware Bottom Sheets:** `SheetModal` now tracks `window.visualViewport` (`resize` and `scroll`) to dynamically position bottom sheets above the iOS software keyboard, and `CategoryPicker` keeps the search input & filter pills sticky so matching categories stay visible while typing instead of hiding behind the keyboard.

## 1.26.0
- **Smart Category Suggestions, Standalone Swipe-to-Categorize, Portal Sheet Fix & Unreviewed Transfer Counterparts:**
  - **Fixed Clipped Close Button in Nested Category Picker:** `SheetModal` now portals directly to `document.body` (with topmost-sheet `Escape` handling), so opening the Category Picker from inside Transaction Inspector or Edit Recurring never clips its header or close (`×`) button.
  - **Dynamic `✨ Suggested` Categories & Transfers (`GET /api/categories/suggestions`):** The Category Picker now surfaces top ranked suggestions at the top of the list — combining matching opposite-sign transfer peers, account mask/name detection (e.g., `··3145` → `Transfer - BOA Checking`), past merchant category history, matching recurring bills/rules, smart merchant heuristics, and frequently used categories. Regular category groups also now appear ahead of the full alphabetical account list when browsing `All`.
  - **Direct Swipe-to-Categorize Sheet:** Swiping left on any transaction (in **Transactions** or **Home**) and tapping **Cat** now immediately opens the standalone Category Picker sheet — completely bypassing the full Transaction screen and saving on tap.
  - **Unreviewed Auto-Created Transfer Counterparts:** Manual counterpart transactions (`manual_xfer_*`) created in the other account by `Transfer - <Account>` are now created with `is_reviewed = 0` (**Needs Review**) instead of pre-reviewed.

## 1.25.1
- **Critical MCP Server & Rules Safety Fixes:**
  - **Fixed `update_rule` Partial Update & Match-All Guardrail:** `PATCH /api/rules/{rule_id}` (and MCP `update_rule`) now performs a true partial update using `model_fields_set` so omitted fields like `match_merchant_regex`, `set_bill_id`, and `set_is_bill` are never wiped to `NULL`. Added hard validation in `api_create_rule`, `api_update_rule`, and `rule_matches_tx` rejecting/ignoring any rule with zero match criteria so a rule can never accidentally match every transaction.
  - **Fixed MCP `list_transactions`:** Passed `group_id` and `offset` explicitly when dispatching to `api_list_transactions` so FastAPI `Query(...)` default objects never leak into SQLite parameter bindings.
  - **Fixed MCP `run_report`:** Removed unexpected `include_hidden` kwarg and wired `group_id` and `spending_filter` cleanly to `api_reports`.

## 1.25.0
- **Simplifi-Style `Transfer - <Account>` Linked Transfers & Searchable Category Picker:**
  - **Per-Account `Transfer - <Account>` Categories:** Every open account automatically appears under `⇄ Transfer to / from Account` inside the Category Picker (without cluttering **Settings → Categories**). Linked transfers display cleanly as `Transfer - <Peer Account>` on both sides.
  - **Auto-Link or Auto-Create Counterpart + Plaid Attachment:** Selecting `Transfer - <Account>` automatically links to an existing matching opposite-sign transaction in that account (±5 days), or creates a manual counterpart (`manual_xfer_*`) immediately if the other bank hasn’t posted it yet. When Plaid later downloads the real transaction, Sol automatically attaches Plaid’s transaction onto the manual counterpart with zero duplicates.
  - **Clean Searchable Category Picker (Transactions & Recurring):** Replaced the flat category dropdowns with a unified, searchable, section-filtered `CategoryPicker` (All / Expenses / Transfers / Income) in both **Transaction Inspector** and **Edit Recurring**.
  - **Sync Transfers Maintenance Button:** Added a **⇄ Sync Transfers** button under **Settings → Exports & Backups** (plus automatic startup backfill) to update all already-linked transfers to `Transfer - <Account>`.

## 1.24.1
- **Homogenized Hide Checkboxes, Fixed Edit Recurring Cursor Jump, & Prevented iOS Input Zoom:**
  - **Unified Checkboxes (Transactions & Recurring):** Both **Transaction Inspector** and **Edit Recurring** now use the exact same **Hide from Budget**, **Hide from Reports**, and **⇄ Mark as Transfer** checkboxes — transfers show **Hide from Budget** and **Hide from Reports** checked by default, and unchecking either opts that transfer in. Removed redundant Show/Hide duplicate checkboxes on Recurring.
  - **Fixed Cursor Jumping to Name Field in Edit Recurring:** Fixed `SheetModal`’s focus-trap effect re-running on every keystroke when `onClose` was recreated inline (and removed mobile `autoFocus` on `Name`), so editing any field in any modal keeps the cursor right where you’re typing.
  - **Prevented iOS PWA Auto-Zoom on Text Boxes:** Set `font-size: 16px` on form inputs, selects, and textareas on touch/mobile viewports so tapping a text field never zooms the PWA in.

## 1.24.0
- **Live Push Streaming (SSE) & Instant iOS PWA Wake-Up Sync (No More Force-Closing):**
  - Added a real-time Server-Sent Events stream at `/api/events` that immediately pushes `data_changed` events to every open Sol PWA whenever Gemini MCP, another device, or a sync modifies transactions, budgets, categories, recurring bills, rules, or accounts.
  - Added iOS PWA wake-up listeners (`visibilitychange`, `pageshow`, `focus`, `online`) so switching back from Gemini immediately refreshes all active views (Home, Budget, Transactions, Recurring, Reports, Balance History) and reconnects the live stream — and automatically reloads the PWA shell when you upgrade the Sol add-on.
  - Enforced strict `Cache-Control: no-store` on `/api/*`, `no-cache` on `index.html`/`sw.js`/`manifest.json`, and `cache: 'no-store'` in `api.js` so iOS Safari and Cloudflare never serve stale financial numbers.

## 1.23.0
- **Recurring Transfer Paid Detection & Transfer Budget/Reports Opt-In Controls:**
  - **Fixed Recurring Transfers Not Showing as Paid:** Linked transfer outflows (e.g. monthly `$1,000` Property Tax/Sewer transfer to savings) now always match their Recurring schedule and mark it **Paid**.
  - **Transfer Opt-In Checkboxes on Transactions & Recurring:** Transfers remain **hidden from Budget & Reports by default**, and now include explicit **Show in Budget** and **Show in Reports** checkboxes in both the **Transaction Inspector** and **Edit Recurring** modal (alongside **Hide from Budget** / **Hide from Reports** on recurring schedules) so recurring bill-transfers can be counted in your Spending Plan and Reports whenever you choose.

## 1.22.0
- **Cloudflare Access Managed OAuth Support for Sol MCP (Zero Bypass Rules):**
  - Added native cryptographic RS256 verification of Cloudflare's `Cf-Access-Jwt-Assertion` JWT header against Cloudflare Zero Trust's public JWKS (`/cdn-cgi/access/certs`), checking signature, issuer (`Team Domain`), Application Audience (`AUD`) tag, and expiry.
  - Added a **Cloudflare Access Managed OAuth** card in **Settings → AI & MCP** (`McpServerCard`) so Cloudflare handles the entire OAuth 2.1 login and blocks invalid/unauthenticated `/mcp` requests at Cloudflare's edge before any traffic reaches your home tunnel — with zero Access Bypass rules required.
  - Remains 100% compatible with both Email PIN and Google SSO logins in Cloudflare Access as well as Sol's direct OAuth 2.1 fallback.

## 1.21.0
- **Built-in Sol MCP Server (Gemini Web & Mobile) + OAuth 2.1:**
  - Added a Streamable HTTP MCP Server at `/mcp` with **44 full CRUD tools** covering the entire Sol financial model: **Transactions** (create, edit every field, split/unsplit, bulk update, link/unlink transfers, review all, delete), **Spending Plan & Budget** (set/update monthly targets), **Categories & Category Groups** (create, edit, reorder, budget visibility, delete), **Recurring Bills & Subscriptions** (create, edit every field, delete), **Rules** (create, edit, apply, delete), **Accounts & Balances** (create, edit, close/reopen, reorder, log balance snapshots), and **Reports & Balance History**.
  - Added complete **OAuth 2.1** authorization (`/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, `/oauth/register`, `/oauth/authorize` with brute-force-protected Sol passcode consent screen, and `/oauth/token` with PKCE `S256` + rotating refresh tokens).
  - Added **Settings → AI & MCP** (`McpServerCard`) with an instant Enable/Disable kill switch, **Full Read & Write vs. Read-Only** toggle, optional Dynamic Client Registration toggle (defaults OFF for strict static credentials), 1-click Copy for MCP URL / Client ID / Client Secret / Passcode, credential rotation, session revocation, and a live Recent MCP Activity audit log.
  - Hard-blocks destructive or secret endpoints (`reset_data`, Plaid/Google/RapidAPI keys, raw SQLite export) from MCP access.

## 1.20.1
- **Clean, Deduplicated Quicken Simplifi Export Bundle & Mobile Viewport Zoom Fix:**
  - Removed the duplicate `Accounts_Full/` folder, duplicate `All_Accounts_Simplifi_Full.csv`, and mismatched extra columns (`Status`, `Account`) from the Simplifi export.
  - Every Simplifi transaction CSV (`All_Accounts_Transactions.csv`, `Accounts/<Account>_Transactions.csv`, `/api/export/simplifi.csv`, and Google Drive's `sol-simplifi-transactions-*.csv`) now uses the exact official 7-column Quicken Simplifi import template (`Date,Payee,Amount,Category,Tags,Notes,Check_No`, `M/D/YY`).
  - `simplifi.zip` now mirrors Monarch's clean layout with one file per account: `All_Accounts_Transactions.csv`, `Accounts/<Account>_Transactions.csv`, and `Balances/<Account>_Balances.csv` (`Date,Amount`, `M/D/YY`).
  - **Fixed Intermittent Mobile Zoom-Out on iOS Safari:** Replaced bare `1fr` CSS grid tracks (`minmax(auto, 1fr)`) with `minmax(0, 1fr)` on `.app-shell`, `.two-col-grid`, `.budget-sub-row`, and `.kpi-strip`, added `min-width: 0` on panels/grid children, and set `overflow-x: clip` on `html, body` so long transaction rows in `Transactions to Review` can never stretch the document width and force iOS Safari to zoom out.

## 1.20.0
- **Transactions UI Alignment, Transfer Auto-Categorization, Swipe Fix & Graph Scrubbing Fix:**
  - **Clean Mobile Transactions & Inspector Alignment:** Fixed iOS Safari `<input type="date">` overflow into the adjacent `Signed Amount ($)` field, upgraded `.form-grid` mobile stacking (`210px`) + dedicated `.form-grid-2` for compact Date/Amount pairs, gave `Account` and `Top Bill / Subscription Link` full width on mobile so nothing clips (`Everyda…`, `Payment To Acct…`), and cleaned up sub-tab labels to match Sol’s monochrome design language.
  - **Linked Transfers Default Category to `Transfer`:** Auto-linked and manually linked transfer pairs now automatically default both sides’ category to **Transfer** (replacing `Uncategorized` or misclassified `Other Income` while preserving explicit transfer subcategories like `Credit Card Payment`), including an automatic startup backfill for existing linked pairs. Checking **Mark as Transfer** in the Transaction Inspector also selects `Transfer` automatically.
  - **Fixed Transaction Swipe Bug:** Rebuilt `SwipeableTxRow` with a native non-passive axis-locked touch listener, synchronous offset tracking (eliminating stale-closure flick glitches), and an exact `204px` (`3 × 68px`) action tray with crisp monochrome `Cat`, `Split`, and `Hide` buttons so the left button is never half-clipped.
  - **Zero Drawer Interference on Graphs:** Excluded `[data-no-drawer-swipe]` chart surfaces (`BalanceHistoryChart` & `NetWorthChart`) from the left-edge hamburger drawer swipe so dragging across Investment, Zillow, and Net Worth graphs scrubs smoothly on mobile without opening the menu.

## 1.19.2
- **Daily-Only "Sync Daily Now" Button (No Unwanted 2FA Prompts):**
  - Updated **Sync All** (`Sync Daily Now` in **Settings → Accounts & Sync**, and `POST /api/sync/run` without `institution_id`) to only sync institutions/accounts set to **`daily`** cadence.
  - Institutions whose accounts are all `monthly` or `manual` (e.g. set that way because of 2FA) are skipped **before** calling Plaid, and inside mixed institutions only `daily` accounts are updated.
  - Clicking the individual **Sync** button on a specific bank card still lets you manually trigger a sync for that single bank on demand whenever you are ready for 2FA.

## 1.19.1
- **Quicken Simplifi Export Verified & Upgraded to Official Import Specs:**
  - **Exact 7-Column Transaction Template (Simplifi Article 4413430):** Upgraded `Accounts_Import_Template/<Account>_Simplifi_Import.csv` and `GET /api/export/simplifi.csv?mode=template` from the legacy 4-column header (`Date,Payee,Amount,Tags`) to Quicken Simplifi's exact 7-column import header (`Date,Payee,Amount,Category,Tags,Notes,Check_No`), preserving categories and notes on import.
  - **Exact `M/D/YY` Date Format:** Updated Simplifi import templates and historical balance CSVs to output `M/D/YY` (e.g. `11/28/26`, `1/1/22`) instead of 4-digit years, matching Quicken Simplifi's required import format.
  - **Per-Account Historical Balances in `simplifi.zip` (Simplifi Article 8912157):** Added `Balances/<Account>_Simplifi_Balances.csv` (`Date,Amount`, `M/D/YY`, plain signed decimal without `$` or commas) to the Simplifi ZIP bundle and added `GET /api/export/simplifi-balances.csv`, plus updated the Family Emergency Guide instructions.

## 1.19.0
- **Home Account & Group Reordering + Investment & Zillow Balance History Graphs:**
  - **Reorder Directly on Home (`Overview`):** Tap **Reorder** on the Home **Accounts** panel to move entire account type groups up/down (**Cash & Banking**, **Credit Cards**, **Investments & Retirement**, **Real Estate & Loans**) and reorder accounts within each type group. Persists across devices via `POST /api/accounts/group-order` and `POST /api/accounts/reorder` while keeping **Settings → Accounts** cleanly alphabetical by institution.
  - **Interactive Balance History Line Graphs (`Investments` & `Zillow`):** Tapping any Investment account, Zillow property, Real Estate/Asset account, or Balance-Only account from Home now opens a dedicated **Balance History** screen with a touch-and-mouse scrubbable line graph (`1M`, `3M`, `6M`, `YTD`, `1Y`, `ALL`), All-Time High/Low stats, recorded snapshots log, `+ Log Balance`, and Zillow `Refresh Zestimate` / property details.
  - **Combined Portfolio & Property Graphs:** Switch seamlessly between **All Investments (Combined)** (with a **Combined** total curve or **By Account** multi-line comparison) and individual investment accounts, plus **All Properties (Combined)** and individual Zillow property value graphs — also reachable directly via the `Graph ›` chip on Home group headers.
  - **1-Tap Daily Sync Upgrade:** If a Plaid-linked investment account is still set to `Monthly` sync, the Balance History screen offers a 1-tap **Enable Daily Sync** button so daily market balances are recorded automatically ($0 extra via Plaid).

## 1.18.0
- **Clean Account Organization (Home vs. Settings) & Mobile Header Fix:**
  - **Settings Grouped Alphabetically by Institution:** **Settings → Accounts & Sync** now groups connected accounts (Plaid & Zillow) alphabetically by institution (`Ally Bank`, `Bank of America`, `Chase`, `Zillow`, …) with accounts sorted A–Z inside each bank, followed by **Manual Accounts** and **Closed Accounts** cleanly separated at the bottom. Removed the conflicting flat `↑/↓` reorder arrows from Settings.
  - **Consistent Home Account Group Order:** Home’s **Accounts** panel always displays groups in canonical financial order (**Cash & Banking** → **Credit Cards** → **Investments & Retirement** → **Real Estate & Loans**), so properties never jump above credit cards.
  - **Fixed Mobile Topbar Title Truncation (`Ove…`):** Compacted the mobile month stepper (`Nov 2026` on phones, full `November 2026` on desktop) and tightened header spacing so `Overview` never truncates on iPhone.

## 1.17.0
- **Mobile Account Cards & Dark-Mode Polish:**
  - **Zero Crushed Account Names on Mobile:** Rebuilt Account Cards in **Settings → Accounts & Sync** so Row 1 shows only the compact reorder controls, the full account name, and the right-aligned balance (no buttons competing on the title line), Row 2 displays a clean single-line metadata strip (`Plaid` / `Zillow` / `Manual` badge + bank/mask + account type + sync cadence), and Row 3 holds clean `Edit` / `Close` / `Hide` (or `Reopen`) actions.
  - **Calm Collapsible Account Editor:** Tapping **Edit** on any account card expands a clean inset editor with full-width Account Name input, aligned 2-column controls, `N blocked · Reset`, and an explicit Hide/Delete button in the footer — letting 5+ accounts fit comfortably on an iPhone screen without accidental taps while scrolling.
  - **Responsive Connected Banks Cards:** Replaced the 5-column horizontal-scroll Plaid institutions table with clean stacked bank cards that fit mobile screens cleanly.
  - **Native iOS Dark Mode Form Controls & Crisp Monochrome Icons:** Added `color-scheme: light` / `color-scheme: dark` so iOS Safari date pickers (`Ignore Plaid Before`), select dropdowns, and scrollbars render properly in dark mode, aligned input/select heights (`38px`), and replaced the chunky yellow sun/moon emoji in the header with crisp monochrome SVG icons matching the menu, back arrow, and notification bell.

## 1.16.0
- **UI Polish, Motion Performance, Accessibility & React Hardening (8-Skill Pass):**
  - **Design System & Typography (`DESIGN.md` + `improve-ui` + `baseline-ui` + `frontend-design`):**
    - Added validated `DESIGN.md` documenting Sol’s full Light & Dark token system.
    - Fixed **19 undefined CSS variables** (`--border-subtle`, `--bg-surface`, `--accent-primary`, `--accent-primary-soft`, `--accent-positive`) and **6 unstyled `.pill` status chips** across Notifications, Google Drive Backups, Zillow Properties, CSV Account Setup, Import, and Settings so borders, accents, and badges render crisply in both Light and Dark mode.
    - Loaded true `Plus Jakarta Sans` weight `800` (eliminating synthetic faux-bolding on headings & KPIs) and dropped the unused `Instrument Serif` font request.
    - Upgraded layout heights to `100dvh` / `90dvh`, added iOS `env(safe-area-inset-top)` padding on mobile topbar, added `text-wrap: balance` / `pretty`, and unified z-index & easing token scales.
  - **Motion & Compositor Performance (`fixing-motion-performance` + `improve-animations`):**
    - Replaced all 5 `transition: all` declarations (`.filter-pill`, `.segmented`, `.inline-input`, `.dropzone`, and Category Donut slices) with explicit property transitions using shared `--ease-out` / `--ease-drawer` curves.
    - Converted Spending Plan & Dashboard progress bars (`PaceProgressBar`) from layout-thrashing `width` transitions to GPU-composited `transform: scaleX()`.
    - Removed static `will-change: transform` when sheets/drawers aren’t being dragged, added refined desktop modal entrance scale, subtle tap press feedback, and full `@media (prefers-reduced-motion: reduce)` support.
  - **Accessibility (`fixing-accessibility`):**
    - Upgraded `SheetModal` with `role="dialog"`, `aria-modal="true"`, `aria-labelledby`, keyboard `Tab`/`Shift+Tab` focus trap, initial focus handling, and automatic focus restoration on close.
    - Added keyboard navigation (`Enter`/`Space`) and `aria-label` / `aria-pressed` on `SwipeableTxRow` while fixing focusable buttons inside hidden swipe trays (`tabIndex` + dynamic `aria-hidden`).
    - Added `aria-label` on month stepper buttons, `aria-current="page"` on active nav items, `aria-hidden="true"` on decorative SVGs, and global `:focus-visible` outlines.
  - **React Correctness & Performance (`improve-react`):**
    - Fixed all 3 React 19 `no-impure-state-updater` errors (`App.jsx` `handleGoBack`, `useLeftDrawerSwipe.js`, `useEdgeSwipeBack.js`), added stale-fetch guards in `loadCoreData`, replaced index keys with stable split row IDs in `TransactionInspector.jsx`, switched bulk selection checks to `O(1)` `Set` lookups in `TransactionsView.jsx`, stabilized Google Drive device-flow polling intervals, and guarded numeric inputs when cleared.

## 1.15.0
- **Close & Reopen Accounts:** Added a **Close** action (and **Reopen** anytime) for every account in **Settings → Accounts & Sync** (`POST /api/accounts/{id}/close`, `POST /api/accounts/{id}/reopen`):
  - **Zeroes Balance Cleanly:** Records a `$0.00` balance snapshot on the close date so current Net Worth reflects `$0` while preserving all earlier pre-close historical Net Worth points.
  - **Stops All Syncs:** Completely blocks Plaid syncs (balances, added/modified/removed transactions — even on manual Sync All) and Zillow RapidAPI refreshes (and silences alerts for closed properties or all-closed Plaid banks).
  - **Keeps Full History:** Unlike hiding an account, all past transactions remain 100% included in **Spending Plan**, **Reports**, and **Transactions** (labeled `(Closed)` in account filter dropdowns).
  - **Removes from Emergency Guide & Active Views:** Automatically omits closed accounts from `00-START-HERE-Family-Financial-Guide.html`, `Accounts-Directory-*.csv`, Home Dashboard's Accounts panel, Monthly Balance Check-In, and Zillow Properties.
  - **1-Tap Reopen:** Restores the account's previous sync schedule and prior balance snapshot, brings it back into the Emergency Guide, and resumes syncing cleanly.

## 1.14.2
- **Fixed False "New Account" Suggestions on Visually Identical Account Names:** CSV account matching (transactions, balances, Account Setup, and Plaid auto-takeover) now normalizes Unicode smart punctuation and whitespace (`normalize_account_name_key`) — unifying iOS curly apostrophes/quotes (`’` → `'`), non-breaking spaces (`\u00a0`), double spaces, Unicode dashes (`–`/`—` → `-`), and zero-width characters so accounts with the same visible name always match automatically.

## 1.14.1
- **Simplified Bank Sync UI:** Removed the separate **+ Link Brokerage** button and renamed **+ Link Bank / Card** to **+ Add Bank** in **Settings → Accounts & Sync**.

## 1.14.0
- **Fixed Notification Bell for All RapidAPI/Zillow, Plaid & Google Drive Failures:**
  - **RapidAPI / Zillow Fix:** Fixed a SQLite transaction rollback bug on `POST /api/accounts/{id}/zillow-refresh` where raising HTTP 502 inside `with get_db()` rolled back `last_zestimate_error` before it committed. Wrong RapidAPI keys, 401/403/429 errors, and failed refreshes now persist immediately and turn the topbar bell red.
  - **Plaid Fix:** All Plaid API/key errors (`POST /api/plaid/link-token`, `POST /api/plaid/exchange`, `POST /api/sync/run`, `POST /api/institutions/{id}/mark-reauth-complete`) now commit cleanly to the alert feed in addition to per-institution 2FA / `ITEM_LOGIN_REQUIRED` / sync errors, and auto-clear once fixed.
  - **Google Drive Fix:** Failures during Google OAuth sign-in (`POST /api/gdrive/connect` with bad Client ID/Secret), device polling (`invalid_client` / `access_denied`), token refresh, snapshot listing, backup, and restore now all persist to Google Drive’s error state and light up the bell.
  - **Instant UI Reactivity:** Every integration call (success or error) now immediately notifies the topbar bell via `sol:alerts-dirty` (plus tab switch & window focus refresh) so the red badge appears instantaneously without reloading the page.

## 1.13.0
- **Create Accounts from CSV (Guided Setup Screen):** Upload a Monarch, Simplifi, or bank CSV (transactions or balance history) and confirm/create every missing account in one clean setup screen before importing:
  - **Smart Auto-Detection:** Automatically extracts account names, last-4 digits (`mask` like `(...4821)`), bank/provider names, account types (`Checking`, `Savings`, `Credit Card`, `Investment / Retirement`, `Loan / Mortgage`, `Real Estate / Asset`), tracking modes, owners, date ranges, and latest balances.
  - **Review & Customize Before Creating:** Uncheck closed or unwanted accounts, tweak any name/type/bank/last-4/tracking mode, and optionally toggle **Set "Ignore Plaid Before" to newest CSV date** across all accounts in 1 click. Even if you rename an account in the setup screen, Sol maps the CSV’s original account name to it cleanly so all rows import immediately.
  - **Available Everywhere You Need It:** Appears automatically inside both **Transactions CSV** and **Balance History CSV** previews whenever unknown accounts are detected, plus standalone **Setup Accounts from CSV…** / **Create from CSV…** buttons in **Import** and **Settings → Accounts & Sync**.

## 1.12.0
- **Manual Account → Plaid Takeover (Preserve Imports & Cutoff Date):** Set up all your manual accounts first, import your historical CSV transactions and balance history, set **Ignore Plaid Before** (`sync_start_date`), and then connect Plaid:
  - **Auto-Takeover on Initial Plaid Link:** When Plaid syncs an account that uniquely matches an unlinked manual account (by last-4 digits + account type, or exact name), Sol automatically takes over the manual account — preserving its name, order, imported history, balances, and **Ignore Plaid Before** cutoff date.
  - **1-Tap Attach Plaid / Take Over Manual (`POST /api/accounts/{id}/attach-plaid`):** If Plaid created a separate account (different bank name or mask), tap **Attach Plaid…** on any manual account (or **Take Over Manual…** on any Plaid account) to transfer the live Plaid connection onto your manual account, review or adjust the **Ignore Plaid Before** cutoff right in the modal, drop pre-cutoff Plaid rows, fuzzy-merge overlapping post-cutoff rows without duplicates, preserve imported balance dates, reparent bills/rules, and remove the duplicate Plaid shell.
- **Settings Clarity Pass:**
  - **Source-Aware Account Cards (`Plaid` / `Zillow` / `Manual`):** Each account now displays a clear source pill and only the controls relevant to it — Zillow properties show only Account Type and Zillow Refresh (zero Plaid wording, zero cutoff date, zero tracking dropdown); Manual accounts hide the confusing `"Manual (Plaid paused)"` schedule and clearly label **Ignore Plaid Before (When Linked)**.
  - **Plain-English Copy Across Settings:** Simplified Bank Sync (Plaid), Zillow Properties, Rules (added confirmation on delete + empty state), Merchants (added empty state), Categories, and Exports & Backups copy, and hid the local test simulator when real Plaid API keys are configured.

## 1.11.0
- **Dual-Location Google Drive Emergency Mirror (`In Case of Emergency`):** Every daily Google Drive backup now automatically pushes to **both**:
  1. Your 7-day rolling dated archive (`Sol Budget (Home Assistant)/YYYY-MM-DD/`), AND
  2. A dedicated always-latest folder (`Finances — In Case of Emergency`) containing `00-START-HERE-Family-Financial-Guide.html`, `Accounts-Directory-Latest.csv`, `Recurring-Bills-and-Subscriptions-Latest.csv`, `Monarch-Money-Export-Latest.zip`, `Quicken-Simplifi-Export-Latest.zip`, and `Sol-Full-Backup-Latest.backup` (always overwritten cleanly in place).
- **Drag-Once Support under Least-Privilege `drive.file`:** Sol tracks the Emergency folder by its permanent Google Drive folder ID — simply drag it once into your existing `Important Documents / In Case of Emergency` folder (and even rename it if you like), and Sol keeps updating it there automatically every single night with zero extra Google OAuth permissions.

## 1.10.0
- **Topbar Notification Bell for Plaid, RapidAPI (Zillow) & Google Drive Errors:** Added a compact notification bell icon in the header that turns **red with a live alert count badge** whenever:
  - Any **Plaid** bank needs 2FA / re-authentication (`ITEM_LOGIN_REQUIRED`) or hits a sync error,
  - Any **RapidAPI / Zillow** property fails to refresh (or has a missing RapidAPI key), or
  - **Google Drive** daily backup hits an auth/upload error or becomes overdue (>36 hours).
- Tapping the bell opens a swipe-to-dismiss **Notifications** sheet listing every active issue with a 1-tap jump straight to the right Settings section (`Accounts & Sync` or `Exports & Backups`) and a Dismiss option for clearable Zillow/Drive alerts.

## 1.9.0
- **Reorder Accounts & Change Account Type:** Every account card in **Settings → Accounts & Sync** now includes **↑ / ↓** reorder buttons (`POST /api/accounts/reorder`, persisted via `accounts.sort_order` across Dashboard, Check-In, and Settings), an **Account Type** selector (`Checking`, `Savings`, `Credit Card`, `Investment`, `Loan / Mortgage`, `Real Estate / Asset`), and an editable **Where Held (Bank / Provider)** field for non-Plaid accounts.
- **Family Financial Guide & Continuity Packet (Auto-Backed Up Daily to Google Drive):** Every daily Google Drive snapshot now includes 3 plain-English continuity files right at the top of the folder:
  - `00-START-HERE-Family-Financial-Guide.html` — Print-ready, zero-jargon guide with Net Worth summary, every account & where it is held, every recurring bill/subscription (highlighting manual-pay vs. autopay), monthly budget categories, and step-by-step instructions to seamlessly continue in **Monarch Money**, **Quicken Simplifi**, or **Sol**.
  - `Accounts-Directory-YYYY-MM-DD.csv` — Complete spreadsheet of all accounts, institutions, last 4 digits, types, owners, balances, and Zillow URLs.
  - `Recurring-Bills-and-Subscriptions-YYYY-MM-DD.csv` — Complete spreadsheet of all recurring bills/subscriptions, occurrence schedules, next due dates, monthly/annual costs, autopay status, and payment accounts.
- Also available on-demand anytime in **Settings → Exports & Backups** (view/print as PDF or download).

## 1.8.0
- **Zillow Property Tracking (`zillow-scraper-api2` via RapidAPI):** Add properties by ZPID or by pasting any Zillow URL right in **Settings → Accounts & Sync**. Tracks each property as an `asset` account (`balance_only`) so its live Zestimate automatically offsets your mortgage inside Net Worth — zero extra mortgage-linking required.
- **1-Call/Month Automated Zestimate Refresh:** Respects per-property monthly refresh schedule (default 1st of month, or manual-only) inside the nightly scheduler so it stays well within RapidAPI’s free tier, plus a 1-tap **Refresh Zestimate** button, **Rent Zestimate**, **Last Sold / Gain**, and a direct **Zillow ↗** link.
- **Encrypted Key Storage:** Save your RapidAPI key Fernet-encrypted right inside Sol’s UI or in the Home Assistant add-on Configuration tab (`rapidapi_key`).

## 1.7.0
- **Automated Daily Google Drive Backups (7-Day Rolling Retention):** Connects via Google OAuth Device Flow (`drive.file` least-privilege scope — reuses the exact same TVs & Limited Input Client ID & Secret as your Flight Tracker & OOOI Flight Logger add-ons). Runs automatically every night on schedule and keeps the newest 7 daily folders (`YYYY-MM-DD/`), moving older snapshots cleanly to Drive Trash.
- **Full `.backup` + Monarch & Simplifi CSV/ZIP Snapshots:** Every daily Drive snapshot saves all 5 files: the complete `sol-YYYY-MM-DD.backup` archive (consistent hot SQLite DB + `.secret_key` + SHA-256 `manifest.json`), Monarch full `.zip` & combined `.csv`, and Simplifi full `.zip` & combined `.csv`.
- **1-Tap Restore from Google Drive or Local `.backup` / `.db`:** Browse your Drive backup history right inside **Settings → Exports & Backups**, download local `.backup` archives anytime, and restore with automatic SQLite integrity checks and `.pre-restore` safety copies.

## 1.6.2
- **Safari-Safe Drawer Swipe:** You can now swipe right from anywhere in the left ~70% of the screen (or across the top header) to pull out the hamburger menu without touching iOS Safari's reserved 0–22px browser-back bezel. Automatically stays out of the way of swipeable transaction rows, horizontal pill rails, tables, and form inputs, and locks horizontal overscroll (`overscroll-behavior-x: none`).

## 1.6.1
- **Fixed Inconsistent / Broken Delete Buttons in Home Assistant Ingress:** Replaced all 11 native `window.confirm()` browser popups (which iOS Safari / Home Assistant iframes inconsistently suppress and silently return `false` for) with a dedicated in-app swipe-to-dismiss `ConfirmDialog` sheet. Every delete, merge, and reset action now responds reliably on the first tap.

## 1.6.0
- **Dedicated Recurring Tab & Flexible Occurrence Schedules:** New `Recurring` screen supporting weekly, every N weeks, monthly, every N months (quarterly, semi-annual), yearly, every N years, and exact picked calendar dates (`custom_dates`). Monthly budgets automatically calculate exact occurrences for each month so non-monthly bills only count in months they actually occur.
- **Pull-Out Left Hamburger Menu (No Bottom Bar):** Moved mobile navigation from the bottom tab bar to a top-left hamburger menu (`☰`) that also pulls out interactively by swiping right from the left edge (and closes by swiping left), freeing up the full bottom of the screen.
- **Compact Spending Plan & Zero Fixed/Flex:** Redesigned Spending Plan cards to be 3x more compact with zero wasted vertical space, fixed over-budget red formatting when spent exceeds $0 budget, and removed the Fixed vs Flex category/group distinction across the app.

## 1.5.0
- **Fixed Settings Blank Screen Crash:** Fixed `getGroupVisual` crashing with `NaN` index on custom/imported category groups (e.g., Monarch `Bills & Utilities` / `Financial & Taxes`) and added a global React `ErrorBoundary` so no screen can ever blank out.
- **Refined Calm Fintech UI:** Warm stone light theme & deep layered charcoal dark theme, tabular sans numerals, streamlined single-row mobile header (hiding month picker on Import/Settings), pill rails, progressive disclosure (collapsing Add Account / New Rule / Create Category forms until needed), and touch-friendly Account cards instead of cramped horizontal tables.
- **Decluttered Transactions Screen:** Monarch-style search bar + single horizontal filter rail (`All`, `Needs Review`, `Uncategorized`, collapsible `Dates` range strip, `Duplicates`), Filter & Add sheets, and 1-tap `Select All`.
- **Native Swipe Gestures:** Every popup/sheet (`SheetModal`) supports smooth interactive swipe-down and left-edge swipe-right dismissal with grab handles; left-edge swipe-back and iOS Safari browser history sync navigate back inside Sol instead of exiting the app.

## 1.4.0
- **Smart Cross-Source Matching (Plaid ↔ CSV ↔ Manual):** Both the CSV importer and Plaid sync now fuzzy-match existing transactions on the same account with identical amounts within ±4 days (preferring closest date & merchant similarity, 1-to-1) and record ID aliases in `transaction_aliases` so neither CSV imports nor Plaid syncs create duplicates.
- **CSV Enrichment Merge:** Importing a Monarch/Simplifi/bank CSV matches existing Plaid rows and brings over your clean merchant name, category, notes, tags, and reviewed state while keeping the Plaid bank link intact.
- **Find & Merge Duplicates Tool:** Built-in `🔍 Duplicates` scanner right on the Transactions page to clean up any existing duplicates in 1 click (keeps Plaid links, copies CSV details, remembers aliases).
- **Prevent Plaid Re-Importing Deleted or Older Transactions:** Deleting Plaid-synced transactions records their IDs in `deleted_external_tx_ids` so Plaid never recreates them; every account also has an **Ignore Plaid Before** cutoff date (`sync_start_date`) and an option to set that cutoff automatically after a CSV import.
- **Transactions Date Range Picker & Select All:** Filter transactions by `From` / `To` dates directly in the toolbar, with a 1-tap **Select All** button that selects every matching transaction across the date range (even beyond the first page) for bulk edit or delete.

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
