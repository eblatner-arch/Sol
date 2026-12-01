import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import httpx

_CACHE_TTL_OK_SECONDS = 3600.0
_CACHE_TTL_ERR_SECONDS = 900.0
_CACHE: Dict[str, Tuple[float, Dict[str, Optional[float]]]] = {}

_VALID_TICKER_RE = re.compile(r"^[A-Z0-9.-]{1,6}$")
_MONEY_MARKET_RE = re.compile(r"^[A-Z]{3}XX$")
_EMPTY_RETURNS: Dict[str, Optional[float]] = {
    "1D": None,
    "1M": None,
    "YTD": None,
    "1Y": None,
}


def clear_ticker_returns_cache() -> None:
    _CACHE.clear()


def _is_eligible_public_ticker(symbol: str) -> bool:
    s = (symbol or "").strip().upper()
    if not s or " " in s:
        return False
    if not _VALID_TICKER_RE.match(s):
        return False
    if _MONEY_MARKET_RE.match(s):
        return False
    return True


def _compute_period_returns(
    dates: List[date], closes: List[float]
) -> Dict[str, Optional[float]]:
    out = dict(_EMPTY_RETURNS)
    pairs = sorted(
        ((d, float(c)) for d, c in zip(dates, closes) if c is not None and c > 0),
        key=lambda item: item[0],
    )
    if len(pairs) < 2:
        return out

    # Deduplicate same-date points keeping the latest entry
    deduped: List[Tuple[date, float]] = []
    for d, c in pairs:
        if deduped and deduped[-1][0] == d:
            deduped[-1] = (d, c)
        else:
            deduped.append((d, c))

    if len(deduped) < 2:
        return out

    last_date, last_close = deduped[-1]

    def _pct(base_close: Optional[float]) -> Optional[float]:
        if base_close is None or base_close <= 0:
            return None
        return round(((last_close - base_close) / base_close) * 100.0, 1)

    # 1D: vs previous trading day
    out["1D"] = _pct(deduped[-2][1])

    # 1M: vs latest trading day <= last_date - 30 days
    target_1m = last_date - timedelta(days=30)
    base_1m = next((c for d, c in reversed(deduped[:-1]) if d <= target_1m), None)
    out["1M"] = _pct(base_1m)

    # YTD: vs latest trading day in prior calendar year
    base_ytd = next((c for d, c in reversed(deduped[:-1]) if d.year < last_date.year), None)
    out["YTD"] = _pct(base_ytd)

    # 1Y: vs latest trading day <= last_date - 365 days
    target_1y = last_date - timedelta(days=365)
    base_1y = next((c for d, c in reversed(deduped[:-1]) if d <= target_1y), None)
    out["1Y"] = _pct(base_1y)

    return out


def _parse_yahoo_chart_payload(payload: Dict[str, Any]) -> Dict[str, Optional[float]]:
    result_list = ((payload or {}).get("chart") or {}).get("result") or []
    if not result_list or not isinstance(result_list[0], dict):
        return dict(_EMPTY_RETURNS)
    series = result_list[0]
    timestamps = series.get("timestamp") or []
    indicators = series.get("indicators") or {}

    adj_list = indicators.get("adjclose") or []
    quote_list = indicators.get("quote") or []
    raw_closes: List[Any] = []
    if adj_list and isinstance(adj_list[0], dict) and adj_list[0].get("adjclose"):
        raw_closes = adj_list[0]["adjclose"]
    elif quote_list and isinstance(quote_list[0], dict) and quote_list[0].get("close"):
        raw_closes = quote_list[0]["close"]

    if not timestamps or not raw_closes:
        return dict(_EMPTY_RETURNS)

    dates: List[date] = []
    closes: List[float] = []
    for ts, close_val in zip(timestamps, raw_closes):
        if ts is None or close_val is None:
            continue
        try:
            c_num = float(close_val)
            if c_num <= 0:
                continue
            d_val = datetime.fromtimestamp(int(ts), tz=timezone.utc).date()
        except Exception:
            continue
        dates.append(d_val)
        closes.append(c_num)

    return _compute_period_returns(dates, closes)


def _fetch_single_ticker(
    symbol: str, http_client: Optional[httpx.Client] = None
) -> Dict[str, Optional[float]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='.-')}?range=2y&interval=1d"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        if http_client is not None:
            resp = http_client.get(url, headers=headers, timeout=6.0)
        else:
            with httpx.Client(timeout=6.0) as client:
                resp = client.get(url, headers=headers)
        if resp.status_code >= 400:
            return dict(_EMPTY_RETURNS)
        data = resp.json()
        return _parse_yahoo_chart_payload(data)
    except Exception:
        return dict(_EMPTY_RETURNS)


def get_ticker_returns(
    tickers: Iterable[str], http_client: Optional[httpx.Client] = None
) -> Dict[str, Dict[str, Optional[float]]]:
    cleaned: List[str] = []
    seen = set()
    for raw in tickers:
        sym = (raw or "").strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        if _is_eligible_public_ticker(sym):
            cleaned.append(sym)
        if len(cleaned) >= 40:
            break

    now = time.monotonic()
    out: Dict[str, Dict[str, Optional[float]]] = {}
    to_fetch: List[str] = []

    for sym in cleaned:
        cached = _CACHE.get(sym)
        if cached is not None:
            exp_ts, val = cached
            if now < exp_ts:
                out[sym] = dict(val)
                continue
        to_fetch.append(sym)

    if to_fetch:
        fetched: Dict[str, Dict[str, Optional[float]]] = {}
        if http_client is not None or len(to_fetch) == 1:
            for sym in to_fetch:
                fetched[sym] = _fetch_single_ticker(sym, http_client=http_client)
        else:
            with ThreadPoolExecutor(max_workers=min(6, len(to_fetch))) as pool:
                futures = {sym: pool.submit(_fetch_single_ticker, sym) for sym in to_fetch}
                for sym, fut in futures.items():
                    try:
                        fetched[sym] = fut.result()
                    except Exception:
                        fetched[sym] = dict(_EMPTY_RETURNS)

        done_at = time.monotonic()
        for sym, vals in fetched.items():
            has_any = any(v is not None for v in vals.values())
            ttl = _CACHE_TTL_OK_SECONDS if has_any else _CACHE_TTL_ERR_SECONDS
            _CACHE[sym] = (done_at + ttl, dict(vals))
            out[sym] = dict(vals)

    return out
