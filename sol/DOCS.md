# Sol — Self-Hosted Household Budget (HAOS Add-on)

Sol is a lightweight, zero-lock-in household budget app backed by a single SQLite database (`/data/budget.db`) automatically included in Home Assistant OS backups.

## Add-on Configuration Options

| Option | Description | Default |
| :--- | :--- | :--- |
| `plaid_client_id` | Optional Plaid Client ID (leave blank to use CSV + manual check-in only) | `""` |
| `plaid_secret` | Optional Plaid Secret (Production or Sandbox) | `""` |
| `plaid_env` | `production` (Trial / Pay-As-You-Go) or `sandbox` | `production` |
| `sync_enabled` | Run nightly automatic background sync | `true` |
| `sync_hour` | Hour (0–23) for nightly sync | `3` |
| `sync_minute` | Minute (0–59) for nightly sync | `17` |
| `timezone` | Local timezone for date boundaries & sync schedule | `America/Los_Angeles` |

## Remote Access via Cloudflare Tunnel + Zero Trust Access

1. In Home Assistant, open **Sol Household Budget → Info** and note the add-on's **Hostname** (it looks like `xxxxxxxx-sol`).
2. In the **Cloudflare Zero Trust Dashboard → Networks → Tunnels**, add a **Public Hostname** to your existing HAOS Cloudflared tunnel:
   - `budget.yourdomain.com` → `http://<addon-hostname>:8000` *(e.g. `http://xxxxxxxx-sol:8000` — do **not** use `localhost`, which points inside the Cloudflared container itself)*
   - Host LAN port `8000/tcp` is disabled by default (local access uses Home Assistant **Ingress** behind HAOS login); if you prefer routing via `http://<haos-lan-ip>:8000`, you can optionally re-enable port `8000` under **Sol → Network**.
3. Under **Access → Applications**, create a Self-Hosted application for `budget.yourdomain.com` using a reusable policy allowing **only your two household email addresses** (Google or Email OTP).
   - **Important:** Do **not** attach browser-based Cloudflare Access in front of your main Home Assistant URL if you use the Home Assistant Companion mobile app.
4. On iOS (Safari → Share → **Add to Home Screen**) or Android (Chrome → **Install App**), add `https://budget.yourdomain.com` to both phones for one-tap access with zero VPN toggling.
