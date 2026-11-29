# Sol — Self-Hosted Household Budget App

**Sol** is a fast, self-hosted personal & household budget web app designed for two partners who want **"CSVs with great presentation and custom categories"** — with zero subscription lock-in, full CSV/SQLite portability, and native Home Assistant OS (HAOS) + Cloudflare Zero Trust deployment.

---

## Key Features

1. **Waterfall Household Budget (Top Bills + Group/Subcategory Budgets)**
   - **Top Section — Fixed Bills & Subscriptions:** Recurring bills and subscriptions (e.g., Mortgage, Electric, Internet, Netflix, Spotify) sit at the top, track paid vs. upcoming due dates, and subtract directly from monthly income.
   - **Lower Section — Category Groups & Subcategories:** Each category group (e.g., *Food* → *Groceries*, *Restaurants*, *Coffee*) can toggle between a single **Group Budget** or individual **Subcategory Budgets**, marked as either **Flex** or **Fixed** (no rollovers).
   - **Smart Bill Separation:** A recurring subscription like *Netflix* tagged under *Entertainment › Streaming & Subscriptions* is subtracted in Top Bills & Subscriptions and **never consumes space in your Entertainment budget bar below** — yet **still appears under Entertainment in Reports**!
2. **Modern Mobile-First Ledger (Monarch / Simplifi Workflows)**
   - **Touch Swipe Actions & Review Queue:** Swipe right to toggle **✓ Reviewed**, swipe left to **Categorize / Split / Hide**, or clear your **Needs Review** queue in one tap.
   - **Auto-Linked Cross-Account Transfers (`⇄`):** Automatically pairs opposite-sign transfers across distinct accounts within `±5` days, with **1-tap Unlink** (locked so future syncs/CSV imports never re-link them).
   - **Smart Enrichment, Brand Icons & Merchant Rules:** Strips POS noise (`SQ *VERVE COFFEE 0029` → `Verve Coffee`), renders 70+ brand monogram badges + corner category icons, auto-categorizes fallback merchants when no custom rule exists, and supports Merchant Renaming Rules + a Merchants Directory.
   - **Granular Hide Controls & Splits:** Independently **Hide from Budget** or **Hide from Reports**, split transactions across 2+ categories while preserving parent `external_tx_id` deduplication, and batch-edit via multi-select.
3. **Searchable Category & Cash-Flow Reports Explorer**
   - Full spending breakdown across Category Groups & Subcategories **including** recurring Bills & Subscriptions, interactive SVG Donut Ring, 12-month cash-flow bars, live search/account/group filters, clickable Top Merchants, and swipeable drill-down transactions.
4. **Zero-2FA Monthly Check-In & Deduplicated CSV Import/Export**
   - **30-Second Monthly Check-In:** Spreadsheet grid to update manual & balance-only accounts (401ks, mortgages, stubborn 2FA banks) and build a forward-filled **Net Worth** curve.
   - **CSV Importer:** Presets for Monarch, Simplifi, Chase, Amex (auto-flips positive charges), Capital One (Debit/Credit split), and generic CSVs. Uses a deterministic hash (`account_id + date + amount + normalized_merchant + occurrence_index`) so overlapping CSV uploads never duplicate rows while keeping genuine same-day identical purchases.
   - **1-Click Portability:** Export full `transactions.csv`, `balances.csv`, or an online consistent SQLite `.db` snapshot anytime.
5. **Strict Plaid Sync Guardrails**
   - Clean `SyncProvider` abstraction with `PlaidProvider` strictly scoped to `["transactions"]` or `["investments"]` (configurable via HAOS options or encrypted UI settings).
   - Uses `/transactions/sync` (with persisted cursor & pending-to-posted note/category preservation), `/investments/holdings/get`, and free `/accounts/get` ($0 cached daily balances).
   - **Hard-blocks** per-call fee endpoints (`/accounts/balance/get`, `/transactions/refresh`, `/investments/refresh`) and protects your **10-Item Lifetime Trial cap** via duplicate-institution checks and **Plaid Link Update Mode**.

---

## Repository Layout

```text
Sol/
├── repository.yaml              # HAOS GitHub Add-on Repository manifest
├── README.md
└── sol/                         # Home Assistant OS Add-on (also copyable to /addons/sol)
    ├── config.yaml              # Exposes port 8000, persists /data/budget.db
    ├── Dockerfile               # Single container: built React PWA + FastAPI + scheduler
    ├── run.sh                   # Reads /data/options.json & starts Uvicorn
    ├── DOCS.md                  # In-app Home Assistant documentation tab
    ├── backend/                 # Python 3.12 FastAPI + SQLite WAL + pytest suite
    └── frontend/                # Vite + React + Vanilla CSS + PWA manifest/icons
```

---

## Deployment on Home Assistant OS (HAOS)

### Option A: 1-Click Install from GitHub (Recommended)
1. In Home Assistant, go to **Settings → Add-ons → Add-on Store → ⋮ (top right) → Repositories**.
2. Add `https://github.com/eblatner-arch/Sol` (if private, use a local clone in Option B or an authenticated URL).
3. Click **Sol Household Budget → Install → Start**.
4. SQLite data (`budget.db`) and the Fernet credential encryption key (`.secret_key`) live in `/data` and are automatically included in HAOS full & partial backups.

### Option B: Local Add-on Folder (`/addons/sol`)
1. Copy the `sol/` directory to `/addons/sol/` on your Home Assistant OS host (via Samba or SSH add-on).
2. In **Settings → Add-ons → Add-on Store → ⋮ → Check for updates**, select **Sol Household Budget** under *Local add-ons*, click **Install**, and **Start**.

---

## Cloudflare Tunnel + Zero Trust Access Setup

Run a single **[Cloudflared add-on](https://github.com/brenner-tobias/addon-cloudflared)** on HAOS and configure your **Public Hostnames** in the Cloudflare Zero Trust Dashboard:

- `budget.yourdomain.com` → `http://<haos-lan-ip>:8000` *(Sol Household Budget)*
- `app1.yourdomain.com` → `http://<haos-lan-ip>:8099` *(Existing HAOS app 1)*
- `app2.yourdomain.com` → `http://<haos-lan-ip>:8199` *(Existing HAOS app 2)*

> **Important Guardrails:**
> - **Never use `localhost`** in Cloudflared target URLs — inside the Cloudflared container, `localhost` refers to Cloudflared itself rather than sibling HAOS add-ons. Use your HAOS LAN IP (`http://192.168.x.x:8000`) or internal add-on hostname.
> - Create **one reusable Cloudflare Zero Trust Access policy** (Google or Email OTP) allowing **only your two household email addresses**, and attach it to `budget.yourdomain.com` (and your `8099`/`8199` web apps).
> - **Do not** place browser-based Cloudflare Access in front of your main Home Assistant URL if you use the Home Assistant Companion mobile app.

### Mobile PWA Setup (Zero VPN)
Once `https://budget.yourdomain.com` is live behind Cloudflare Access:
- **iOS (Safari):** Open `https://budget.yourdomain.com`, sign in once via Cloudflare Access, tap **Share → Add to Home Screen**.
- **Android (Chrome):** Open `https://budget.yourdomain.com`, tap **⋮ → Install app / Add to Home screen**.

---

## Local Development & Running Tests

```bash
# 1. Backend setup & unit tests
python3 -m venv .venv
source .venv/bin/activate
pip install -r sol/backend/requirements.txt
pytest -v

# 2. Frontend build (or dev server)
cd sol/frontend
npm install
npm run build
cd ../..

# 3. Start single-server app on http://localhost:8000
uvicorn sol.backend.main:app --host 0.0.0.0 --port 8000
```