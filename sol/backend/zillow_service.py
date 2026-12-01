"""
Zillow Property Valuation integration via RapidAPI (`zillow-scraper-api2`).

Tracks a household property as a standard `asset` account (`tracking_mode = 'balance_only'`)
so its Zestimate automatically balances against your mortgage loan inside Net Worth.
Defaults to `sync_cadence = 'weekly'` (~4 API calls per month, well under the 20/mo
RapidAPI limit), plus 1-tap manual refresh anytime.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import Settings, get_settings
from .sync_service import should_write_account_update

logger = logging.getLogger("sol.zillow")

HttpFn = Callable[[str, str, Optional[Dict[str, str]], int], Tuple[int, bytes]]

_ZPID_IN_URL_RE = re.compile(r"/(\d{5,15})_zpid", re.IGNORECASE)
_ZPID_QUERY_RE = re.compile(r"[?&]zpid=(\d{5,15})", re.IGNORECASE)
_ZPID_DIGITS_RE = re.compile(r"^\d{5,15}$")


class ZillowApiError(RuntimeError):
    pass


def extract_zpid(raw: Optional[str]) -> str:
    """
    Accepts either a numeric ZPID (e.g. '39075378') or a Zillow property URL
    (e.g. 'https://www.zillow.com/homedetails/39075378_zpid/') and returns the clean ZPID string.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("Enter a Zillow ZPID (e.g. 39075378) or paste a Zillow property URL.")
    if _ZPID_DIGITS_RE.match(text):
        return text
    m = _ZPID_IN_URL_RE.search(text)
    if m:
        return m.group(1)
    m = _ZPID_QUERY_RE.search(text)
    if m:
        return m.group(1)
    digits = re.findall(r"\d{6,15}", text)
    if len(digits) == 1:
        return digits[0]
    raise ValueError(
        "Could not find a ZPID in that input. Paste a Zillow URL (containing /12345678_zpid/) or the numeric ZPID."
    )


def _default_http(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 25,
) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body).get("message") or body[:220]
        except Exception:
            msg = body[:220]
        if exc.code in (401, 403):
            raise ZillowApiError(
                f"RapidAPI authorization error (HTTP {exc.code}): {msg}. "
                "Verify your RapidAPI key and subscription to zillow-scraper-api2."
            ) from exc
        if exc.code == 429:
            raise ZillowApiError("RapidAPI monthly/rate quota exceeded (HTTP 429).") from exc
        raise ZillowApiError(f"Zillow API error (HTTP {exc.code}): {msg}") from exc
    except Exception as exc:
        raise ZillowApiError(f"Zillow request failed: {exc}") from exc


def fetch_zillow_property(
    zpid: str,
    settings: Optional[Settings] = None,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    """
    Calls `GET https://{host}/v1/zillow/property?zpid={zpid}` (1 API call)
    and returns normalized Zestimate + property metadata.
    """
    s = settings or get_settings()
    clean_zpid = extract_zpid(zpid)
    api_key = s.rapidapi_key.strip()
    host = (s.rapidapi_zillow_host or "zillow-scraper-api2.p.rapidapi.com").strip()
    if not api_key:
        raise ZillowApiError(
            "RapidAPI key not configured. Add your RapidAPI key in Settings → Accounts & Sync (or in the HA add-on Configuration tab)."
        )

    url = f"https://{host}/v1/zillow/property?{urllib.parse.urlencode({'zpid': clean_zpid})}"
    fn = http_fn or _default_http
    _, body = fn(
        "GET",
        url,
        {
            "x-rapidapi-host": host,
            "x-rapidapi-key": api_key,
            "Accept": "application/json",
        },
        25,
    )

    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise ZillowApiError("Zillow API returned invalid JSON.") from exc

    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        raise ZillowApiError("Unexpected Zillow API response shape.")

    prop = data.get("property") if isinstance(data.get("property"), dict) else data
    addr = data.get("address") if isinstance(data.get("address"), dict) else {}

    zestimate_raw = prop.get("zestimate")
    price_raw = prop.get("price")
    val_raw = zestimate_raw if zestimate_raw is not None else price_raw
    if val_raw is None:
        raise ZillowApiError(f"Zillow did not return a Zestimate or price for ZPID {clean_zpid}.")

    zestimate = round(float(val_raw), 2)
    rent_zestimate = round(float(prop["rent_zestimate"]), 2) if prop.get("rent_zestimate") is not None else None
    last_sold_price = round(float(prop["last_sold_price"]), 2) if prop.get("last_sold_price") is not None else None

    street = (prop.get("street_address") or addr.get("street_address") or "").strip()
    city = (prop.get("city") or addr.get("city") or "").strip()
    state = (prop.get("state") or addr.get("state") or "").strip()
    zipcode = str(prop.get("zipcode") or addr.get("zipcode") or "").strip()
    city_state_zip = " ".join(p for p in [f"{city}," if city and state else city, state, zipcode] if p).strip()
    full_address = ", ".join(p for p in [street, city_state_zip] if p)

    zillow_url = (data.get("url") or f"https://www.zillow.com/homedetails/{clean_zpid}_zpid/").strip()

    return {
        "zpid": clean_zpid,
        "zillow_url": zillow_url,
        "zestimate": zestimate,
        "rent_zestimate": rent_zestimate,
        "last_sold_price": last_sold_price,
        "address": full_address,
        "street_address": street,
        "property_type": prop.get("property_type") or prop.get("home_type"),
        "bedrooms": prop.get("bedrooms"),
        "bathrooms": prop.get("bathrooms"),
        "living_area": prop.get("living_area") or prop.get("living_area_value"),
        "year_built": prop.get("year_built"),
        "fetched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }


def parse_property_meta(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def sync_zillow_account(
    conn: sqlite3.Connection,
    account_id: int,
    settings: Optional[Settings] = None,
    today: Optional[date] = None,
    force: bool = False,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
    if not row:
        raise ValueError(f"Account {account_id} not found.")
    acct = dict(row)
    if acct.get("is_closed"):
        return {
            "account_id": int(account_id),
            "name": acct["name"],
            "zpid": (acct.get("zillow_zpid") or "").strip() or None,
            "status": "skipped_closed",
            "reason": "Account is closed; Zillow sync is paused until reopened.",
        }
    zpid = (acct.get("zillow_zpid") or "").strip()
    if not zpid:
        return {"account_id": int(account_id), "status": "skipped", "reason": "No Zillow ZPID configured"}

    d = today or date.today()
    today_str = d.isoformat()
    cur_month = d.strftime("%Y-%m")

    if not force and not should_write_account_update(acct, today=d):
        return {
            "account_id": int(account_id),
            "name": acct["name"],
            "zpid": zpid,
            "status": "skipped_cadence",
            "reason": "Not due for refresh today based on sync_cadence / sync_day.",
        }

    meta = parse_property_meta(acct.get("property_meta"))
    try:
        info = fetch_zillow_property(zpid, settings=settings, http_fn=http_fn)
    except Exception as exc:
        meta["last_zestimate_error"] = str(exc)[:240]
        conn.execute(
            "UPDATE accounts SET property_meta = ? WHERE id = ?",
            (json.dumps(meta), int(account_id)),
        )
        raise

    meta.update(
        {
            "address": info["address"] or meta.get("address"),
            "street_address": info["street_address"] or meta.get("street_address"),
            "property_type": info["property_type"] or meta.get("property_type"),
            "bedrooms": info["bedrooms"] if info["bedrooms"] is not None else meta.get("bedrooms"),
            "bathrooms": info["bathrooms"] if info["bathrooms"] is not None else meta.get("bathrooms"),
            "living_area": info["living_area"] if info["living_area"] is not None else meta.get("living_area"),
            "year_built": info["year_built"] if info["year_built"] is not None else meta.get("year_built"),
            "last_sold_price": info["last_sold_price"] if info["last_sold_price"] is not None else meta.get("last_sold_price"),
            "rent_zestimate": info["rent_zestimate"] if info["rent_zestimate"] is not None else meta.get("rent_zestimate"),
            "zestimate": info["zestimate"],
            "last_zestimate_at": info["fetched_at"],
            "last_zestimate_error": None,
        }
    )

    conn.execute(
        """
        INSERT INTO account_balances (
            account_id, balance_date, current_balance, available_balance, credit_limit, source
        ) VALUES (?, ?, ?, NULL, NULL, 'zillow')
        ON CONFLICT(account_id, balance_date) DO UPDATE SET
            current_balance = excluded.current_balance,
            source = 'zillow'
        """,
        (int(account_id), today_str, float(info["zestimate"])),
    )
    conn.execute(
        """
        UPDATE accounts
        SET zillow_url = ?, property_meta = ?, last_written_month = ?, last_written_date = ?
        WHERE id = ?
        """,
        (info["zillow_url"], json.dumps(meta), cur_month, today_str, int(account_id)),
    )

    return {
        "account_id": int(account_id),
        "name": acct["name"],
        "zpid": info["zpid"],
        "zillow_url": info["zillow_url"],
        "zestimate": info["zestimate"],
        "rent_zestimate": info["rent_zestimate"],
        "last_sold_price": info["last_sold_price"],
        "balance_date": today_str,
        "property_meta": meta,
        "status": "ok",
    }


def sync_all_zillow_accounts(
    conn: sqlite3.Connection,
    settings: Optional[Settings] = None,
    today: Optional[date] = None,
    force: bool = False,
    http_fn: Optional[HttpFn] = None,
) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id FROM accounts WHERE zillow_zpid IS NOT NULL AND TRIM(zillow_zpid) != '' AND COALESCE(is_closed, 0) = 0 ORDER BY id ASC"
    ).fetchall()
    results: List[Dict[str, Any]] = []
    for r in rows:
        try:
            results.append(
                sync_zillow_account(
                    conn,
                    int(r["id"]),
                    settings=settings,
                    today=today,
                    force=force,
                    http_fn=http_fn,
                )
            )
        except Exception as exc:
            logger.warning("Zillow sync failed for account %s: %s", r["id"], exc)
            results.append({"account_id": int(r["id"]), "status": "error", "error": str(exc)})
    return results
