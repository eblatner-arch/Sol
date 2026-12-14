from datetime import datetime, timedelta, timezone, tzinfo
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger("sol.plaid")

from ..config import Settings, get_settings
from .base import (
    NormalizedAccount,
    NormalizedHolding,
    NormalizedTransaction,
    ProviderSyncResult,
    SyncProvider,
)


class PlaidBillingGuardrailError(RuntimeError):
    """Raised if code ever attempts to call a per-call paid Plaid endpoint or forbidden product."""


class PlaidApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        error_code: Optional[str] = None,
        error_type: Optional[str] = None,
        error_code_reason: Optional[str] = None,
        suggested_action: Optional[str] = None,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.error_type = error_type
        self.error_code_reason = error_code_reason
        self.suggested_action = suggested_action


# STRICT PLAID BILLING GUARDRAILS (Spec Section 3):
# NEVER permit /accounts/balance/get ($0.10/call), /transactions/refresh ($0.12/call),
# /investments/refresh ($0.12/call), Auth ($1.50), Identity ($1.50), Liabilities ($0.20/mo),
# or Recurring Transactions ($0.15/mo).
ALLOWED_PLAID_ENDPOINTS = frozenset(
    {
        "/link/token/create",
        "/item/public_token/exchange",
        "/item/get",                # Free ($0) endpoint for sync health & OAuth consent expiration
        "/transactions/sync",
        "/investments/holdings/get",
        "/accounts/get",
        "/institutions/get_by_id",  # Free ($0) metadata endpoint for official bank logos & colors
        "/institutions/search",     # Free ($0) metadata endpoint for matching manual bank logos
    }
)

FORBIDDEN_PLAID_ENDPOINTS = frozenset(
    {
        "/accounts/balance/get",
        "/transactions/refresh",
        "/investments/refresh",
        "/transactions/enrich",
        "/auth/get",
        "/identity/get",
        "/liabilities/get",
        "/transactions/recurring/get",
        "/item/remove",  # Explicit opt-in only via allow_item_remove=True in remove_item()
    }
)

ALLOWED_PLAID_PRODUCTS = frozenset({"transactions", "investments"})
REAUTH_ERROR_CODES = frozenset(
    {
        "ITEM_LOGIN_REQUIRED",
        "PENDING_EXPIRATION",
        "PENDING_DISCONNECT",
        "USER_PERMISSION_REVOKED",
        "USER_SETUP_REQUIRED",
        "ITEM_LOCKED",
        "PASSWORD_RESET_REQUIRED",
        "ACCESS_NOT_GRANTED",
        "ADDITIONAL_CONSENT_REQUIRED",
        "INVALID_CREDENTIALS",
        "INVALID_MFA",
        "INVALID_OTP",
        "INVALID_UPDATED_USERNAME",
        "INSUFFICIENT_CREDENTIALS",
    }
)


def map_plaid_account_type(plaid_type: str, plaid_subtype: Optional[str]) -> str:
    t = (plaid_type or "").lower()
    st = (plaid_subtype or "").lower()
    if t == "depository":
        if "saving" in st or "money market" in st or "cd" in st or "hsa" in st:
            return "savings"
        return "checking"
    if t == "credit":
        return "credit"
    if t == "investment" or t == "brokerage":
        return "investment"
    if t == "loan":
        return "loan"
    return "asset"


def normalize_plaid_balance(raw_current: Optional[float], account_type: str) -> Optional[float]:
    if raw_current is None:
        return None
    val = float(raw_current)
    # Plaid reports credit card and loan owed balances as positive numbers.
    # Sol schema stores liabilities/credit owed as negative numbers for accurate Net Worth!
    if account_type in ("credit", "loan"):
        return round(-val, 2) if val != 0 else 0.0
    return round(val, 2)


def _normalize_plaid_account(acct: Dict[str, Any]) -> NormalizedAccount:
    acct_type = map_plaid_account_type(acct.get("type", ""), acct.get("subtype"))
    balances = acct.get("balances") or {}
    norm_current = normalize_plaid_balance(balances.get("current"), acct_type)
    avail_raw = balances.get("available")
    limit_raw = balances.get("limit")
    return NormalizedAccount(
        external_account_id=acct["account_id"],
        name=acct.get("name") or acct.get("official_name") or "Account",
        official_name=acct.get("official_name"),
        mask=acct.get("mask"),
        account_type=acct_type,
        current_balance=norm_current,
        available_balance=round(float(avail_raw), 2) if avail_raw is not None else None,
        credit_limit=round(float(limit_raw), 2) if limit_raw is not None else None,
    )


def _merge_normalized_account(
    existing: Optional[NormalizedAccount],
    incoming: NormalizedAccount,
) -> NormalizedAccount:
    """
    Merges an incoming account snapshot with a previously collected snapshot for the same
    account_id without overwriting non-null numeric balance fields with None.
    """
    if existing is None:
        return incoming
    return NormalizedAccount(
        external_account_id=incoming.external_account_id,
        name=incoming.name or existing.name,
        official_name=incoming.official_name or existing.official_name,
        mask=incoming.mask or existing.mask,
        account_type=incoming.account_type or existing.account_type,
        current_balance=(
            incoming.current_balance
            if incoming.current_balance is not None
            else existing.current_balance
        ),
        available_balance=(
            incoming.available_balance
            if incoming.available_balance is not None
            else existing.available_balance
        ),
        credit_limit=(
            incoming.credit_limit
            if incoming.credit_limit is not None
            else existing.credit_limit
        ),
    )


def normalize_plaid_tx_amount(plaid_amount: float) -> float:
    # Plaid convention: positive = outflow/expense, negative = inflow/deposit/refund.
    # Sol convention: negative = outflow/expense, positive = inflow/deposit!
    flipped = round(-float(plaid_amount), 2)
    return 0.0 if flipped == 0.0 else flipped


_INTERMEDIARY_COUNTERPARTY_TYPES = frozenset(
    {"marketplace", "payment_app", "payment_terminal"}
)


def extract_plaid_tx_metadata(
    raw_payload: Any,
    merchant_clean: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """
    Extracts free ($0) merchant logo URL, website, intermediary counterparty
    (e.g. DoorDash, PayPal, Square), and payment_channel from a Plaid transaction payload.
    """
    empty: Dict[str, Optional[str]] = {
        "merchant_logo_url": None,
        "merchant_website": None,
        "counterparty_name": None,
        "payment_channel": None,
    }
    if not raw_payload:
        return empty
    ptx: Any = raw_payload
    if isinstance(raw_payload, str):
        stripped = raw_payload.strip()
        if not stripped.startswith("{"):
            return empty
        try:
            ptx = json.loads(stripped)
        except Exception:
            return empty
    if not isinstance(ptx, dict):
        return empty

    counterparties = [
        cp for cp in (ptx.get("counterparties") or []) if isinstance(cp, dict)
    ]

    logo_url = (ptx.get("logo_url") or "").strip() or None
    if not logo_url:
        for cp in counterparties:
            if (cp.get("type") or "").strip().lower() == "merchant":
                cp_logo = (cp.get("logo_url") or "").strip()
                if cp_logo:
                    logo_url = cp_logo
                    break
    if not logo_url:
        for cp in counterparties:
            cp_logo = (cp.get("logo_url") or "").strip()
            if cp_logo:
                logo_url = cp_logo
                break

    website = (ptx.get("website") or "").strip() or None
    if not website:
        for cp in counterparties:
            cp_site = (cp.get("website") or "").strip()
            if cp_site:
                website = cp_site
                break

    merchant_ref = (
        merchant_clean
        or ptx.get("merchant_name")
        or ptx.get("name")
        or ""
    ).strip().lower()
    counterparty_name: Optional[str] = None
    for cp in counterparties:
        cp_type = (cp.get("type") or "").strip().lower()
        cp_name = (cp.get("name") or "").strip()
        if cp_type in _INTERMEDIARY_COUNTERPARTY_TYPES and cp_name:
            if not merchant_ref or cp_name.lower() not in merchant_ref:
                counterparty_name = cp_name
                break

    raw_channel = (ptx.get("payment_channel") or "").strip().lower()
    payment_channel = raw_channel or None

    return {
        "merchant_logo_url": logo_url,
        "merchant_website": website,
        "counterparty_name": counterparty_name,
        "payment_channel": payment_channel,
    }


_INSTITUTION_STATUS_ERROR_CODES = frozenset(
    {
        "INSTITUTION_DOWN",
        "INSTITUTION_NOT_RESPONDING",
        "INSTITUTION_NOT_AVAILABLE",
        "PLANNED_MAINTENANCE",
        "INTERNAL_SERVER_ERROR",
        "INSTITUTION_NO_LONGER_SUPPORTED",
    }
)


def _parse_plaid_iso_utc(raw_ts: Optional[str]) -> Optional[datetime]:
    val = (raw_ts or "").strip()
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _market_tz() -> tzinfo:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/New_York")
    except Exception:
        return timezone(timedelta(hours=-5))


def elapsed_weekday_seconds(start_utc: datetime, end_utc: datetime) -> float:
    s_dt = start_utc if start_utc.tzinfo is not None else start_utc.replace(tzinfo=timezone.utc)
    e_dt = end_utc if end_utc.tzinfo is not None else end_utc.replace(tzinfo=timezone.utc)
    if e_dt <= s_dt:
        return 0.0
    tz = _market_tz()
    s_local = s_dt.astimezone(tz)
    e_local = e_dt.astimezone(tz)
    start_ts = s_dt.timestamp()
    end_ts = e_dt.timestamp()
    total = 0.0
    cur_date = s_local.date()
    end_date = e_local.date()
    while cur_date <= end_date:
        if cur_date.weekday() < 5:
            day_start = datetime(cur_date.year, cur_date.month, cur_date.day, 0, 0, 0, tzinfo=tz)
            next_d = cur_date + timedelta(days=1)
            day_end = datetime(next_d.year, next_d.month, next_d.day, 0, 0, 0, tzinfo=tz)
            seg_start = max(start_ts, day_start.timestamp())
            seg_end = min(end_ts, day_end.timestamp())
            if seg_end > seg_start:
                total += seg_end - seg_start
        cur_date += timedelta(days=1)
    return total


def is_plaid_update_stale(
    last_success: Optional[datetime],
    now_utc: datetime,
    product_scope: str = "transactions",
) -> bool:
    if last_success is None:
        return False
    s_dt = last_success if last_success.tzinfo is not None else last_success.replace(tzinfo=timezone.utc)
    n_dt = now_utc if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    if (product_scope or "").strip().lower() == "investments":
        return elapsed_weekday_seconds(s_dt, n_dt) > 72 * 3600
    return (n_dt - s_dt).total_seconds() > 48 * 3600


def _should_fetch_institution_status(
    item_status: Dict[str, Any],
    now: Optional[datetime] = None,
    product_scope: str = "transactions",
) -> bool:
    if item_status.get("last_error_code"):
        return True
    last_success = _parse_plaid_iso_utc(item_status.get("plaid_last_update_at"))
    last_fail = _parse_plaid_iso_utc(item_status.get("plaid_last_failed_at"))
    if last_fail is not None and (last_success is None or last_fail > last_success):
        return True
    now_dt = now or datetime.now(timezone.utc)
    if is_plaid_update_stale(last_success, now_dt, product_scope=product_scope):
        return True
    return False


class PlaidProvider(SyncProvider):
    provider_name = "plaid"

    def __init__(self, settings: Optional[Settings] = None, http_client: Optional[httpx.Client] = None):
        self.settings = settings or get_settings()
        self._client = http_client

    @property
    def base_url(self) -> str:
        env = (self.settings.plaid_env or "production").lower()
        if env == "sandbox":
            return "https://sandbox.plaid.com"
        return "https://production.plaid.com"

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.plaid_client_id and self.settings.plaid_secret)

    def _assert_endpoint_allowed(self, endpoint: str, *, allow_item_remove: bool = False) -> None:
        if allow_item_remove and endpoint == "/item/remove":
            return
        if endpoint in FORBIDDEN_PLAID_ENDPOINTS or endpoint not in ALLOWED_PLAID_ENDPOINTS:
            raise PlaidBillingGuardrailError(
                f"Blocked Plaid endpoint '{endpoint}'. Strictly restricted to {sorted(ALLOWED_PLAID_ENDPOINTS)} "
                "to prevent per-call balance/refresh fees."
            )

    def _assert_products_allowed(self, products: List[str]) -> None:
        if not products or len(products) != 1:
            raise PlaidBillingGuardrailError(
                "Each Plaid Link token must request strictly ONE product: ['transactions'] or ['investments']."
            )
        for p in products:
            if p not in ALLOWED_PLAID_PRODUCTS:
                raise PlaidBillingGuardrailError(
                    f"Blocked Plaid product '{p}'. Allowed products: {sorted(ALLOWED_PLAID_PRODUCTS)}."
                )

    def _post(self, endpoint: str, payload: Dict[str, Any], *, allow_item_remove: bool = False) -> Dict[str, Any]:
        self._assert_endpoint_allowed(endpoint, allow_item_remove=allow_item_remove)
        if not self.is_configured:
            raise PlaidApiError(
                "Plaid credentials are not configured. Set PLAID_CLIENT_ID and PLAID_SECRET in Add-on options or env."
            )

        body = {
            "client_id": self.settings.plaid_client_id,
            "secret": self.settings.plaid_secret,
            **payload,
        }
        headers = {
            "Content-Type": "application/json",
            "Plaid-Version": "2020-09-14",
        }

        if self._client is not None:
            resp = self._client.post(f"{self.base_url}{endpoint}", json=body, headers=headers, timeout=30.0)
        else:
            with httpx.Client(timeout=30.0) as client:
                resp = client.post(f"{self.base_url}{endpoint}", json=body, headers=headers)

        data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            err_code = data.get("error_code")
            err_type = data.get("error_type")
            err_reason = (data.get("error_code_reason") or "").strip() or None
            suggested_action = (data.get("suggested_action") or "").strip() or None
            raw_err_msg = data.get("error_message")
            msg = data.get("display_message") or raw_err_msg or f"HTTP {resp.status_code}"
            logger.warning(
                "Plaid API error on %s (HTTP %s): error_type=%s error_code=%s error_message=%s",
                endpoint,
                resp.status_code,
                err_type,
                err_code,
                raw_err_msg or msg,
            )
            raise PlaidApiError(
                msg,
                error_code=err_code,
                error_type=err_type,
                error_code_reason=err_reason,
                suggested_action=suggested_action,
            )
        return data

    def create_link_token(
        self,
        client_user_id: str = "sol-household",
        product_scope: str = "transactions",
        access_token_for_update: Optional[str] = None,
        redirect_uri: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Creates a Plaid Link token.
        - New connection: strictly scoped to ['transactions'] OR ['investments'].
        - Update Mode (re-auth): passes `access_token` with NO `products` array so zero new Item slots are used.
        - OAuth banks: includes `redirect_uri` when configured (required for mobile/PWA OAuth redirects).
        """
        payload: Dict[str, Any] = {
            "user": {"client_user_id": client_user_id},
            "client_name": "Sol Household Budget",
            "country_codes": ["US"],
            "language": "en",
        }
        effective_redirect = (
            redirect_uri if redirect_uri is not None else (self.settings.plaid_redirect_uri or "")
        ).strip()
        if effective_redirect:
            payload["redirect_uri"] = effective_redirect
        if access_token_for_update:
            payload["access_token"] = access_token_for_update
            payload["update"] = {"account_selection_enabled": True}
            # Update Mode must NEVER pass products / required_if_supported_products / optional_products
            for forbidden_key in ("products", "required_if_supported_products", "optional_products", "transactions"):
                payload.pop(forbidden_key, None)
        else:
            products = [product_scope]
            self._assert_products_allowed(products)
            payload["products"] = products
            if product_scope == "transactions":
                payload["transactions"] = {"days_requested": 730}

        try:
            resp = self._post("/link/token/create", payload)
        except PlaidApiError as exc:
            # If Update Mode fails because redirect_uri or account_selection_enabled is unsupported
            # for a Classic item, retry cleanly without the rejected optional field(s).
            if access_token_for_update and (
                "redirect_uri" in str(exc).lower()
                or "account_selection" in str(exc).lower()
                or exc.error_code in ("INVALID_FIELD", "INVALID_CONFIGURATION")
            ):
                retried = False
                if effective_redirect and (
                    "redirect_uri" in str(exc).lower()
                    or exc.error_code in ("INVALID_FIELD", "INVALID_CONFIGURATION")
                ):
                    payload.pop("redirect_uri", None)
                    effective_redirect = ""
                    retried = True
                if "update" in payload and (
                    "account_selection" in str(exc).lower()
                    or not retried
                ):
                    payload.pop("update", None)
                    retried = True
                if retried:
                    logger.info(
                        "Retrying Update Mode /link/token/create with stripped optional fields after error (%s: %s)",
                        exc.error_code,
                        exc,
                    )
                    resp = self._post("/link/token/create", payload)
                else:
                    raise
            else:
                raise
        return {
            "link_token": resp["link_token"],
            "expiration": resp.get("expiration"),
            "mode": "update" if access_token_for_update else "create",
            "product_scope": product_scope,
            "redirect_uri": effective_redirect or None,
        }

    def exchange_public_token(self, public_token: str) -> Dict[str, str]:
        resp = self._post("/item/public_token/exchange", {"public_token": public_token})
        return {
            "access_token": resp["access_token"],
            "item_id": resp["item_id"],
        }

    def remove_item(self, access_token: str) -> Dict[str, Any]:
        """
        Permanently removes a Plaid Item to stop recurring monthly Production billing.
        """
        return self._post("/item/remove", {"access_token": access_token}, allow_item_remove=True)

    def fetch_institution_metadata(
        self,
        plaid_institution_id: Optional[str] = None,
        institution_name: Optional[str] = None,
    ) -> Dict[str, Optional[str]]:
        """
        Fetches official 152x152 PNG logo (base64) and primary brand color using FREE ($0)
        Plaid `/institutions/get_by_id` or `/institutions/search` metadata endpoints.
        """
        logo: Optional[str] = None
        primary_color: Optional[str] = None
        resolved_id: Optional[str] = (plaid_institution_id or "").strip() or None

        if resolved_id:
            try:
                resp = self._post(
                    "/institutions/get_by_id",
                    {
                        "institution_id": resolved_id,
                        "country_codes": ["US"],
                        "options": {"include_optional_metadata": True},
                    },
                )
                inst = resp.get("institution") or {}
                logo = inst.get("logo") or None
                primary_color = inst.get("primary_color") or None
            except Exception:
                pass

        clean_name = (institution_name or "").strip()
        if not logo and clean_name:
            queries: List[str] = [clean_name]
            parent_name = re.split(r"\s+(?:[-–—]|\()\s*", clean_name, maxsplit=1)[0].strip()
            if parent_name and parent_name.lower() != clean_name.lower():
                queries.append(parent_name)

            for query in queries:
                try:
                    resp = self._post(
                        "/institutions/search",
                        {
                            "query": query,
                            "products": None,
                            "country_codes": ["US"],
                            "options": {"include_optional_metadata": True},
                        },
                    )
                    candidates = resp.get("institutions") or []
                    q_low = query.lower()
                    word_re = re.compile(rf"\b{re.escape(q_low)}\b")

                    def _score_candidate(c: Dict[str, Any]) -> int:
                        if not c.get("logo"):
                            return 0
                        cname = (c.get("name") or "").strip().lower()
                        if not cname:
                            return 0
                        if cname == q_low:
                            return 4
                        if (
                            cname.startswith(q_low + " ")
                            or cname.startswith(q_low + "-")
                            or cname.startswith(q_low + "–")
                        ):
                            return 3
                        if word_re.search(cname):
                            return 2
                        return 0

                    scored = [( _score_candidate(c), c ) for c in candidates]
                    scored = [(s, c) for s, c in scored if s > 0]
                    scored.sort(key=lambda item: item[0], reverse=True)
                    chosen = scored[0][1] if scored else None
                    if chosen:
                        logo = chosen.get("logo") or logo
                        primary_color = chosen.get("primary_color") or primary_color
                        resolved_id = resolved_id or chosen.get("institution_id")
                        if logo:
                            break
                except Exception:
                    pass

        return {
            "logo_base64": logo,
            "primary_color": primary_color,
            "plaid_institution_id": resolved_id,
        }

    def fetch_item_status(self, access_token: str, product_scope: str = "transactions") -> Dict[str, Optional[str]]:
        """
        Calls FREE /item/get ($0) to read Plaid's last successful/failed bank update
        timestamps, update_type, item.error details, and OAuth consent_expiration_time.
        """
        resp = self._post("/item/get", {"access_token": access_token})
        item = resp.get("item") or {}
        item_err = item.get("error") if isinstance(item.get("error"), dict) else None
        status_block = resp.get("status") or {}
        scope_key = "investments" if product_scope == "investments" else "transactions"
        prod_status = status_block.get(scope_key) or status_block.get("transactions") or {}
        if not isinstance(prod_status, dict):
            prod_status = {}
        err_code = (item_err.get("error_code") or "").strip() or None if item_err else None
        err_msg = (
            (item_err.get("display_message") or item_err.get("error_message") or "").strip() or None
            if item_err
            else None
        )
        return {
            "plaid_institution_id": (item.get("institution_id") or "").strip() or None,
            "plaid_update_type": (item.get("update_type") or "").strip() or None,
            "plaid_last_update_at": (prod_status.get("last_successful_update") or "").strip() or None,
            "plaid_last_failed_at": (prod_status.get("last_failed_update") or "").strip() or None,
            "consent_expiration_time": (item.get("consent_expiration_time") or "").strip() or None,
            "last_error_code": err_code,
            "last_error_message": err_msg,
            "last_error_type": (item_err.get("error_type") or "").strip() or None if item_err else None,
            "last_error_reason": (item_err.get("error_code_reason") or "").strip() or None if item_err else None,
            "last_suggested_action": (item_err.get("suggested_action") or "").strip() or None if item_err else None,
        }

    def fetch_institution_status(
        self,
        plaid_institution_id: str,
        product_scope: str = "transactions",
    ) -> Optional[Dict[str, Any]]:
        """
        Calls FREE /institutions/get_by_id ($0) with options.include_status=true to inspect
        Plaid's live institution health breakdown, refresh_interval, and active health_incidents.
        """
        inst_id = (plaid_institution_id or "").strip()
        if not inst_id:
            return None
        resp = self._post(
            "/institutions/get_by_id",
            {
                "institution_id": inst_id,
                "country_codes": ["US"],
                "options": {"include_status": True},
            },
        )
        inst = resp.get("institution") or {}
        if not isinstance(inst, dict):
            inst = {}
        status_obj = inst.get("status") or {}
        if not isinstance(status_obj, dict):
            status_obj = {}

        if product_scope == "investments":
            prod_obj = (
                status_obj.get("investments_updates")
                or status_obj.get("investments")
                or status_obj.get("item_logins")
                or {}
            )
        else:
            prod_obj = status_obj.get("transactions_updates") or status_obj.get("item_logins") or {}
        if not isinstance(prod_obj, dict):
            prod_obj = {}
        breakdown = prod_obj.get("breakdown") if isinstance(prod_obj.get("breakdown"), dict) else {}

        active_incident: Optional[Dict[str, Any]] = None
        active_candidates: List[Tuple[str, Dict[str, Any]]] = []
        for inc in status_obj.get("health_incidents") or []:
            if not isinstance(inc, dict):
                continue
            if inc.get("end_date"):
                continue
            updates = [u for u in (inc.get("incident_updates") or []) if isinstance(u, dict)]
            latest_upd: Dict[str, Any] = {}
            if updates:
                if any(u.get("updated_date") for u in updates):
                    latest_upd = max(updates, key=lambda u: str(u.get("updated_date") or ""))
                else:
                    latest_upd = updates[-1]
            inc_status = str(latest_upd.get("status") or "").strip().upper()
            if inc_status == "RESOLVED":
                continue
            sort_key = str(latest_upd.get("updated_date") or inc.get("start_date") or "")
            active_candidates.append(
                (
                    sort_key,
                    {
                        "title": (inc.get("title") or "").strip() or None,
                        "start_date": (inc.get("start_date") or "").strip() or None,
                        "status": inc_status or None,
                        "description": (latest_upd.get("description") or "").strip() or None,
                        "updated_date": (latest_upd.get("updated_date") or "").strip() or None,
                    },
                )
            )
        if active_candidates:
            active_candidates.sort(key=lambda pair: pair[0], reverse=True)
            active_incident = active_candidates[0][1]

        return {
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "oauth": bool(inst["oauth"]) if inst.get("oauth") is not None else None,
            "connection_availability": (inst.get("connection_availability") or "").strip() or None,
            "product_status": (prod_obj.get("status") or "").strip().upper() or None,
            "last_status_change": (prod_obj.get("last_status_change") or "").strip() or None,
            "success": float(breakdown["success"]) if breakdown.get("success") is not None else None,
            "error_plaid": float(breakdown["error_plaid"]) if breakdown.get("error_plaid") is not None else None,
            "error_institution": (
                float(breakdown["error_institution"]) if breakdown.get("error_institution") is not None else None
            ),
            "refresh_interval": (breakdown.get("refresh_interval") or "").strip().upper() or None,
            "active_incident": active_incident,
        }

    def fetch_free_accounts(self, access_token: str) -> List[NormalizedAccount]:
        """
        Calls FREE /accounts/get ($0) to read cached daily balances.
        NEVER calls /accounts/balance/get ($0.10/call).
        """
        resp = self._post("/accounts/get", {"access_token": access_token})
        return [
            _normalize_plaid_account(acct)
            for acct in (resp.get("accounts") or [])
            if isinstance(acct, dict) and acct.get("account_id")
        ]

    def fetch_investment_holdings(
        self, access_token: str
    ) -> Tuple[List[NormalizedAccount], List[NormalizedHolding]]:
        """
        Calls /investments/holdings/get ($0.18/item/mo) for brokerage/retirement accounts
        and returns both normalized accounts and security holdings.
        Skips $0.35/item/mo Investments Transactions.
        """
        resp = self._post("/investments/holdings/get", {"access_token": access_token})
        securities_by_id: Dict[str, Dict[str, Any]] = {
            s["security_id"]: s
            for s in (resp.get("securities") or [])
            if isinstance(s, dict) and s.get("security_id")
        }

        holdings_by_acct: Dict[str, float] = {}
        agg_holdings: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for h in resp.get("holdings", []):
            aid = h.get("account_id")
            if not aid:
                continue
            val = float(h.get("institution_value") or 0.0)
            holdings_by_acct[aid] = holdings_by_acct.get(aid, 0.0) + val

            sid = str(h.get("security_id") or "").strip()
            if not sid:
                continue
            sec = securities_by_id.get(sid) or {}
            qty = float(h.get("quantity") or 0.0)
            price_raw = h.get("institution_price")
            if price_raw is None:
                price_raw = sec.get("close_price")
            price = round(float(price_raw), 6) if price_raw is not None else None
            cb_raw = h.get("cost_basis")
            cb = float(cb_raw) if cb_raw is not None else None

            key = (str(aid), sid)
            if key not in agg_holdings:
                agg_holdings[key] = {
                    "external_account_id": str(aid),
                    "security_id": sid,
                    "security_name": (sec.get("name") or sec.get("ticker_symbol") or "Security").strip(),
                    "ticker_symbol": (sec.get("ticker_symbol") or "").strip() or None,
                    "security_type": (sec.get("type") or "").strip() or None,
                    "quantity": qty,
                    "institution_price": price,
                    "institution_value": val,
                    "cost_basis": cb,
                    "iso_currency_code": (
                        h.get("iso_currency_code") or sec.get("iso_currency_code") or "USD"
                    ).strip() or "USD",
                }
            else:
                entry = agg_holdings[key]
                entry["quantity"] += qty
                entry["institution_value"] += val
                if cb is not None:
                    entry["cost_basis"] = (entry["cost_basis"] or 0.0) + cb
                if entry["institution_price"] is None and price is not None:
                    entry["institution_price"] = price

        out_accounts: List[NormalizedAccount] = []
        for acct in resp.get("accounts", []):
            aid = acct["account_id"]
            acct_type = map_plaid_account_type(acct.get("type", "investment"), acct.get("subtype"))
            balances = acct.get("balances") or {}
            raw_cur = balances.get("current")
            if raw_cur is None and aid in holdings_by_acct:
                raw_cur = holdings_by_acct[aid]
            norm_current = normalize_plaid_balance(raw_cur, acct_type)
            out_accounts.append(
                NormalizedAccount(
                    external_account_id=aid,
                    name=acct.get("name") or acct.get("official_name") or "Investment Account",
                    official_name=acct.get("official_name"),
                    mask=acct.get("mask"),
                    account_type=acct_type,
                    current_balance=norm_current,
                    available_balance=(
                        round(float(balances["available"]), 2) if balances.get("available") is not None else None
                    ),
                    credit_limit=None,
                )
            )

        out_holdings = [
            NormalizedHolding(
                external_account_id=v["external_account_id"],
                security_id=v["security_id"],
                security_name=v["security_name"],
                ticker_symbol=v["ticker_symbol"],
                security_type=v["security_type"],
                quantity=round(float(v["quantity"]), 6),
                institution_price=v["institution_price"],
                institution_value=round(float(v["institution_value"]), 2),
                cost_basis=round(float(v["cost_basis"]), 2) if v["cost_basis"] is not None else None,
                iso_currency_code=v["iso_currency_code"],
            )
            for v in agg_holdings.values()
        ]
        return out_accounts, out_holdings

    def fetch_investment_holdings_accounts(self, access_token: str) -> List[NormalizedAccount]:
        """
        Calls /investments/holdings/get ($0.18/item/mo) for brokerage accounts.
        Skips $0.35/item/mo Investments Transactions.
        """
        accounts, _ = self.fetch_investment_holdings(access_token)
        return accounts

    def _map_plaid_tx(self, ptx: Dict[str, Any]) -> NormalizedTransaction:
        tx_date = ptx.get("authorized_date") or ptx.get("date") or ""
        # Prefer posting date once posted, authorized_date if date is missing
        if not ptx.get("pending") and ptx.get("date"):
            tx_date = ptx["date"]
        merchant_raw = ptx.get("name") or ptx.get("merchant_name") or "Unknown"
        merchant_clean = ptx.get("merchant_name") or merchant_raw
        meta = extract_plaid_tx_metadata(ptx, merchant_clean=merchant_clean)
        return NormalizedTransaction(
            external_tx_id=ptx["transaction_id"],
            external_account_id=ptx["account_id"],
            tx_date=tx_date,
            amount=normalize_plaid_tx_amount(float(ptx.get("amount") or 0.0)),
            merchant_raw=merchant_raw,
            merchant_clean=merchant_clean,
            is_pending=bool(ptx.get("pending", False)),
            pending_external_tx_id=ptx.get("pending_transaction_id"),
            merchant_logo_url=meta["merchant_logo_url"],
            merchant_website=meta["merchant_website"],
            counterparty_name=meta["counterparty_name"],
            payment_channel=meta["payment_channel"],
            raw_payload=json.dumps(ptx, ensure_ascii=False),
        )

    def _maybe_fetch_institution_status(
        self,
        plaid_institution_id: Optional[str],
        product_scope: str,
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        if not plaid_institution_id:
            return None, False
        try:
            inst_status = self.fetch_institution_status(plaid_institution_id, product_scope=product_scope)
            return inst_status, inst_status is not None
        except PlaidBillingGuardrailError:
            raise
        except Exception as exc:
            logger.debug("Could not fetch institution status for %s: %s", plaid_institution_id, exc)
            return None, False

    def sync_institution(
        self,
        decrypted_credential: str,
        sync_cursor: Optional[str] = None,
        product_scope: str = "transactions",
        expected_account_ids: Optional[List[str]] = None,
        plaid_institution_id: Optional[str] = None,
    ) -> ProviderSyncResult:
        resolved_inst_id: Optional[str] = (plaid_institution_id or "").strip() or None
        resolved_update_type: Optional[str] = None
        try:
            if product_scope == "investments":
                item_status: Dict[str, Optional[str]] = {}
                item_status_fetched = False
                try:
                    item_status = self.fetch_item_status(decrypted_credential, product_scope=product_scope)
                    item_status_fetched = True
                    resolved_inst_id = item_status.get("plaid_institution_id") or resolved_inst_id
                    resolved_update_type = item_status.get("plaid_update_type")
                except PlaidBillingGuardrailError:
                    raise
                except Exception:
                    item_status = {}
                institution_status: Optional[Dict[str, Any]] = None
                institution_status_fetched = False
                if item_status_fetched and resolved_inst_id and _should_fetch_institution_status(item_status, product_scope=product_scope):
                    institution_status, institution_status_fetched = self._maybe_fetch_institution_status(
                        resolved_inst_id, product_scope
                    )
                accounts, holdings = self.fetch_investment_holdings(decrypted_credential)
                return ProviderSyncResult(
                    accounts=accounts,
                    holdings=holdings,
                    added=[],
                    modified=[],
                    removed_external_tx_ids=[],
                    next_cursor=sync_cursor,
                    status="ok",
                    plaid_last_update_at=item_status.get("plaid_last_update_at"),
                    plaid_last_failed_at=item_status.get("plaid_last_failed_at"),
                    consent_expiration_time=item_status.get("consent_expiration_time"),
                    last_error_code=item_status.get("last_error_code"),
                    last_error_message=item_status.get("last_error_message"),
                    item_status_fetched=item_status_fetched,
                    plaid_institution_id=resolved_inst_id,
                    plaid_update_type=resolved_update_type,
                    last_error_type=item_status.get("last_error_type"),
                    last_error_reason=item_status.get("last_error_reason"),
                    last_suggested_action=item_status.get("last_suggested_action"),
                    institution_status=institution_status,
                    institution_status_fetched=institution_status_fetched,
                )

            # Incremental cursor loop via /transactions/sync — collect response.accounts on EVERY page.
            # If Plaid mutates the cursor mid-pagination, restart cleanly from the original cursor.
            original_cursor = sync_cursor or ""
            max_mutation_retries = 3
            cursor = original_cursor
            added: List[NormalizedTransaction] = []
            modified: List[NormalizedTransaction] = []
            removed_ids: List[str] = []
            sync_accounts_by_id: Dict[str, NormalizedAccount] = {}
            sync_pages = 0

            for attempt in range(max_mutation_retries + 1):
                cursor = original_cursor
                added = []
                modified = []
                removed_ids = []
                sync_accounts_by_id = {}
                sync_pages = 0
                has_more = True

                try:
                    while has_more and sync_pages < 50:
                        sync_pages += 1
                        req_body: Dict[str, Any] = {"access_token": decrypted_credential, "count": 500}
                        if cursor:
                            req_body["cursor"] = cursor
                        resp = self._post("/transactions/sync", req_body)

                        for ptx in resp.get("added", []):
                            added.append(self._map_plaid_tx(ptx))
                        for ptx in resp.get("modified", []):
                            modified.append(self._map_plaid_tx(ptx))
                        for rem in resp.get("removed", []):
                            rem_id = rem.get("transaction_id") if isinstance(rem, dict) else str(rem)
                            if rem_id:
                                removed_ids.append(rem_id)

                        # Capture balances from EVERY page of /transactions/sync
                        for raw_acct in resp.get("accounts") or []:
                            if not isinstance(raw_acct, dict) or not raw_acct.get("account_id"):
                                continue
                            norm_acct = _normalize_plaid_account(raw_acct)
                            aid = norm_acct.external_account_id
                            sync_accounts_by_id[aid] = _merge_normalized_account(
                                sync_accounts_by_id.get(aid), norm_acct
                            )

                        cursor = resp.get("next_cursor") or cursor
                        has_more = bool(resp.get("has_more", False))
                    break
                except PlaidApiError as exc:
                    if (
                        exc.error_code == "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"
                        and attempt < max_mutation_retries
                    ):
                        # Restart pagination from the original cursor with cleared buffers
                        continue
                    raise

            accounts_from_sync = len(sync_accounts_by_id)
            accounts_by_id: Dict[str, NormalizedAccount] = dict(sync_accounts_by_id)
            accounts_from_get = 0

            # Free ($0) cached-balance fallback via POST /accounts/get:
            # Run once after /transactions/sync whenever transactions changed OR any active
            # account on the Item was absent from response.accounts (or no active list known yet).
            has_tx_changes = bool(added or modified or removed_ids)
            missing_active_account = (
                not expected_account_ids
                or any(aid not in sync_accounts_by_id for aid in expected_account_ids)
            )
            if has_tx_changes or missing_active_account:
                fetched_accounts = self.fetch_free_accounts(decrypted_credential)
                accounts_from_get = len(fetched_accounts)
                for acct in fetched_accounts:
                    aid = acct.external_account_id
                    accounts_by_id[aid] = _merge_normalized_account(
                        accounts_by_id.get(aid), acct
                    )

            # Free ($0) /item/get for Plaid's last_successful_update, last_failed_update, item.error & consent expiry
            item_status = {}
            item_status_fetched = False
            try:
                item_status = self.fetch_item_status(decrypted_credential, product_scope=product_scope)
                item_status_fetched = True
                resolved_inst_id = item_status.get("plaid_institution_id") or resolved_inst_id
                resolved_update_type = item_status.get("plaid_update_type")
            except PlaidBillingGuardrailError:
                raise
            except Exception:
                item_status = {}

            institution_status = None
            institution_status_fetched = False
            if item_status_fetched and resolved_inst_id and _should_fetch_institution_status(item_status, product_scope=product_scope):
                institution_status, institution_status_fetched = self._maybe_fetch_institution_status(
                    resolved_inst_id, product_scope
                )

            return ProviderSyncResult(
                accounts=list(accounts_by_id.values()),
                added=added,
                modified=modified,
                removed_external_tx_ids=removed_ids,
                next_cursor=cursor,
                status="ok",
                plaid_last_update_at=item_status.get("plaid_last_update_at"),
                plaid_last_failed_at=item_status.get("plaid_last_failed_at"),
                consent_expiration_time=item_status.get("consent_expiration_time"),
                last_error_code=item_status.get("last_error_code"),
                last_error_message=item_status.get("last_error_message"),
                item_status_fetched=item_status_fetched,
                plaid_institution_id=resolved_inst_id,
                plaid_update_type=resolved_update_type,
                last_error_type=item_status.get("last_error_type"),
                last_error_reason=item_status.get("last_error_reason"),
                last_suggested_action=item_status.get("last_suggested_action"),
                institution_status=institution_status,
                institution_status_fetched=institution_status_fetched,
                accounts_from_sync=accounts_from_sync,
                accounts_from_get=accounts_from_get,
                sync_pages=sync_pages,
            )
        except PlaidApiError as exc:
            status = "needs_reauth" if exc.error_code in REAUTH_ERROR_CODES else "error"
            institution_status = None
            institution_status_fetched = False
            if resolved_inst_id and (exc.error_code or "").strip().upper() in _INSTITUTION_STATUS_ERROR_CODES:
                institution_status, institution_status_fetched = self._maybe_fetch_institution_status(
                    resolved_inst_id, product_scope
                )
            return ProviderSyncResult(
                status=status,
                error_message=f"{exc.error_code + ': ' if exc.error_code else ''}{exc}",
                next_cursor=sync_cursor,
                last_error_code=exc.error_code,
                last_error_message=str(exc),
                last_error_type=exc.error_type,
                last_error_reason=exc.error_code_reason,
                last_suggested_action=exc.suggested_action,
                plaid_institution_id=resolved_inst_id,
                plaid_update_type=resolved_update_type,
                institution_status=institution_status,
                institution_status_fetched=institution_status_fetched,
            )
        except PlaidBillingGuardrailError:
            raise
        except Exception as exc:
            return ProviderSyncResult(
                status="error",
                error_message=str(exc),
                next_cursor=sync_cursor,
            )
