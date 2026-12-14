import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import tempfile
import time

logger = logging.getLogger("sol.api")
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .budget_service import (
    current_month_str,
    enrich_bill_metadata,
    get_balance_history,
    get_bill_occurrences_in_month,
    get_monthly_budget_view,
    get_net_worth_history,
    get_reports_view,
    parse_custom_dates,
    parse_monthly_days,
    upsert_monthly_budget,
)
from .config import get_settings
from .continuity_service import (
    build_family_financial_guide_html,
    build_family_financial_guide_pdf,
    export_accounts_directory_csv,
    export_recurring_csv,
)
from .crypto import decrypt_secret, encrypt_secret
from .csv_service import (
    CSV_PRESETS,
    build_export_bundle_zip,
    commit_csv_import,
    detect_accounts_from_csv,
    export_balances_csv,
    export_monarch_balances_csv,
    export_monarch_csv,
    export_simplifi_balances_csv,
    export_simplifi_csv,
    export_transactions_csv,
    import_balances_csv,
    normalize_account_name_key,
    parse_and_stage_csv,
    preview_balances_csv,
)
from .db import connect_db, delete_all_categories, get_db, init_db, seed_default_categories
from .dedup_service import (
    clear_deleted_tombstones,
    find_duplicate_pairs,
    merge_all_duplicates,
    merge_transactions,
    record_deleted_tombstones,
)
from .demo_seed import seed_sample_household
from .market_data import get_ticker_returns
from .gdrive_service import (
    build_full_backup_archive,
    clear_last_error as gdrive_clear_last_error,
    disconnect as gdrive_disconnect,
    get_status as gdrive_get_status,
    list_drive_backups,
    restore_from_backup_bytes,
    restore_from_google_drive,
    run_google_drive_backup,
    start_device_flow as gdrive_start_device_flow,
)
from .providers.base import NormalizedAccount, NormalizedTransaction, ProviderSyncResult, SyncProvider
from .providers.plaid_provider import (
    PlaidApiError,
    PlaidBillingGuardrailError,
    PlaidProvider,
    is_plaid_update_stale,
)
from .rules import (
    apply_rules_to_existing,
    consolidate_redundant_bill_rules,
    evaluate_transaction_enrichment,
    normalize_rule_direction,
    normalize_rule_match_type,
    preview_rule,
    validate_regex,
)
from .smart_enrichment import (
    discover_recurring_suggestions,
    normalize_merchant_fingerprint,
    resolve_merchant_brand,
)
from .sync_service import (
    backfill_transaction_plaid_metadata,
    disconnect_plaid_institution,
    get_plaid_trial_slot_status,
    link_plaid_institution,
    nightly_sync_scheduler_loop,
    record_institution_sync_exception,
    refresh_all_institution_logos,
    sync_single_institution,
    takeover_manual_account_with_plaid,
    utc_now_iso,
)
from .mcp_service import (
    READ_ONLY_TOOLS,
    build_authorization_server_metadata,
    build_protected_resource_metadata,
    create_authorization_code,
    exchange_oauth_token,
    get_mcp_status,
    handle_mcp_rpc,
    register_dynamic_client,
    render_authorize_html,
    resolve_public_origin,
    revoke_mcp_tokens,
    rotate_mcp_credentials,
    save_mcp_settings,
    verify_bearer_token,
    verify_cf_access_jwt,
)
from .transfer_service import (
    apply_transfer_to_account,
    auto_link_transfers,
    backfill_linked_transfer_accounts,
    find_transfer_candidates,
    link_transfer_pair,
    normalize_linked_transfer_categories,
    sync_all_linked_transfers,
    unlink_transfer_pair,
)
from .zillow_service import (
    ZillowApiError,
    extract_zpid,
    parse_property_meta,
    sync_zillow_account,
)


# ---------------------------------------------------------------------------
# Live Push (SSE) Broadcast Hub for PWA & Multi-Device Instant Sync
# ---------------------------------------------------------------------------
_LIVE_SUBSCRIBERS: set = set()
_DATA_VERSION: int = 0


def publish_data_changed(source: str = "api", detail: str = "") -> int:
    """Broadcasts a lightweight change event to all connected PWA/browser SSE streams."""
    global _DATA_VERSION
    _DATA_VERSION += 1
    payload = {
        "version": _DATA_VERSION,
        "source": source,
        "detail": detail,
        "app_version": app.version,
        "ts": int(time.time()),
    }
    stale = []
    for q in list(_LIVE_SUBSCRIBERS):
        try:
            if q.full():
                try:
                    q.get_nowait()
                except Exception:
                    pass
            q.put_nowait(payload)
        except Exception:
            stale.append(q)
    for q in stale:
        _LIVE_SUBSCRIBERS.discard(q)
    return _DATA_VERSION


async def _startup_backfill_institution_logos() -> None:
    def _run() -> Dict[str, int]:
        with get_db() as conn:
            return refresh_all_institution_logos(conn, force=False)

    try:
        res = await asyncio.to_thread(_run)
        if res.get("updated", 0) > 0:
            publish_data_changed(source="logos", detail="startup_backfill")
    except Exception:
        pass


async def _startup_reconcile_stuck_pending() -> None:
    """
    One-time startup reconciliation ($0 free /transactions/sync cursor replay) for any
    connected Plaid `transactions` institution that has open accounts with stuck `is_pending = 1`
    rows (e.g. pending rows imported from CSV before `sync_start_date` or orphaned after clearing tombstones).
    """
    settings = get_settings()
    plaid = PlaidProvider(settings=settings)
    if not settings.sync_enabled or not plaid.is_configured:
        return

    def _run() -> int:
        with get_db() as conn:
            if _get_app_setting(conn, "reconciled_stuck_pending_v1367") == "1":
                return 0
            raw_done = _get_app_setting(conn, "reconciled_stuck_pending_v1367_ids") or "[]"
            try:
                completed_ids = {int(x) for x in json.loads(raw_done) if str(x).isdigit()}
            except Exception:
                completed_ids = set()
            inst_rows = conn.execute(
                """
                SELECT DISTINCT i.id, i.external_item_id, i.status
                FROM institutions i
                JOIN accounts a ON a.institution_id = i.id
                JOIN transactions t ON t.account_id = a.id
                WHERE i.provider = 'plaid'
                  AND COALESCE(i.product_scope, 'transactions') = 'transactions'
                  AND COALESCE(a.is_closed, 0) = 0
                  AND t.is_pending = 1
                ORDER BY i.id ASC
                """
            ).fetchall()
            eligible_rows = [
                r
                for r in inst_rows
                if not str(r["external_item_id"] or "").startswith("sim_")
                and int(r["id"]) not in completed_ids
            ]
            has_reauth_deferred = any(
                str(r["status"] or "").lower() == "needs_reauth" for r in eligible_rows
            )
            targets = [
                int(r["id"])
                for r in eligible_rows
                if str(r["status"] or "").lower() != "needs_reauth"
            ]
            if not targets:
                if not has_reauth_deferred:
                    _upsert_app_setting(conn, "reconciled_stuck_pending_v1367", "1")
                return 0
        all_ok = not has_reauth_deferred
        resolved_total = 0
        for inst_id in targets:
            started = utc_now_iso()
            try:
                with get_db() as conn:
                    res = sync_single_institution(
                        conn,
                        inst_id,
                        provider=plaid,
                        force_write=True,
                        reset_cursor=True,
                        reconcile_only_recent_days=14,
                    )
                    st = str(res.get("status") or "").lower()
                    if st == "ok":
                        resolved_total += int(res.get("pending_resolved") or 0)
                        completed_ids.add(inst_id)
                        _upsert_app_setting(
                            conn,
                            "reconciled_stuck_pending_v1367_ids",
                            json.dumps(sorted(completed_ids)),
                        )
                    else:
                        all_ok = False
            except Exception as exc:
                all_ok = False
                logger.exception("Startup reconcile failed for institution %s: %s", inst_id, exc)
                try:
                    with get_db() as err_conn:
                        record_institution_sync_exception(err_conn, inst_id, str(exc), started_at=started)
                except Exception:
                    pass
        if all_ok:
            with get_db() as conn:
                _upsert_app_setting(conn, "reconciled_stuck_pending_v1367", "1")
        return resolved_total

    try:
        resolved = await asyncio.to_thread(_run)
        if resolved > 0:
            publish_data_changed(source="plaid_sync", detail="reconcile_pending")
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with get_db() as conn:
        normalize_linked_transfer_categories(conn)
        backfill_linked_transfer_accounts(conn)
        backfill_transaction_plaid_metadata(conn)
        if _get_app_setting(conn, "migrated_bill_rules_v1360") != "1":
            consolidate_redundant_bill_rules(conn)
            _upsert_app_setting(conn, "migrated_bill_rules_v1360", "1")
    stop_event = asyncio.Event()
    scheduler_task = asyncio.create_task(
        nightly_sync_scheduler_loop(
            stop_event,
            on_data_changed=lambda: publish_data_changed(source="plaid_sync", detail="hourly"),
        )
    )
    logo_task = asyncio.create_task(_startup_backfill_institution_logos())
    reconcile_task = asyncio.create_task(_startup_reconcile_stuck_pending())
    try:
        yield
    finally:
        stop_event.set()
        scheduler_task.cancel()
        logo_task.cancel()
        reconcile_task.cancel()
        for t in (scheduler_task, logo_task, reconcile_task):
            try:
                await t
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="Sol — Self-Hosted Household Budget",
    version="1.36.31",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def sol_live_sync_and_nocache_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path or ""
    if path.startswith("/api/") and path != "/api/events":
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and response.status_code < 400:
            publish_data_changed(source="api", detail=path)
    return response


@app.get("/api/events")
async def api_live_events(request: Request):
    """Server-Sent Events (SSE) stream pushing instant change notifications to open PWAs."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=16)
    _LIVE_SUBSCRIBERS.add(queue)

    async def event_stream():
        try:
            hello = json.dumps(
                {
                    "version": _DATA_VERSION,
                    "app_version": app.version,
                    "ts": int(time.time()),
                }
            )
            yield f"event: hello\ndata: {hello}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=25.0)
                    yield f"event: data_changed\ndata: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            _LIVE_SUBSCRIBERS.discard(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Pydantic Request Schemas
# ---------------------------------------------------------------------------
class AccountCreatePayload(BaseModel):
    name: str
    account_type: str = "checking"
    tracking_mode: str = "transactions"
    sync_cadence: str = "manual"
    sync_day: int = Field(default=1, ge=1, le=28)
    sync_start_date: Optional[str] = None
    owner: str = "Joint"
    mask: Optional[str] = None
    institution_name: Optional[str] = None
    initial_balance: Optional[float] = None
    zillow_zpid: Optional[str] = None


class BulkAccountCreateItem(BaseModel):
    csv_name: Optional[str] = None
    name: str
    account_type: str = "checking"
    tracking_mode: str = "transactions"
    sync_cadence: str = "manual"
    sync_day: int = Field(default=1, ge=1, le=28)
    sync_start_date: Optional[str] = None
    owner: str = "Joint"
    mask: Optional[str] = None
    institution_name: Optional[str] = None
    initial_balance: Optional[float] = None


class BulkAccountCreatePayload(BaseModel):
    accounts: List[BulkAccountCreateItem]


class AccountUpdatePayload(BaseModel):
    name: Optional[str] = None
    mask: Optional[str] = None
    account_type: Optional[str] = None
    tracking_mode: Optional[str] = None
    sync_cadence: Optional[str] = None
    sync_day: Optional[int] = Field(default=None, ge=1, le=28)
    sync_start_date: Optional[str] = None
    owner: Optional[str] = None
    is_hidden: Optional[int] = None
    sort_order: Optional[int] = None
    institution_name: Optional[str] = None
    zillow_zpid: Optional[str] = None
    display_group: Optional[str] = None


class AccountReorderPayload(BaseModel):
    ordered_ids: List[int]


class AccountGroupOrderPayload(BaseModel):
    group_order: List[str]


class AccountAttachPlaidPayload(BaseModel):
    plaid_account_id: int
    sync_start_date: Optional[str] = None
    disconnect_old_institution: bool = False


class DuplicateMergePayload(BaseModel):
    keep_id: int
    remove_id: int
    mode: str = "smart"


class DuplicateMergeAllPayload(BaseModel):
    account_id: Optional[int] = None
    mode: str = "smart"


class BalanceCheckinItem(BaseModel):
    account_id: int
    current_balance: float
    available_balance: Optional[float] = None
    credit_limit: Optional[float] = None


class BalanceCheckinPayload(BaseModel):
    balance_date: Optional[str] = None
    entries: List[BalanceCheckinItem]


class CategoryGroupCreatePayload(BaseModel):
    name: str
    icon: Optional[str] = None
    section: str = "expense"
    budget_mode: str = "subcategory"
    budget_bucket: str = "flex"
    include_in_budget: int = 1
    sort_order: int = 50


class CategoryGroupUpdatePayload(BaseModel):
    name: Optional[str] = None
    icon: Optional[str] = None
    section: Optional[str] = None
    budget_mode: Optional[str] = None
    budget_bucket: Optional[str] = None
    include_in_budget: Optional[int] = None
    sort_order: Optional[int] = None


class CategoryCreatePayload(BaseModel):
    group_id: int
    name: str
    icon: Optional[str] = None
    budget_bucket: str = "flex"
    include_in_budget: int = 1
    sort_order: int = 50


class CategoryUpdatePayload(BaseModel):
    group_id: Optional[int] = None
    name: Optional[str] = None
    icon: Optional[str] = None
    budget_bucket: Optional[str] = None
    include_in_budget: Optional[int] = None
    sort_order: Optional[int] = None


class CategoryBulkVisibilityPayload(BaseModel):
    include_in_budget: int = 1
    only_with_targets: bool = False


class BillCreatePayload(BaseModel):
    name: str
    expected_amount: float
    due_day: int = Field(default=1, ge=1, le=31)
    frequency: str = "monthly"  # 'weekly' | 'monthly' | 'yearly' | 'custom_dates'
    interval_count: int = Field(default=1, ge=1, le=60)
    anchor_date: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    custom_dates: List[str] = Field(default_factory=list)
    custom_dates_repeat: str = "none"  # 'none' | 'yearly' | 'monthly'
    monthly_days: List[int] = Field(default_factory=list)
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    transfer_account_id: Optional[int] = None
    match_merchant_regex: Optional[str] = None
    min_amount: Optional[float] = None
    max_amount: Optional[float] = None
    exclude_merchant_contains: Optional[str] = None
    auto_mark_reviewed: int = 0
    is_autopay: int = 1
    is_subscription: int = 0
    flow_type: str = "expense"  # 'expense' | 'income'
    exclude_from_budget: int = 0
    exclude_from_reports: int = 0
    include_transfer_in_budget: int = 0
    include_transfer_in_reports: int = 0
    is_active: int = 1
    apply_retroactive: bool = True


class BillUpdatePayload(BaseModel):
    name: Optional[str] = None
    expected_amount: Optional[float] = None
    due_day: Optional[int] = Field(default=None, ge=1, le=31)
    frequency: Optional[str] = None
    interval_count: Optional[int] = Field(default=None, ge=1, le=60)
    anchor_date: Optional[str] = None
    start_date: Optional[str] = None
    clear_start_date: bool = False
    end_date: Optional[str] = None
    clear_end_date: bool = False
    custom_dates: Optional[List[str]] = None
    custom_dates_repeat: Optional[str] = None
    monthly_days: Optional[List[int]] = None
    category_id: Optional[int] = None
    clear_category: bool = False
    account_id: Optional[int] = None
    clear_account: bool = False
    transfer_account_id: Optional[int] = None
    clear_transfer_account: bool = False
    match_merchant_regex: Optional[str] = None
    min_amount: Optional[float] = None
    max_amount: Optional[float] = None
    clear_amount_bounds: bool = False
    exclude_merchant_contains: Optional[str] = None
    auto_mark_reviewed: Optional[int] = None
    is_autopay: Optional[int] = None
    is_subscription: Optional[int] = None
    flow_type: Optional[str] = None
    exclude_from_budget: Optional[int] = None
    exclude_from_reports: Optional[int] = None
    include_transfer_in_budget: Optional[int] = None
    include_transfer_in_reports: Optional[int] = None
    is_active: Optional[int] = None


class BudgetTargetPayload(BaseModel):
    month: str
    scope_type: str
    planned_amount: float
    category_id: Optional[int] = None
    group_id: Optional[int] = None
    bill_id: Optional[int] = None
    bucket_name: Optional[str] = None


class TransactionCreatePayload(BaseModel):
    account_id: int
    tx_date: str
    amount: float
    merchant_raw: str
    merchant_clean: Optional[str] = None
    category_id: Optional[int] = None
    is_bill: int = 0
    bill_id: Optional[int] = None
    is_reviewed: int = 1
    is_transfer: int = 0
    transfer_account_id: Optional[int] = None
    is_hidden: int = 0
    exclude_from_budget: int = 0
    exclude_from_reports: int = 0
    include_transfer_in_budget: int = 0
    include_transfer_in_reports: int = 0
    tags: str = ""
    notes: str = ""


class TransactionUpdatePayload(BaseModel):
    account_id: Optional[int] = None
    tx_date: Optional[str] = None
    amount: Optional[float] = None
    merchant_clean: Optional[str] = None
    rename_all_matching: bool = False
    create_rename_rule: bool = False
    category_id: Optional[int] = None
    clear_category: bool = False
    is_bill: Optional[int] = None
    bill_id: Optional[int] = None
    clear_bill: bool = False
    is_pending: Optional[int] = None
    is_reviewed: Optional[int] = None
    is_transfer: Optional[int] = None
    transfer_account_id: Optional[int] = None
    clear_transfer_account: bool = False
    is_hidden: Optional[int] = None
    exclude_from_budget: Optional[int] = None
    exclude_from_reports: Optional[int] = None
    include_transfer_in_budget: Optional[int] = None
    include_transfer_in_reports: Optional[int] = None
    tags: Optional[str] = None
    notes: Optional[str] = None


class SplitItemPayload(BaseModel):
    amount: float
    category_id: Optional[int] = None
    merchant_clean: Optional[str] = None
    is_bill: int = 0
    bill_id: Optional[int] = None
    exclude_from_budget: int = 0
    exclude_from_reports: int = 0
    notes: str = ""
    tags: str = ""


class TransactionSplitPayload(BaseModel):
    splits: List[SplitItemPayload]


class TransactionBulkPayload(BaseModel):
    tx_ids: List[int]
    action: str
    category_id: Optional[int] = None
    merchant_clean: Optional[str] = None
    bill_id: Optional[int] = None
    tags: Optional[str] = None


class TransferLinkPayload(BaseModel):
    peer_tx_id: int


class MerchantRenamePayload(BaseModel):
    old_merchant: str
    new_merchant: str
    create_rule: bool = True
    default_category_id: Optional[int] = None


class RulePayload(BaseModel):
    priority: int = 100
    match_type: str = "regex"
    match_merchant_regex: Optional[str] = None
    exclude_merchant_contains: Optional[str] = None
    direction: str = "any"
    match_account_id: Optional[int] = None
    min_amount: Optional[float] = None
    max_amount: Optional[float] = None
    set_merchant: Optional[str] = None
    set_category_id: Optional[int] = None
    set_transfer_account_id: Optional[int] = None
    set_is_bill: Optional[int] = None
    set_bill_id: Optional[int] = None
    set_is_transfer: Optional[int] = None
    set_is_hidden: Optional[int] = None
    set_exclude_from_budget: Optional[int] = None
    set_exclude_from_reports: Optional[int] = None
    set_is_reviewed: Optional[int] = None
    set_tags: Optional[str] = None
    enabled: int = 1
    apply_now: bool = False


class PlaidSettingsPayload(BaseModel):
    plaid_client_id: Optional[str] = None
    plaid_secret: Optional[str] = None
    plaid_env: Optional[str] = None
    plaid_redirect_uri: Optional[str] = None
    plaid_trial_item_cap: Optional[int] = Field(default=None, ge=0, le=500)
    sync_enabled: Optional[bool] = None
    sync_hour: Optional[int] = Field(default=None, ge=0, le=23)
    sync_minute: Optional[int] = Field(default=None, ge=0, le=59)
    daily_sync_interval_minutes: Optional[int] = Field(default=None, ge=0, le=1440)


class PlaidLinkTokenRequest(BaseModel):
    product_scope: str = "transactions"
    institution_id_for_update: Optional[int] = None
    redirect_uri: Optional[str] = None


class PlaidExchangeRequest(BaseModel):
    public_token: str
    institution_name: str
    plaid_institution_id: Optional[str] = None
    product_scope: str = "transactions"
    force_duplicate: bool = False


class PlaidSimulateRequest(BaseModel):
    action: str = "link_and_sync"
    institution_id: Optional[int] = None


class SyncRunRequest(BaseModel):
    institution_id: Optional[int] = None
    force_write: bool = False
    daily_only: Optional[bool] = None
    reset_cursor: bool = False


# ---------------------------------------------------------------------------
# Helper Queries & Brand Enrichment
# ---------------------------------------------------------------------------
def _build_merchant_logo_map(conn: sqlite3.Connection) -> Dict[str, str]:
    rows = conn.execute(
        """
        SELECT lower(TRIM(merchant_clean)) AS merchant_key, merchant_logo_url
        FROM transactions
        WHERE COALESCE(TRIM(merchant_clean), '') != ''
          AND COALESCE(TRIM(merchant_logo_url), '') != ''
        ORDER BY tx_date DESC, id DESC
        """
    ).fetchall()
    logo_map: Dict[str, str] = {}
    for r in rows:
        key = r["merchant_key"]
        if key and key not in logo_map:
            logo_map[key] = r["merchant_logo_url"]
    return logo_map


def _attach_tx_brand(tx_dict: Dict[str, Any], logo_map: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    merchant_label = tx_dict.get("merchant_clean") or tx_dict.get("merchant_raw") or ""
    brand = resolve_merchant_brand(merchant_label)
    tx_dict["brand_badge"] = brand["badge"]
    tx_dict["brand_color"] = brand["color"]
    own_logo = (tx_dict.get("merchant_logo_url") or "").strip()
    if own_logo:
        tx_dict["merchant_logo_url"] = own_logo
    elif logo_map:
        key = (tx_dict.get("merchant_clean") or tx_dict.get("merchant_raw") or "").strip().lower()
        tx_dict["merchant_logo_url"] = logo_map.get(key)
    else:
        tx_dict["merchant_logo_url"] = None
    return tx_dict


def _list_accounts_with_latest_balance(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            a.*,
            i.name AS institution_name,
            i.provider AS institution_provider,
            i.logo_base64 AS institution_logo,
            i.primary_color AS institution_color,
            i.status AS institution_status,
            i.last_error AS institution_error,
            i.plaid_last_update_at AS plaid_last_update_at,
            i.plaid_last_failed_at AS plaid_last_failed_at,
            i.consent_expiration_time AS consent_expiration_time,
            CASE
                WHEN lower(a.account_type) IN ('checking', 'savings')
                    THEN COALESCE(ab.available_balance, ab.current_balance)
                ELSE ab.current_balance
            END AS current_balance,
            ab.current_balance AS posted_balance,
            ab.available_balance AS available_balance,
            ab.credit_limit AS credit_limit,
            ab.balance_date AS latest_balance_date,
            ab.source AS latest_balance_source,
            COALESCE(ab.balance_updated_at, a.balance_updated_at) AS balance_updated_at,
            (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.id AND COALESCE(t.is_split_parent, 0) = 0) AS tx_count,
            (SELECT COUNT(*) FROM deleted_external_tx_ids d WHERE d.account_id = a.id) AS dismissed_tx_count,
            (SELECT COUNT(*) FROM investment_holdings h WHERE h.account_id = a.id) AS holdings_count
        FROM accounts a
        LEFT JOIN institutions i ON i.id = a.institution_id
        LEFT JOIN account_balances ab ON ab.id = (
            SELECT ab2.id
            FROM account_balances ab2
            WHERE ab2.account_id = a.id
            ORDER BY ab2.balance_date DESC, ab2.id DESC
            LIMIT 1
        )
        ORDER BY COALESCE(a.is_closed, 0) ASC, a.is_hidden ASC, a.sort_order ASC, a.account_type ASC, a.name ASC
        """
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["property_meta"] = parse_property_meta(item.get("property_meta"))
        if (item.get("account_type") or "").lower() == "credit":
            credit_used = round(max(0.0, -float(item.get("current_balance") or 0.0)), 2)
            item["credit_used"] = credit_used
            limit_val = item.get("credit_limit")
            item["utilization_pct"] = (
                round((credit_used / float(limit_val)) * 100.0, 1)
                if limit_val is not None and float(limit_val) > 0
                else None
            )
        out.append(item)
    return out


def _parse_iso_utc(raw_ts: Optional[str]) -> Optional[datetime]:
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


_PLAID_AUTH_ERROR_CODES = frozenset({
    "ITEM_LOGIN_REQUIRED",
    "INVALID_CREDENTIALS",
    "INVALID_MFA",
    "INVALID_OTP",
    "INVALID_UPDATED_USERNAME",
    "INSUFFICIENT_CREDENTIALS",
})
_PLAID_BANK_ACTION_CODES = frozenset({
    "ITEM_LOCKED",
    "PASSWORD_RESET_REQUIRED",
    "USER_SETUP_REQUIRED",
})
_PLAID_PERMISSION_CODES = frozenset({
    "ACCESS_NOT_GRANTED",
    "ADDITIONAL_CONSENT_REQUIRED",
    "NO_ACCOUNTS",
    "NO_INVESTMENT_ACCOUNTS",
    "NO_LIABILITY_ACCOUNTS",
    "USER_PERMISSION_REVOKED",
})
_PLAID_CONSENT_ERROR_CODES = frozenset({
    "PENDING_DISCONNECT",
    "PENDING_EXPIRATION",
})
_PLAID_UNSUPPORTED_CODES = frozenset({
    "ITEM_NOT_SUPPORTED",
    "INSTITUTION_NO_LONGER_SUPPORTED",
    "MFA_NOT_SUPPORTED",
    "PRODUCTS_NOT_SUPPORTED",
    "PRODUCT_NOT_ENABLED",
    "ITEM_NOT_FOUND",
    "UNSUPPORTED_RESPONSE",
})
_PLAID_OUTAGE_ERROR_CODES = frozenset({
    "INSTITUTION_DOWN",
    "INSTITUTION_NOT_RESPONDING",
    "INSTITUTION_NOT_AVAILABLE",
    "PLANNED_MAINTENANCE",
})
_PLAID_SERVICE_ERROR_CODES = frozenset({
    "RATE_LIMIT_EXCEEDED",
    "INTERNAL_SERVER_ERROR",
    "PRODUCT_NOT_READY",
    "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION",
})
_PLAID_TRANSIENT_ERROR_CODES = _PLAID_OUTAGE_ERROR_CODES | _PLAID_SERVICE_ERROR_CODES


def _parse_institution_status(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw or None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
            return parsed if isinstance(parsed, dict) and parsed else None
        except Exception:
            return None
    return None


_INSTITUTION_OUTAGE_SUCCESS_THRESHOLD = 0.75


def _describe_institution_status(inst_status: Optional[Dict[str, Any]]) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Translates Plaid /institutions/get_by_id `status` payload into
    (mode, label, reason) or (None, None, None) when healthy/unknown.
    """
    if not isinstance(inst_status, dict) or not inst_status:
        return None, None, None

    err_plaid = inst_status.get("error_plaid")
    err_inst = inst_status.get("error_institution")
    is_plaid_fault = (
        err_plaid is not None
        and err_inst is not None
        and float(err_plaid) > float(err_inst)
        and float(err_plaid) >= 0.25
    )

    active_inc = inst_status.get("active_incident")
    if isinstance(active_inc, dict) and (active_inc.get("title") or active_inc.get("description")):
        mode = "plaid_issue" if is_plaid_fault else "bank_outage"
        label = "Plaid Issue" if is_plaid_fault else "Bank Outage"
        inc_title = str(active_inc.get("title") or active_inc.get("description") or "").strip()
        inc_state = str(active_inc.get("status") or "").strip().title()
        reason = f"Plaid incident: {inc_title}" + (f" ({inc_state})" if inc_state else "")
        return mode, label, reason

    prod_status = str(inst_status.get("product_status") or "").strip().upper()
    success_val = inst_status.get("success")
    if prod_status == "DOWN" or (
        prod_status == "DEGRADED"
        and (
            is_plaid_fault
            or success_val is None
            or float(success_val) < _INSTITUTION_OUTAGE_SUCCESS_THRESHOLD
        )
    ):
        mode = "plaid_issue" if is_plaid_fault else "bank_outage"
        label = "Plaid Issue" if is_plaid_fault else "Bank Outage"
        noun = "Plaid service" if is_plaid_fault else "Bank connectivity"
        state_word = "down" if prod_status == "DOWN" else "degraded"
        pct_str = f" ({round(float(success_val) * 100)}% success)" if success_val is not None else ""
        return mode, label, f"{noun} {state_word}{pct_str}"

    refresh_interval = str(inst_status.get("refresh_interval") or "").strip().upper()
    if refresh_interval == "STOPPED":
        return "bank_outage", "Bank Outage", "Plaid refreshes stopped at this bank (>14d)"
    if refresh_interval == "DELAYED":
        return "bank_outage", "Update Delayed", "Plaid refreshes delayed at this bank (>2d)"

    return None, None, None


def compute_plaid_item_health(
    item: Dict[str, Any],
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Computes 3-tier Plaid Item health with granular failure modes in strict priority order:
      1. action_required (Red): non-transient item/login/permission/consent error OR consent_expiration_time <= 7 days
      2. failing (Amber): transient outage/service error, manual_2fa, retry_pending, reconnect_suggested, or stale
      3. healthy (Green): none of the above
    """
    now_dt = now or datetime.now(timezone.utc)
    product_scope = (item.get("product_scope") or "transactions").strip().lower()
    has_daily_account = item.get("has_daily_account", True)
    consent_warn_seconds = 7 * 86400
    banner_fail_seconds = 24 * 3600

    last_success = _parse_iso_utc(item.get("plaid_last_update_at"))
    last_fail = _parse_iso_utc(item.get("plaid_last_failed_at"))
    consent_exp = _parse_iso_utc(item.get("consent_expiration_time"))

    status_lower = (item.get("status") or "").lower()
    update_type = (item.get("plaid_update_type") or "").strip().lower()
    err_code = (item.get("last_error_code") or "").strip() or None
    err_reason = (item.get("last_error_reason") or "").strip().upper() or None
    suggested_action = (item.get("last_suggested_action") or "").strip() or None
    raw_err_msg = (item.get("last_error_message") or item.get("last_error") or "").strip() or None
    inst_status = (
        item.get("plaid_institution_status")
        if isinstance(item.get("plaid_institution_status"), dict)
        else _parse_institution_status(item.get("plaid_institution_status_json"))
    )

    if not err_code and status_lower == "needs_reauth":
        err_code = (item.get("last_error") or "ITEM_LOGIN_REQUIRED").strip()
    code_u = err_code.split(":", 1)[0].strip().upper() if err_code else ""
    is_transient_code = bool(code_u and code_u in _PLAID_TRANSIENT_ERROR_CODES)

    # 1. Action Required (Red): real Plaid item/login/permission/consent/unsupported errors or imminent consent expiry
    if err_code and (status_lower == "needs_reauth" or not is_transient_code):
        if code_u in _PLAID_BANK_ACTION_CODES:
            default_reasons = {
                "ITEM_LOCKED": "Bank account locked — unlock on bank's website first",
                "PASSWORD_RESET_REQUIRED": "Bank requires a password reset on its website",
                "USER_SETUP_REQUIRED": "Bank requires account setup or terms acceptance on its website",
            }
            return {
                "state": "action_required",
                "mode": "bank_action_required",
                "label": "Bank Action Needed",
                "reason": raw_err_msg or default_reasons.get(code_u, err_code),
                "action_hint": suggested_action or "Log in directly on your bank's website first, then tap Reconnect",
                "needs_reconnect": True,
                "banner_urgent": True,
            }
        if code_u in _PLAID_PERMISSION_CODES:
            return {
                "state": "action_required",
                "mode": "permissions_required",
                "label": "Permissions Needed",
                "reason": raw_err_msg or f"Missing account or sharing permissions ({err_code})",
                "action_hint": suggested_action or "Tap Reconnect and re-select all accounts and sharing permissions",
                "needs_reconnect": True,
                "banner_urgent": True,
            }
        if code_u in _PLAID_CONSENT_ERROR_CODES or err_reason == "OAUTH_CONSENT_EXPIRED":
            is_expired = err_reason == "OAUTH_CONSENT_EXPIRED"
            return {
                "state": "action_required",
                "mode": "consent_expiring",
                "label": "Consent Expired" if is_expired else "Consent Expiring",
                "reason": "Bank OAuth consent expired" if is_expired else (raw_err_msg or f"Bank consent renewal required ({err_code})"),
                "action_hint": suggested_action or "Tap Reconnect to renew bank consent",
                "needs_reconnect": True,
                "banner_urgent": True,
            }
        if code_u in _PLAID_UNSUPPORTED_CODES:
            return {
                "state": "action_required",
                "mode": "unsupported",
                "label": "Unsupported",
                "reason": raw_err_msg or f"Connection not supported by Plaid ({err_code})",
                "action_hint": suggested_action or "Disconnect to keep history as manual, or link a supported login",
                "needs_reconnect": False,
                "banner_urgent": True,
            }
        if code_u in _PLAID_AUTH_ERROR_CODES or status_lower == "needs_reauth":
            oauth_reasons = {
                "OAUTH_USER_REVOKED": "You revoked OAuth access at your bank",
                "OAUTH_INVALID_TOKEN": "Bank OAuth connection token was invalidated",
            }
            reason = oauth_reasons.get(err_reason or "") or raw_err_msg or err_code
            return {
                "state": "action_required",
                "mode": "auth_required",
                "label": "Auth Required",
                "reason": reason,
                "action_hint": suggested_action or "Tap Reconnect to sign in again via Plaid",
                "needs_reconnect": True,
                "banner_urgent": True,
            }
        return {
            "state": "action_required",
            "mode": "action_required",
            "label": "Action Required",
            "reason": raw_err_msg or err_code,
            "action_hint": suggested_action or "Tap Reconnect to restore this connection",
            "needs_reconnect": True,
            "banner_urgent": True,
        }

    if consent_exp is not None and (consent_exp - now_dt).total_seconds() <= consent_warn_seconds:
        days_left = int((consent_exp - now_dt).total_seconds() // 86400)
        reason = "Consent expired" if days_left < 0 else (
            "Consent expires today" if days_left == 0 else f"Consent expires in {days_left}d"
        )
        return {
            "state": "action_required",
            "mode": "consent_expiring",
            "label": "Consent Expired" if days_left < 0 else "Consent Expiring",
            "reason": reason,
            "action_hint": "Tap Reconnect to renew bank consent",
            "needs_reconnect": True,
            "banner_urgent": True,
        }

    # 2. Failing / Degraded (Amber): transient outages, manual 2FA, missed/prolonged background failures, or stale
    if is_transient_code or status_lower == "error":
        failing_for_24h = last_success is None or (now_dt - last_success).total_seconds() > banner_fail_seconds
        inst_mode, inst_label, inst_reason = _describe_institution_status(inst_status)
        if code_u in _PLAID_OUTAGE_ERROR_CODES:
            return {
                "state": "failing",
                "mode": "bank_outage",
                "label": "Bank Outage",
                "reason": inst_reason or raw_err_msg or f"Temporary bank outage ({err_code})",
                "action_hint": suggested_action or "Wait — no reconnect needed; Plaid retries automatically",
                "needs_reconnect": False,
                "banner_urgent": failing_for_24h,
            }
        if code_u in _PLAID_SERVICE_ERROR_CODES:
            return {
                "state": "failing",
                "mode": "plaid_issue",
                "label": "Plaid Issue",
                "reason": inst_reason or raw_err_msg or f"Temporary Plaid issue ({err_code})",
                "action_hint": suggested_action or "Wait — retries automatically on next sync",
                "needs_reconnect": False,
                "banner_urgent": failing_for_24h,
            }
        if inst_mode is not None:
            return {
                "state": "failing",
                "mode": inst_mode,
                "label": inst_label,
                "reason": inst_reason or raw_err_msg or "Last sync failed",
                "action_hint": "Wait — external issue; Plaid retries automatically",
                "needs_reconnect": False,
                "banner_urgent": failing_for_24h,
            }
        return {
            "state": "failing",
            "mode": "sync_error",
            "label": "Sync Error",
            "reason": raw_err_msg or err_code or "Last sync failed",
            "action_hint": suggested_action or "Try Sync again or wait for next scheduled sync",
            "needs_reconnect": False,
            "banner_urgent": failing_for_24h,
        }

    if last_fail is not None and (last_success is None or last_fail > last_success):
        failing_for_24h = last_success is None or (now_dt - last_success).total_seconds() > banner_fail_seconds
        if update_type == "user_present_required":
            return {
                "state": "failing",
                "mode": "manual_2fa",
                "label": "Manual 2FA",
                "reason": "Bank requires live 2FA on every refresh",
                "action_hint": "Tap Reconnect whenever you want a fresh update",
                "needs_reconnect": True,
                "banner_urgent": failing_for_24h,
            }
        inst_mode, inst_label, inst_reason = _describe_institution_status(inst_status)
        if inst_mode is not None:
            return {
                "state": "failing",
                "mode": inst_mode,
                "label": inst_label,
                "reason": inst_reason,
                "action_hint": "Wait — external issue; Plaid retries automatically",
                "needs_reconnect": False,
                "banner_urgent": failing_for_24h,
            }
        not_supported_note = (
            " (Plaid stopped new connections for this bank)"
            if isinstance(inst_status, dict) and inst_status.get("connection_availability") == "NOT_SUPPORTED"
            else ""
        )
        inst_success_pct = (
            round(float(inst_status["success"]) * 100)
            if isinstance(inst_status, dict) and inst_status.get("success") is not None
            else None
        )
        prolonged_failure = bool(has_daily_account) and is_plaid_update_stale(
            last_success, now_dt, product_scope=product_scope
        )
        if prolonged_failure:
            stale_span = "over 3 market days" if product_scope == "investments" else "over 48h"
            pct_note = f" while bank feed is {inst_success_pct}% healthy" if inst_success_pct is not None else ""
            return {
                "state": "failing",
                "mode": "reconnect_suggested",
                "label": "Reconnect Suggested",
                "reason": f"Failing for {stale_span}{pct_note}{not_supported_note}",
                "action_hint": "Likely expired 2FA/session — tap Reconnect",
                "needs_reconnect": True,
                "banner_urgent": True,
            }
        healthy_note = (
            f" (bank feed {inst_success_pct}% healthy)"
            if isinstance(inst_status, dict)
            and str(inst_status.get("product_status") or "").upper() == "DEGRADED"
            and inst_success_pct is not None
            else ""
        )
        return {
            "state": "failing",
            "mode": "retry_pending",
            "label": "Retry Pending",
            "reason": f"Last background bank update missed{healthy_note}{not_supported_note}",
            "action_hint": "Usually auto-fixes in 24–48h; no reconnect needed",
            "needs_reconnect": False,
            "banner_urgent": failing_for_24h,
        }

    if (
        bool(has_daily_account)
        and update_type == "user_present_required"
        and last_success is not None
        and (now_dt - last_success).total_seconds() > banner_fail_seconds
    ):
        return {
            "state": "failing",
            "mode": "manual_2fa",
            "label": "Manual 2FA",
            "reason": "Bank requires live 2FA on every refresh",
            "action_hint": "Tap Reconnect whenever you want a fresh update",
            "needs_reconnect": True,
            "banner_urgent": True,
        }
    if bool(has_daily_account) and is_plaid_update_stale(last_success, now_dt, product_scope=product_scope):
        inst_mode, inst_label, inst_reason = _describe_institution_status(inst_status)
        if inst_mode is not None:
            return {
                "state": "failing",
                "mode": inst_mode,
                "label": inst_label,
                "reason": inst_reason,
                "action_hint": "Wait — external issue; Plaid retries automatically",
                "needs_reconnect": False,
                "banner_urgent": True,
            }
        if product_scope == "investments":
            return {
                "state": "failing",
                "mode": "stale",
                "label": "Stale (>3 market days)",
                "reason": "No brokerage update in over 3 market days",
                "action_hint": "Plaid refreshes brokerages on market days — wait or tap Reconnect if stuck",
                "needs_reconnect": False,
                "banner_urgent": True,
            }
        return {
            "state": "failing",
            "mode": "stale",
            "label": "Stale (>48h)",
            "reason": "No bank update in over 48 hours",
            "action_hint": "Wait or tap Reconnect if still stuck",
            "needs_reconnect": False,
            "banner_urgent": True,
        }

    # 3. Healthy (Green)
    return {
        "state": "healthy",
        "mode": "healthy",
        "label": "Healthy",
        "reason": None,
        "action_hint": None,
        "needs_reconnect": False,
        "banner_urgent": False,
    }


def _get_sync_health(conn: sqlite3.Connection) -> Dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    insts = []
    for r in conn.execute(
        """
        SELECT i.id, i.provider, i.name, i.external_item_id, i.plaid_institution_id, i.product_scope,
               i.logo_base64, i.primary_color,
               i.status, i.last_error, i.last_error_code, i.last_error_message,
               i.last_error_type, i.last_error_reason, i.last_suggested_action,
               i.last_synced_at, i.plaid_update_type,
               i.plaid_last_update_at, i.plaid_last_failed_at, i.consent_expiration_time,
               i.plaid_institution_status_json, i.created_at,
               CASE
                   WHEN NOT EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0)
                     OR EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0 AND a.sync_cadence = 'daily')
                   THEN 1 ELSE 0
               END AS has_daily_account
        FROM institutions i
        ORDER BY i.id ASC
        """
    ).fetchall():
        d = dict(r)
        d["has_daily_account"] = bool(d.get("has_daily_account", 1))
        d["plaid_institution_status"] = _parse_institution_status(d.pop("plaid_institution_status_json", None))
        if d.get("provider") == "plaid":
            d["health"] = compute_plaid_item_health(d, now=now_dt)
        else:
            d["health"] = {
                "state": "healthy",
                "mode": "healthy",
                "label": "Healthy",
                "reason": None,
                "action_hint": None,
                "needs_reconnect": False,
                "banner_urgent": False,
            }
        insts.append(d)

    unhealthy = [
        i
        for i in insts
        if i.get("provider") == "plaid"
        and (
            i["health"]["state"] == "action_required"
            or (i["health"]["state"] == "failing" and i["health"].get("banner_urgent"))
        )
    ]
    return {
        "all_ok": len(unhealthy) == 0,
        "institutions": insts,
        "unhealthy_institutions": unhealthy,
    }


def _upsert_app_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """,
        (key, value),
    )


def _get_app_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else ""


DEFAULT_ACCOUNT_GROUP_ORDER = [
    "Cash & Banking",
    "Credit Cards",
    "Investments & Retirement",
    "Real Estate & Assets",
    "Loans & Mortgages",
    "Other Accounts",
]


def _sanitize_account_group_order(raw_order: Optional[List[str]]) -> List[str]:
    allowed = set(DEFAULT_ACCOUNT_GROUP_ORDER)
    cleaned: List[str] = []
    for item in raw_order or []:
        label = str(item or "").strip()
        if label == "Real Estate & Loans":
            for split_lbl in ("Real Estate & Assets", "Loans & Mortgages"):
                if split_lbl not in cleaned:
                    cleaned.append(split_lbl)
        elif label in allowed and label not in cleaned:
            cleaned.append(label)
    for fallback in DEFAULT_ACCOUNT_GROUP_ORDER:
        if fallback not in cleaned:
            cleaned.append(fallback)
    return cleaned


def _get_account_group_order(conn: sqlite3.Connection) -> List[str]:
    raw = _get_app_setting(conn, "account_group_order")
    if not raw:
        return list(DEFAULT_ACCOUNT_GROUP_ORDER)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return _sanitize_account_group_order(parsed)
    except Exception:
        pass
    return list(DEFAULT_ACCOUNT_GROUP_ORDER)


def _set_service_error(key: str, message: Optional[str]) -> None:
    """Persists or clears a service-level error in its own committed transaction (never rolled back by HTTPException)."""
    with get_db() as conn:
        _upsert_app_setting(conn, key, (message or "").strip()[:280])


TX_JOINED_SELECT = """
    SELECT
        t.*,
        a.name AS account_name,
        a.mask AS account_mask,
        c.name AS category_name,
        c.icon AS category_icon,
        c.group_id AS category_group_id,
        c.group_name AS category_group_name,
        c.budget_bucket AS category_bucket,
        b.name AS bill_name,
        peer.tx_date AS peer_tx_date,
        peer.amount AS peer_amount,
        peer.merchant_clean AS peer_merchant,
        pa.name AS peer_account_name,
        pa.mask AS peer_account_mask,
        COALESCE(ta.name, pa.name) AS transfer_account_name
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN categories c ON c.id = t.category_id
    LEFT JOIN bills b ON b.id = t.bill_id
    LEFT JOIN transactions peer ON peer.id = t.transfer_peer_tx_id
    LEFT JOIN accounts pa ON pa.id = peer.account_id
    LEFT JOIN accounts ta ON ta.id = t.transfer_account_id
"""


def _extract_long_ref_tokens(raw_text: str) -> set[str]:
    """Extract 4+ digit reference/ticket/check tokens so distinct purchases aren't flagged as duplicates."""
    return set(re.findall(r"\b\d{4,}\b", str(raw_text or "")))


def _collect_system_alerts(conn: sqlite3.Connection, today: Optional[date] = None) -> Dict[str, Any]:
    """
    Aggregates active errors/warnings across Plaid (2FA / re-auth / API & sync errors),
    RapidAPI / Zillow property sync, Google Drive daily backups, and $0 local financial watchdogs.
    """
    settings = get_settings()
    ref_today = today or date.today()
    alerts: List[Dict[str, Any]] = []

    # 1. Plaid institution alerts (reauth / 2FA needed, sync errors, or degraded/failing items) + global Plaid API errors
    now_utc = datetime.now(timezone.utc)
    inst_rows = conn.execute(
        """
        SELECT i.id, i.name, i.product_scope, i.status, i.last_error, i.last_error_code, i.last_error_message,
               i.last_error_type, i.last_error_reason, i.last_suggested_action,
               i.last_synced_at, i.plaid_update_type, i.plaid_last_update_at,
               i.plaid_last_failed_at, i.consent_expiration_time, i.plaid_institution_status_json,
               CASE
                   WHEN NOT EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0)
                     OR EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0 AND a.sync_cadence = 'daily')
                   THEN 1 ELSE 0
               END AS has_daily_account
        FROM institutions i
        WHERE i.provider = 'plaid'
          AND (
              NOT EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id)
              OR EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0)
          )
        ORDER BY i.id ASC
        """
    ).fetchall()
    for inst in inst_rows:
        inst_dict = dict(inst)
        inst_dict["has_daily_account"] = bool(inst_dict.get("has_daily_account", 1))
        inst_dict["plaid_institution_status"] = _parse_institution_status(inst_dict.get("plaid_institution_status_json"))
        st = (inst_dict.get("status") or "ok").lower()
        err_code = (inst_dict.get("last_error_code") or "").strip()
        is_transient_code = bool(err_code and err_code.upper() in _PLAID_TRANSIENT_ERROR_CODES)
        health = compute_plaid_item_health(inst_dict, now=now_utc)
        reason_txt = (health.get("reason") or "").strip()
        hint_txt = (health.get("action_hint") or "").strip()
        if reason_txt and hint_txt and hint_txt.lower() not in reason_txt.lower():
            detail_txt = f"{reason_txt.rstrip('.')} — {hint_txt}."
        else:
            detail_txt = reason_txt or hint_txt
        action_lbl = "Reconnect in Accounts & Sync" if health.get("needs_reconnect") else "Check Connections"
        if st == "needs_reauth" or (err_code and not is_transient_code):
            alerts.append(
                {
                    "id": f"plaid-inst-{inst_dict['id']}",
                    "source": "plaid",
                    "source_label": "Plaid",
                    "severity": "error",
                    "title": f"{inst_dict['name']} — {health.get('label') or 'Action Required'}",
                    "detail": detail_txt or f"Error: {err_code}",
                    "action_label": action_lbl if health.get("needs_reconnect") else "Fix in Accounts & Sync",
                    "action_tab": "settings",
                    "action_subtab": "plaid",
                    "dismissible": False,
                    "institution_id": int(inst_dict["id"]),
                }
            )
        elif (st == "error" or is_transient_code) and health.get("banner_urgent"):
            alerts.append(
                {
                    "id": f"plaid-inst-{inst_dict['id']}",
                    "source": "plaid",
                    "source_label": "Plaid",
                    "severity": "warning",
                    "title": f"{inst_dict['name']} — {health.get('label') or 'Sync failing'}",
                    "detail": detail_txt or (f"Temporary issue: {err_code}" if err_code else "Last sync failed"),
                    "action_label": action_lbl,
                    "action_tab": "settings",
                    "action_subtab": "plaid",
                    "dismissible": False,
                    "institution_id": int(inst_dict["id"]),
                }
            )
        elif health.get("state") == "failing" and health.get("banner_urgent"):
            alerts.append(
                {
                    "id": f"plaid-degraded-{inst_dict['id']}",
                    "source": "plaid",
                    "source_label": "Plaid",
                    "severity": "warning",
                    "title": f"{inst_dict['name']} — {health.get('label') or 'Sync degraded'}",
                    "detail": detail_txt or "Last background bank update failed",
                    "action_label": action_lbl,
                    "action_tab": "settings",
                    "action_subtab": "plaid",
                    "dismissible": False,
                    "institution_id": int(inst_dict["id"]),
                }
            )
    plaid_global_err = _get_app_setting(conn, "plaid_last_error").strip()
    if plaid_global_err:
        alerts.append(
            {
                "id": "plaid-api-error",
                "source": "plaid",
                "source_label": "Plaid",
                "severity": "error",
                "title": "Plaid connection / API error",
                "detail": plaid_global_err,
                "action_label": "Check Plaid Settings",
                "action_tab": "settings",
                "action_subtab": "plaid",
                "dismissible": True,
            }
        )

    consent_rows = conn.execute(
        """
        SELECT i.id, i.name, i.consent_expiration_time
        FROM institutions i
        WHERE i.provider = 'plaid'
          AND COALESCE(TRIM(i.consent_expiration_time), '') != ''
          AND (
              NOT EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id)
              OR EXISTS (SELECT 1 FROM accounts a WHERE a.institution_id = i.id AND COALESCE(a.is_closed, 0) = 0)
          )
        ORDER BY i.id ASC
        """
    ).fetchall()
    now_utc = datetime.now(timezone.utc)
    for crow in consent_rows:
        raw_exp = (crow["consent_expiration_time"] or "").strip()
        try:
            exp_dt = datetime.fromisoformat(raw_exp.replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
            exp_dt = exp_dt.astimezone(timezone.utc)
        except Exception:
            continue
        days_left = int((exp_dt - now_utc).total_seconds() // 86400)
        if days_left <= 14:
            if days_left < 0:
                title = f"{crow['name']} bank consent has expired"
            elif days_left == 0:
                title = f"{crow['name']} bank consent expires today"
            elif days_left == 1:
                title = f"{crow['name']} bank consent expires in 1 day"
            else:
                title = f"{crow['name']} bank consent expires in {days_left} days"
            alerts.append(
                {
                    "id": f"plaid-consent-{crow['id']}",
                    "source": "plaid",
                    "source_label": "Plaid",
                    "severity": "warning",
                    "title": title,
                    "detail": (
                        f"Consent expires on {exp_dt.strftime('%Y-%m-%d')} UTC. "
                        "Reconnect via Plaid Update Mode before syncing stops."
                    ),
                    "action_label": "Reconnect in Accounts & Sync",
                    "action_tab": "settings",
                    "action_subtab": "plaid",
                    "dismissible": False,
                    "institution_id": int(crow["id"]),
                }
            )

    # 2. RapidAPI / Zillow property alerts + global RapidAPI error
    zillow_rows = conn.execute(
        """
        SELECT id, name, zillow_zpid, property_meta
        FROM accounts
        WHERE zillow_zpid IS NOT NULL
          AND TRIM(zillow_zpid) != ''
          AND COALESCE(is_closed, 0) = 0
        ORDER BY sort_order ASC, id ASC
        """
    ).fetchall()
    if zillow_rows and not settings.rapidapi_key.strip():
        alerts.append(
            {
                "id": "zillow-missing-key",
                "source": "zillow",
                "source_label": "RapidAPI · Zillow",
                "severity": "error",
                "title": "RapidAPI key not configured for Zillow",
                "detail": f"{len(zillow_rows)} Zillow property account(s) linked, but no RapidAPI key is saved yet.",
                "action_label": "Add API Key",
                "action_tab": "settings",
                "action_subtab": "plaid",
                "dismissible": False,
            }
        )
    has_per_acct_zillow_err = False
    for zrow in zillow_rows:
        meta = parse_property_meta(zrow["property_meta"])
        zerr = (meta.get("last_zestimate_error") or "").strip()
        if zerr:
            has_per_acct_zillow_err = True
            alerts.append(
                {
                    "id": f"zillow-acct-{zrow['id']}",
                    "source": "zillow",
                    "source_label": "RapidAPI · Zillow",
                    "severity": "error",
                    "title": f"Zillow refresh failed — {zrow['name']}",
                    "detail": zerr,
                    "action_label": "Open Zillow Properties",
                    "action_tab": "settings",
                    "action_subtab": "plaid",
                    "dismissible": True,
                    "account_id": int(zrow["id"]),
                }
            )
    rapidapi_global_err = _get_app_setting(conn, "rapidapi_last_error").strip()
    if rapidapi_global_err and not has_per_acct_zillow_err:
        alerts.append(
            {
                "id": "zillow-global-error",
                "source": "zillow",
                "source_label": "RapidAPI · Zillow",
                "severity": "error",
                "title": "RapidAPI / Zillow error",
                "detail": rapidapi_global_err,
                "action_label": "Open Zillow Properties",
                "action_tab": "settings",
                "action_subtab": "plaid",
                "dismissible": True,
            }
        )

    # 3. Google Drive backup alerts
    gd = gdrive_get_status(settings)
    gd_err = (gd.get("last_error") or "").strip()
    if gd_err:
        alerts.append(
            {
                "id": "gdrive-error",
                "source": "gdrive",
                "source_label": "Google Drive",
                "severity": "error",
                "title": "Google Drive error",
                "detail": gd_err,
                "action_label": "Open Google Drive Backups",
                "action_tab": "settings",
                "action_subtab": "backups",
                "dismissible": True,
            }
        )
    elif gd.get("connected") and gd.get("enabled") and gd.get("last_backup"):
        age_hours = (time.time() - float(gd["last_backup"])) / 3600.0
        if age_hours > 36.0:
            alerts.append(
                {
                    "id": "gdrive-stale",
                    "source": "gdrive",
                    "source_label": "Google Drive",
                    "severity": "warning",
                    "title": "Google Drive daily backup overdue",
                    "detail": f"Last successful backup was {int(age_hours)} hours ago. Tap Back Up Now to verify.",
                    "action_label": "Open Google Drive Backups",
                    "action_tab": "settings",
                    "action_subtab": "backups",
                    "dismissible": False,
                }
            )

    # 4. Zero-API Smart Financial Watchdogs (price hikes, overdue autopay, unreviewed duplicates)
    try:
        dismissed_raw = json.loads(_get_app_setting(conn, "dismissed_watchdog_alerts") or "[]")
        dismissed_watchdogs = {str(x) for x in dismissed_raw if isinstance(x, str)}
    except Exception:
        dismissed_watchdogs = set()

    cut_30d = date.fromordinal(ref_today.toordinal() - 30).isoformat()
    today_iso = ref_today.isoformat()

    # 4a. Recurring Price Hike / Spike (>15% and >= $3 above expected_amount, respecting variable max_amount)
    hike_rows = conn.execute(
        """
        SELECT t.id AS tx_id, t.tx_date, t.amount, t.merchant_clean, t.merchant_raw,
               b.id AS bill_id, b.name AS bill_name, b.expected_amount, b.min_amount, b.max_amount,
               b.flow_type, b.frequency
        FROM transactions t
        JOIN bills b ON b.id = t.bill_id
        WHERE b.is_active = 1
          AND COALESCE(b.expected_amount, 0) > 0
          AND COALESCE(b.flow_type, 'expense') = 'expense'
          AND COALESCE(t.is_split_parent, 0) = 0
          AND t.is_hidden = 0
          AND t.is_pending = 0
          AND t.tx_date >= ?
          AND t.tx_date <= ?
        ORDER BY t.tx_date DESC, t.id DESC
        """,
        (cut_30d, today_iso),
    ).fetchall()
    seen_hike_bills: set[int] = set()
    for hr in hike_rows:
        bid = int(hr["bill_id"])
        if bid in seen_hike_bills:
            continue
        seen_hike_bills.add(bid)
        expected = abs(float(hr["expected_amount"] or 0.0))
        actual = abs(float(hr["amount"] or 0.0))
        b_max = hr["max_amount"]
        if b_max is not None and actual <= abs(float(b_max)) + 0.005:
            continue
        if expected <= 0 or actual <= expected * 1.15 or (actual - expected) < 3.0:
            continue
        alert_id = f"watchdog-hike-{bid}-{hr['tx_id']}"
        if alert_id in dismissed_watchdogs:
            continue
        diff = actual - expected
        pct = (diff / expected) * 100.0
        alerts.append(
            {
                "id": alert_id,
                "source": "watchdog",
                "source_label": "Sol Watchdog",
                "severity": "warning",
                "title": f"{hr['bill_name']} charged ${actual:.2f} (expected ${expected:.2f})",
                "detail": (
                    f"Posted {hr['tx_date']} (+${diff:.2f} / +{pct:.0f}% vs recurring target). "
                    "Update the recurring amount or dismiss if this was a one-off."
                ),
                "action_label": "Open Recurring",
                "action_tab": "recurring",
                "dismissible": True,
                "bill_id": bid,
                "new_expected_amount": round(actual, 2),
            }
        )

    # 4b. Overdue Autopay / Missed Bill (expense bills only, checks prior-month tail + current month,
    # skips bills whose linked Plaid institution is currently unhealthy/failing)
    unhealthy_inst_ids: set[int] = set()
    for inst in inst_rows:
        idict = dict(inst)
        idict["has_daily_account"] = bool(idict.get("has_daily_account", 1))
        h = compute_plaid_item_health(idict, now=now_utc)
        if h.get("state") in ("action_required", "failing"):
            unhealthy_inst_ids.add(int(idict["id"]))
    unhealthy_acct_ids: set[int] = set()
    if unhealthy_inst_ids:
        ph_u = ",".join("?" for _ in unhealthy_inst_ids)
        for ar in conn.execute(
            f"SELECT id FROM accounts WHERE institution_id IN ({ph_u})",
            list(unhealthy_inst_ids),
        ).fetchall():
            unhealthy_acct_ids.add(int(ar["id"]))

    cur_month = ref_today.strftime("%Y-%m")
    prev_month_dt = date(ref_today.year, ref_today.month, 1) - timedelta(days=1)
    prev_month = prev_month_dt.strftime("%Y-%m")
    cut_5d = date.fromordinal(ref_today.toordinal() - 5)
    tail_floor = date.fromordinal(ref_today.toordinal() - 18)

    skips_set = {
        (int(r["bill_id"]), str(r["month"]))
        for r in conn.execute(
            "SELECT bill_id, month FROM bill_skips WHERE month IN (?, ?)",
            (prev_month, cur_month),
        ).fetchall()
    }
    bill_rows = conn.execute(
        """
        SELECT b.*
        FROM bills b
        WHERE b.is_active = 1
          AND COALESCE(b.is_autopay, 1) = 1
          AND COALESCE(b.flow_type, 'expense') = 'expense'
        ORDER BY b.due_day ASC, b.id ASC
        """
    ).fetchall()
    for brow in bill_rows:
        bdict = dict(brow)
        bid = int(brow["id"])
        if bdict.get("account_id") is not None and int(bdict["account_id"]) in unhealthy_acct_ids:
            continue
        candidate_occs: List[date] = []
        for m_str in (prev_month, cur_month):
            if (bid, m_str) in skips_set:
                continue
            for occ_str in get_bill_occurrences_in_month(bdict, m_str):
                try:
                    occ_d = date.fromisoformat(str(occ_str)[:10])
                except ValueError:
                    continue
                if tail_floor <= occ_d <= cut_5d:
                    candidate_occs.append(occ_d)
        if not candidate_occs:
            continue
        due_dt = max(candidate_occs)
        win_start = date.fromordinal(due_dt.toordinal() - 10).isoformat()
        matched = conn.execute(
            """
            SELECT 1 FROM transactions
            WHERE bill_id = ?
              AND COALESCE(is_split_parent, 0) = 0
              AND is_hidden = 0
              AND tx_date >= ?
              AND tx_date <= ?
            LIMIT 1
            """,
            (bid, win_start, today_iso),
        ).fetchone()
        if matched:
            continue
        alert_id = f"watchdog-overdue-{bid}-{due_dt.isoformat()}"
        if alert_id in dismissed_watchdogs:
            continue
        days_late = (ref_today - due_dt).days
        alerts.append(
            {
                "id": alert_id,
                "source": "watchdog",
                "source_label": "Sol Watchdog",
                "severity": "warning",
                "title": f"{brow['name']} overdue (expected {due_dt.isoformat()})",
                "detail": (
                    f"Autopay target ${abs(float(brow['expected_amount'] or 0.0)):.2f} has no matching transaction yet "
                    f"({days_late} days past due)."
                ),
                "action_label": "Open Recurring",
                "action_tab": "recurring",
                "dismissible": True,
                "bill_id": bid,
            }
        )

    # 4c. Unreviewed Possible Duplicate Charges (same account, exact amount, <=2 days, similar merchant, no distinct ticket/ref numbers)
    cut_14d = date.fromordinal(ref_today.toordinal() - 14).isoformat()
    recent_txs = conn.execute(
        """
        SELECT t.id, t.account_id, t.tx_date, t.amount, t.merchant_clean, t.merchant_raw, t.is_reviewed,
               a.name AS account_name
        FROM transactions t
        JOIN accounts a ON a.id = t.account_id
        WHERE COALESCE(t.is_split_parent, 0) = 0
          AND t.is_hidden = 0
          AND t.is_pending = 0
          AND COALESCE(t.is_transfer, 0) = 0
          AND t.tx_date >= ?
          AND t.tx_date <= ?
        ORDER BY t.account_id ASC, t.tx_date DESC, t.id DESC
        """,
        (cut_14d, today_iso),
    ).fetchall()
    flagged_dup_pairs: set[tuple[int, int]] = set()
    for i, tx_a in enumerate(recent_txs):
        fp_a = normalize_merchant_fingerprint(tx_a["merchant_clean"] or tx_a["merchant_raw"])
        if not fp_a:
            continue
        try:
            date_a = date.fromisoformat(str(tx_a["tx_date"])[:10])
        except ValueError:
            continue
        refs_a = _extract_long_ref_tokens(tx_a["merchant_raw"])
        for tx_b in recent_txs[i + 1 :]:
            if int(tx_b["account_id"]) != int(tx_a["account_id"]):
                break
            if int(tx_a["is_reviewed"] or 0) == 1 and int(tx_b["is_reviewed"] or 0) == 1:
                continue
            if abs(float(tx_a["amount"]) - float(tx_b["amount"])) >= 0.01:
                continue
            try:
                date_b = date.fromisoformat(str(tx_b["tx_date"])[:10])
            except ValueError:
                continue
            if abs((date_a - date_b).days) > 2:
                continue
            fp_b = normalize_merchant_fingerprint(tx_b["merchant_clean"] or tx_b["merchant_raw"])
            if fp_a != fp_b:
                continue
            refs_b = _extract_long_ref_tokens(tx_b["merchant_raw"])
            if refs_a and refs_b and refs_a != refs_b:
                continue
            pair = (min(int(tx_a["id"]), int(tx_b["id"])), max(int(tx_a["id"]), int(tx_b["id"])))
            if pair in flagged_dup_pairs:
                continue
            flagged_dup_pairs.add(pair)
            alert_id = f"watchdog-dup-{pair[0]}-{pair[1]}"
            if alert_id in dismissed_watchdogs:
                continue
            label = (tx_a["merchant_clean"] or tx_a["merchant_raw"] or "Merchant").strip()
            alerts.append(
                {
                    "id": alert_id,
                    "source": "watchdog",
                    "source_label": "Sol Watchdog",
                    "severity": "warning",
                    "title": f"Possible duplicate charge — {label} (${abs(float(tx_a['amount'])):.2f})",
                    "detail": (
                        f"Two charges on {tx_a['account_name']} ({tx_b['tx_date']} & {tx_a['tx_date']}). "
                        "Review in Transactions to confirm or hide."
                    ),
                    "action_label": "Review Transactions",
                    "action_tab": "transactions",
                    "dismissible": True,
                }
            )

    return {
        "count": len(alerts),
        "has_errors": len(alerts) > 0,
        "alerts": alerts,
    }


class ClearAlertPayload(BaseModel):
    source: str  # 'plaid' | 'zillow' | 'gdrive' | 'watchdog'
    account_id: Optional[int] = None
    alert_id: Optional[str] = None


# ---------------------------------------------------------------------------
# System, Health, Alerts & Demo Routes
# ---------------------------------------------------------------------------
@app.get("/api/alerts")
def api_get_alerts():
    with get_db() as conn:
        return _collect_system_alerts(conn)


@app.post("/api/alerts/clear")
def api_clear_alert(payload: ClearAlertPayload):
    src = (payload.source or "").strip().lower()
    if src == "gdrive":
        gdrive_clear_last_error()
    elif src == "plaid":
        _set_service_error("plaid_last_error", "")
        _set_service_error("plaid_sync_last_error", "")
    elif src == "zillow":
        with get_db() as conn:
            if payload.account_id is not None:
                row = conn.execute("SELECT property_meta FROM accounts WHERE id = ?", (int(payload.account_id),)).fetchone()
                if row:
                    meta = parse_property_meta(row["property_meta"])
                    meta["last_zestimate_error"] = None
                    conn.execute(
                        "UPDATE accounts SET property_meta = ? WHERE id = ?",
                        (json.dumps(meta), int(payload.account_id)),
                    )
            _upsert_app_setting(conn, "rapidapi_last_error", "")
    elif src == "watchdog":
        aid = (payload.alert_id or "").strip()
        if not aid:
            raise HTTPException(status_code=400, detail="alert_id is required to dismiss a watchdog alert.")
        with get_db() as conn:
            try:
                cur = json.loads(_get_app_setting(conn, "dismissed_watchdog_alerts") or "[]")
                items = [str(x) for x in cur if isinstance(x, str)]
            except Exception:
                items = []
            if aid not in items:
                items.append(aid)
            items = items[-200:]
            _upsert_app_setting(conn, "dismissed_watchdog_alerts", json.dumps(items))
    else:
        raise HTTPException(status_code=400, detail="Unsupported alert source for dismissal.")
    with get_db() as conn:
        return _collect_system_alerts(conn)


@app.get("/api/health")
def api_health():
    settings = get_settings()
    plaid = PlaidProvider(settings)
    with get_db() as conn:
        sync_health = _get_sync_health(conn)
        alerts = _collect_system_alerts(conn)
        trial_slots = get_plaid_trial_slot_status(conn)
        tx_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM transactions WHERE COALESCE(is_split_parent, 0) = 0"
        ).fetchone()["cnt"]
        needs_review_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM transactions WHERE COALESCE(is_split_parent, 0) = 0 AND is_hidden = 0 AND COALESCE(is_reviewed, 0) = 0"
        ).fetchone()["cnt"]
        acct_count = conn.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()["cnt"]
    return {
        "status": "ok",
        "current_month": current_month_str(),
        "database_path": settings.database_path,
        "plaid_configured": plaid.is_configured,
        "plaid_env": settings.plaid_env,
        "sync_schedule": f"{settings.sync_hour:02d}:{settings.sync_minute:02d}",
        "sync_enabled": settings.sync_enabled,
        "plaid_trial_slots": trial_slots,
        "sync_health": sync_health,
        "alerts": alerts,
        "counts": {
            "accounts": acct_count,
            "transactions": tx_count,
            "needs_review": needs_review_count,
        },
    }


@app.post("/api/demo/seed")
def api_seed_demo():
    with get_db() as conn:
        return seed_sample_household(conn)


@app.post("/api/demo/reset")
def api_reset_data():
    with get_db() as conn:
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM account_balances")
        conn.execute("DELETE FROM monthly_budgets")
        conn.execute("DELETE FROM rules")
        conn.execute("DELETE FROM bills")
        conn.execute("DELETE FROM accounts")
        conn.execute("DELETE FROM sync_logs")
        conn.execute("DELETE FROM institutions WHERE provider = 'manual' OR external_item_id LIKE 'sim_%'")
        conn.execute("DELETE FROM categories")
        conn.execute("DELETE FROM category_groups")
    init_db()
    return {"reset": True}


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
@app.get("/api/dashboard")
def api_dashboard(month: Optional[str] = Query(default=None)):
    with get_db() as conn:
        sync_health = _get_sync_health(conn)
        alerts = _collect_system_alerts(conn)
        budget = get_monthly_budget_view(conn, month=month)
        net_worth = get_net_worth_history(conn)
        accounts = _list_accounts_with_latest_balance(conn)
        account_group_order = _get_account_group_order(conn)
        logo_map = _build_merchant_logo_map(conn)
        recent_rows = conn.execute(
            f"""
            {TX_JOINED_SELECT}
            WHERE t.is_hidden = 0 AND COALESCE(t.is_split_parent, 0) = 0 AND a.is_hidden = 0
            ORDER BY t.tx_date DESC, t.id DESC
            LIMIT 10
            """
        ).fetchall()
        needs_review_rows = conn.execute(
            f"""
            {TX_JOINED_SELECT}
            WHERE t.is_hidden = 0
              AND COALESCE(t.is_split_parent, 0) = 0
              AND a.is_hidden = 0
              AND COALESCE(t.is_reviewed, 0) = 0
            ORDER BY t.tx_date DESC, t.id DESC
            LIMIT 8
            """
        ).fetchall()
        needs_review_total = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            WHERE t.is_hidden = 0
              AND COALESCE(t.is_split_parent, 0) = 0
              AND a.is_hidden = 0
              AND COALESCE(t.is_reviewed, 0) = 0
            """
        ).fetchone()["cnt"]

    return {
        "month": budget["month"],
        "sync_health": sync_health,
        "alerts": alerts,
        "budget": budget,
        "net_worth": net_worth,
        "accounts": accounts,
        "account_group_order": account_group_order,
        "recent_transactions": [_attach_tx_brand(dict(r), logo_map=logo_map) for r in recent_rows],
        "needs_review_transactions": [_attach_tx_brand(dict(r), logo_map=logo_map) for r in needs_review_rows],
        "needs_review_count": int(needs_review_total),
    }


# ---------------------------------------------------------------------------
# Institutions, Plaid Config, Link, Sync & Local Simulator
# ---------------------------------------------------------------------------
@app.get("/api/institutions")
def api_list_institutions():
    settings = get_settings()
    plaid = PlaidProvider(settings)
    with get_db() as conn:
        health = _get_sync_health(conn)
        slots = get_plaid_trial_slot_status(conn)
        logs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT sl.*, i.name AS institution_name
                FROM sync_logs sl
                LEFT JOIN institutions i ON i.id = sl.institution_id
                ORDER BY sl.id DESC
                LIMIT 25
                """
            ).fetchall()
        ]
    return {
        "plaid_configured": plaid.is_configured,
        "plaid_client_id_masked": (
            f"{settings.plaid_client_id[:4]}••••{settings.plaid_client_id[-3:]}"
            if len(settings.plaid_client_id) > 7
            else ("Configured" if settings.plaid_client_id else "")
        ),
        "plaid_env": settings.plaid_env,
        "plaid_redirect_uri": settings.plaid_redirect_uri,
        "plaid_trial_item_cap": settings.plaid_trial_item_cap,
        "sync_enabled": settings.sync_enabled,
        "sync_hour": settings.sync_hour,
        "sync_minute": settings.sync_minute,
        "daily_sync_interval_minutes": settings.daily_sync_interval_minutes,
        "plaid_trial_slots": slots,
        "institutions": health["institutions"],
        "sync_logs": logs,
    }


@app.put("/api/settings/plaid")
def api_save_plaid_settings(payload: PlaidSettingsPayload):
    settings = get_settings()
    with get_db() as conn:
        if payload.plaid_client_id is not None:
            _upsert_app_setting(conn, "plaid_client_id", payload.plaid_client_id.strip())
        if payload.plaid_secret is not None and payload.plaid_secret.strip() != "":
            enc = encrypt_secret(payload.plaid_secret.strip(), settings.secret_key_path)
            _upsert_app_setting(conn, "plaid_secret_encrypted", enc or "")
        if payload.plaid_env is not None and payload.plaid_env in ("production", "sandbox"):
            _upsert_app_setting(conn, "plaid_env", payload.plaid_env)
        if payload.plaid_redirect_uri is not None:
            clean_redirect = payload.plaid_redirect_uri.strip()
            if clean_redirect and not clean_redirect.startswith("https://"):
                raise HTTPException(
                    status_code=400,
                    detail="Plaid OAuth Redirect URI must be an HTTPS URL (e.g. https://budget.yourdomain.com/).",
                )
            _upsert_app_setting(conn, "plaid_redirect_uri", clean_redirect)
        if payload.plaid_trial_item_cap is not None:
            _upsert_app_setting(conn, "plaid_trial_item_cap", str(max(0, int(payload.plaid_trial_item_cap))))
        if payload.sync_enabled is not None:
            _upsert_app_setting(conn, "sync_enabled", "true" if payload.sync_enabled else "false")
        if payload.sync_hour is not None:
            _upsert_app_setting(conn, "sync_hour", str(payload.sync_hour))
        if payload.sync_minute is not None:
            _upsert_app_setting(conn, "sync_minute", str(payload.sync_minute))
        if payload.daily_sync_interval_minutes is not None:
            raw_iv = int(payload.daily_sync_interval_minutes)
            clamped_iv = 0 if raw_iv <= 0 else max(15, min(1440, raw_iv))
            _upsert_app_setting(conn, "daily_sync_interval_minutes", str(clamped_iv))
        _upsert_app_setting(conn, "plaid_last_error", "")
    updated = get_settings()
    return {
        "saved": True,
        "plaid_configured": bool(updated.plaid_client_id and updated.plaid_secret),
        "plaid_env": updated.plaid_env,
        "sync_schedule": f"{updated.sync_hour:02d}:{updated.sync_minute:02d}",
        "daily_sync_interval_minutes": updated.daily_sync_interval_minutes,
    }


@app.post("/api/plaid/link-token")
def api_create_plaid_link_token(payload: PlaidLinkTokenRequest):
    plaid = PlaidProvider()
    update_token: Optional[str] = None
    product_scope = payload.product_scope

    if payload.institution_id_for_update is not None:
        with get_db() as conn:
            inst = conn.execute(
                "SELECT * FROM institutions WHERE id = ? AND provider = 'plaid'",
                (payload.institution_id_for_update,),
            ).fetchone()
            if not inst:
                return JSONResponse(
                    status_code=404,
                    content={
                        "detail": "Plaid institution not found",
                        "error_type": "NOT_FOUND",
                        "error_code": "INSTITUTION_NOT_FOUND",
                        "error_message": "Plaid institution not found",
                    },
                )
            update_token = decrypt_secret(inst["encrypted_credentials"])
            if not update_token:
                msg = f"Missing encrypted Plaid access token for '{inst['name']}'"
                logger.warning("Update Mode /api/plaid/link-token failed: %s", msg)
                return JSONResponse(
                    status_code=400,
                    content={
                        "detail": msg,
                        "error_type": "INVALID_INPUT",
                        "error_code": "MISSING_ACCESS_TOKEN",
                        "error_message": msg,
                    },
                )
            product_scope = inst["product_scope"] or "transactions"

    try:
        res = plaid.create_link_token(
            product_scope=product_scope,
            access_token_for_update=update_token,
            redirect_uri=payload.redirect_uri,
        )
        _set_service_error("plaid_last_error", "")
        return res
    except PlaidApiError as exc:
        err_msg = str(exc)
        logger.warning(
            "Plaid /link/token/create failed (mode=%s): error_type=%s error_code=%s error_message=%s",
            "update" if update_token else "create",
            exc.error_type,
            exc.error_code,
            err_msg,
        )
        _set_service_error("plaid_last_error", err_msg)
        return JSONResponse(
            status_code=400,
            content={
                "detail": f"{exc.error_code + ': ' if exc.error_code else ''}{err_msg}",
                "error_type": exc.error_type,
                "error_code": exc.error_code,
                "error_message": err_msg,
            },
        )
    except (PlaidBillingGuardrailError, ValueError) as exc:
        err_msg = str(exc)
        logger.warning("Plaid /link/token/create rejected: %s", err_msg)
        _set_service_error("plaid_last_error", err_msg)
        return JSONResponse(
            status_code=400,
            content={
                "detail": err_msg,
                "error_type": "GUARDRAIL_ERROR",
                "error_code": "PLAID_GUARDRAIL",
                "error_message": err_msg,
            },
        )
    except Exception as exc:
        err_msg = f"Plaid request failed: {exc}"
        logger.exception("Unexpected error in /api/plaid/link-token: %s", exc)
        _set_service_error("plaid_last_error", err_msg)
        return JSONResponse(
            status_code=502,
            content={
                "detail": err_msg,
                "error_type": "API_ERROR",
                "error_code": "PLAID_REQUEST_FAILED",
                "error_message": err_msg,
            },
        )


@app.post("/api/plaid/exchange")
def api_exchange_plaid_token(payload: PlaidExchangeRequest):
    err_detail: Optional[str] = None
    with get_db() as conn:
        try:
            res = link_plaid_institution(
                conn,
                public_token=payload.public_token,
                institution_name=payload.institution_name,
                plaid_institution_id=payload.plaid_institution_id,
                product_scope=payload.product_scope,
                force_duplicate=payload.force_duplicate,
            )
            _upsert_app_setting(conn, "plaid_last_error", "")
            return res
        except (PlaidBillingGuardrailError, PlaidApiError, ValueError) as exc:
            err_detail = str(exc)
        except Exception as exc:
            err_detail = f"Plaid token exchange failed: {exc}"
    _set_service_error("plaid_last_error", err_detail)
    raise HTTPException(status_code=400, detail=err_detail)


class _LocalSimulatedPlaidProvider(SyncProvider):
    provider_name = "plaid"

    def __init__(self, step: str = "initial"):
        self.step = step

    def sync_institution(
        self,
        decrypted_credential: str,
        sync_cursor: Optional[str] = None,
        product_scope: str = "transactions",
    ) -> ProviderSyncResult:
        today_iso = date.today().isoformat()
        accounts = [
            NormalizedAccount(
                external_account_id="sim_capone_chk",
                name="Capital One 360 Checking (Sim)",
                official_name="Capital One 360 Checking",
                mask="4410",
                account_type="checking",
                current_balance=6420.80 if self.step == "initial" else 6352.40,
                available_balance=6420.80,
            ),
            NormalizedAccount(
                external_account_id="sim_capone_venture",
                name="Venture X Card (Sim)",
                official_name="Capital One Venture X",
                mask="8829",
                account_type="credit",
                current_balance=-612.50 if self.step == "initial" else -680.90,
                available_balance=19319.10,
                credit_limit=20000.0,
            ),
        ]
        if self.step == "initial" or not sync_cursor:
            return ProviderSyncResult(
                accounts=accounts,
                added=[
                    NormalizedTransaction(
                        external_tx_id="sim_tx_pending_1",
                        external_account_id="sim_capone_venture",
                        tx_date=today_iso,
                        amount=-24.80,
                        merchant_raw="SQ *SWEETGREEN 0042",
                        merchant_clean="SQ *SWEETGREEN 0042",
                        is_pending=True,
                    ),
                    NormalizedTransaction(
                        external_tx_id="sim_tx_posted_1",
                        external_account_id="sim_capone_venture",
                        tx_date=today_iso,
                        amount=-128.50,
                        merchant_raw="WHOLEFDS MKT #10208",
                        merchant_clean="WHOLEFDS MKT #10208",
                        is_pending=False,
                    ),
                ],
                next_cursor="sim_cursor_v1",
                status="ok",
            )
        return ProviderSyncResult(
            accounts=accounts,
            added=[
                NormalizedTransaction(
                    external_tx_id=f"sim_tx_posted_{sync_cursor[-2:]}",
                    pending_external_tx_id="sim_tx_pending_1",
                    external_account_id="sim_capone_venture",
                    tx_date=today_iso,
                    amount=-24.80,
                    merchant_raw="SQ *SWEETGREEN 0042",
                    merchant_clean="SQ *SWEETGREEN 0042",
                    is_pending=False,
                )
            ],
            next_cursor="sim_cursor_v2",
            status="ok",
        )


@app.post("/api/plaid/simulate")
def api_simulate_plaid(payload: PlaidSimulateRequest):
    with get_db() as conn:
        sim_inst = conn.execute(
            "SELECT * FROM institutions WHERE external_item_id = 'sim_item_capone'"
        ).fetchone()

        if payload.action == "link_and_sync":
            if not sim_inst:
                enc = encrypt_secret("sim-access-token-capone")
                cur = conn.execute(
                    """
                    INSERT INTO institutions (
                        provider, external_item_id, plaid_institution_id, product_scope,
                        name, encrypted_credentials, status
                    ) VALUES ('plaid', 'sim_item_capone', 'ins_sim_capone', 'transactions', 'Capital One (Simulated OAuth)', ?, 'ok')
                    """,
                    (enc,),
                )
                inst_id = int(cur.lastrowid)
                res = sync_single_institution(conn, inst_id, provider=_LocalSimulatedPlaidProvider("initial"), force_write=True)
                return {"action": "linked", "institution_id": inst_id, "sync": res}
            inst_id = int(sim_inst["id"])
            res = sync_single_institution(conn, inst_id, provider=_LocalSimulatedPlaidProvider("followup"), force_write=True)
            return {"action": "synced_followup", "institution_id": inst_id, "sync": res}

        target_id = payload.institution_id or (int(sim_inst["id"]) if sim_inst else None)
        if not target_id:
            raise HTTPException(status_code=400, detail="Link simulated institution first.")

        if payload.action == "trigger_reauth":
            conn.execute(
                """
                UPDATE institutions
                SET status = 'needs_reauth',
                    last_error = 'ITEM_LOGIN_REQUIRED: Bank OAuth consent expired — use Update Mode to re-authenticate.'
                WHERE id = ?
                """,
                (target_id,),
            )
            conn.execute(
                """
                INSERT INTO sync_logs (institution_id, started_at, finished_at, status, message)
                VALUES (?, ?, ?, 'needs_reauth', 'ITEM_LOGIN_REQUIRED')
                """,
                (target_id, utc_now_iso(), utc_now_iso()),
            )
            return {"action": "trigger_reauth", "institution_id": target_id}

        if payload.action == "resolve_reauth":
            res = sync_single_institution(conn, target_id, provider=_LocalSimulatedPlaidProvider("followup"), force_write=True)
            return {"action": "resolved_reauth", "institution_id": target_id, "sync": res}

        raise HTTPException(status_code=400, detail=f"Unknown simulation action: {payload.action}")


@app.post("/api/institutions/{institution_id}/mark-reauth-complete")
def api_mark_reauth_complete(institution_id: int):
    err_detail: Optional[str] = None
    with get_db() as conn:
        inst = conn.execute("SELECT * FROM institutions WHERE id = ?", (institution_id,)).fetchone()
        if not inst:
            raise HTTPException(status_code=404, detail="Institution not found")
        if str(inst["external_item_id"] or "").startswith("sim_"):
            return sync_single_institution(conn, institution_id, provider=_LocalSimulatedPlaidProvider("followup"), force_write=True)
        try:
            res = sync_single_institution(conn, institution_id, force_write=True)
            if res.get("status") == "ok":
                _upsert_app_setting(conn, "plaid_last_error", "")
            return res
        except Exception as exc:
            err_detail = str(exc)
    _set_service_error("plaid_last_error", err_detail)
    raise HTTPException(status_code=400, detail=err_detail)


@app.post("/api/institutions/refresh-logos")
def api_refresh_institution_logos(force: bool = Query(default=False)):
    with get_db() as conn:
        return refresh_all_institution_logos(conn, force=force)


@app.post("/api/institutions/{institution_id}/disconnect")
def api_disconnect_institution(institution_id: int):
    err_detail: Optional[str] = None
    with get_db() as conn:
        try:
            res = disconnect_plaid_institution(conn, institution_id)
            _upsert_app_setting(conn, "plaid_last_error", "")
            return res
        except (PlaidBillingGuardrailError, PlaidApiError, ValueError) as exc:
            err_detail = str(exc)
        except Exception as exc:
            err_detail = f"Disconnect failed: {exc}"
    _set_service_error("plaid_last_error", err_detail)
    raise HTTPException(status_code=400, detail=err_detail)


@app.post("/api/sync/run")
def api_run_sync(payload: SyncRunRequest):
    err_detail: Optional[str] = None
    reconcile_days = 30 if payload.reset_cursor else None
    if payload.institution_id is not None:
        inst_name = f"Bank #{payload.institution_id}"
        with get_db() as conn:
            try:
                single_daily_only = bool(payload.daily_only) if payload.daily_only is not None else False
                inst = conn.execute("SELECT * FROM institutions WHERE id = ?", (payload.institution_id,)).fetchone()
                if inst and inst["name"]:
                    inst_name = str(inst["name"])
                if inst and str(inst["external_item_id"] or "").startswith("sim_"):
                    res = sync_single_institution(
                        conn,
                        payload.institution_id,
                        provider=_LocalSimulatedPlaidProvider("followup"),
                        force_write=True,
                        daily_only=single_daily_only,
                        reset_cursor=payload.reset_cursor,
                        reconcile_only_recent_days=reconcile_days,
                    )
                    res.setdefault("institution_name", inst_name)
                    return {"results": [res]}
                res = sync_single_institution(
                    conn,
                    payload.institution_id,
                    force_write=payload.force_write or payload.reset_cursor,
                    daily_only=single_daily_only,
                    reset_cursor=payload.reset_cursor,
                    reconcile_only_recent_days=reconcile_days,
                )
                res.setdefault("institution_name", inst_name)
                return {"results": [res]}
            except Exception as exc:
                err_detail = f"{inst_name}: {exc}"
                try:
                    with get_db() as err_conn:
                        record_institution_sync_exception(err_conn, payload.institution_id, str(exc))
                except Exception:
                    pass
        raise HTTPException(status_code=400, detail=err_detail)

    # Sync All defaults to daily_only=True so monthly/manual (2FA) institutions are never touched.
    # Isolate each institution in its own transaction + try/except so one bank failing never aborts or rolls back others.
    all_daily_only = True if payload.daily_only is None else bool(payload.daily_only)
    with get_db() as conn:
        inst_rows = [
            (int(r["id"]), str(r["external_item_id"] or ""), str(r["name"] or f"Bank #{r['id']}"))
            for r in conn.execute("SELECT id, external_item_id, name FROM institutions WHERE provider != 'manual' ORDER BY id ASC").fetchall()
        ]
    results = []
    for inst_id, ext_item_id, inst_name in inst_rows:
        started = utc_now_iso()
        try:
            with get_db() as conn:
                if ext_item_id.startswith("sim_"):
                    res = sync_single_institution(
                        conn,
                        inst_id,
                        provider=_LocalSimulatedPlaidProvider("followup"),
                        force_write=payload.force_write or payload.reset_cursor,
                        daily_only=all_daily_only,
                        reset_cursor=payload.reset_cursor,
                        reconcile_only_recent_days=reconcile_days,
                    )
                else:
                    res = sync_single_institution(
                        conn,
                        inst_id,
                        force_write=payload.force_write or payload.reset_cursor,
                        daily_only=all_daily_only,
                        reset_cursor=payload.reset_cursor,
                        reconcile_only_recent_days=reconcile_days,
                    )
                res.setdefault("institution_name", inst_name)
                results.append(res)
        except Exception as exc:
            logger.exception("Sync All failed for institution %s (%s): %s", inst_id, inst_name, exc)
            try:
                with get_db() as err_conn:
                    record_institution_sync_exception(err_conn, inst_id, str(exc), started_at=started)
            except Exception:
                pass
            results.append({
                "institution_id": inst_id,
                "institution_name": inst_name,
                "status": "error",
                "error": str(exc),
            })
    return {"results": results}


# ---------------------------------------------------------------------------
# Accounts & Manual Monthly Check-In
# ---------------------------------------------------------------------------
@app.get("/api/accounts")
def api_list_accounts():
    with get_db() as conn:
        return {
            "accounts": _list_accounts_with_latest_balance(conn),
            "account_group_order": _get_account_group_order(conn),
        }


@app.post("/api/accounts")
def api_create_account(payload: AccountCreatePayload):
    with get_db() as conn:
        inst_id: Optional[int] = None
        if payload.institution_name and payload.institution_name.strip():
            iname = payload.institution_name.strip()
            existing_inst = conn.execute(
                "SELECT id FROM institutions WHERE provider = 'manual' AND lower(name) = lower(?)",
                (iname,),
            ).fetchone()
            if existing_inst:
                inst_id = int(existing_inst["id"])
            else:
                cur_i = conn.execute(
                    "INSERT INTO institutions (provider, name, status) VALUES ('manual', ?, 'ok')",
                    (iname,),
                )
                inst_id = int(cur_i.lastrowid)

        zpid_clean: Optional[str] = None
        zillow_url: Optional[str] = None
        if payload.zillow_zpid and payload.zillow_zpid.strip():
            try:
                zpid_clean = extract_zpid(payload.zillow_zpid)
                zillow_url = f"https://www.zillow.com/homedetails/{zpid_clean}_zpid/"
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        sync_start_clean: Optional[str] = None
        if payload.sync_start_date and payload.sync_start_date.strip():
            cleaned_sd = payload.sync_start_date.strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned_sd):
                raise HTTPException(status_code=400, detail="sync_start_date must be YYYY-MM-DD or empty")
            sync_start_clean = cleaned_sd

        next_sort_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 AS next_ord FROM accounts").fetchone()
        next_sort = int(next_sort_row["next_ord"] if next_sort_row else 10)

        cur = conn.execute(
            """
            INSERT INTO accounts (
                institution_id, name, mask, account_type,
                tracking_mode, sync_cadence, sync_day, sync_start_date, owner,
                sort_order, zillow_zpid, zillow_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                inst_id,
                payload.name.strip(),
                payload.mask,
                payload.account_type,
                payload.tracking_mode,
                payload.sync_cadence,
                payload.sync_day,
                sync_start_clean,
                payload.owner or "Joint",
                next_sort,
                zpid_clean,
                zillow_url,
            ),
        )
        acct_id = int(cur.lastrowid)

        if payload.initial_balance is not None:
            bal = float(payload.initial_balance)
            conn.execute(
                """
                INSERT INTO account_balances (account_id, balance_date, current_balance, source)
                VALUES (?, ?, ?, 'manual')
                """,
                (acct_id, date.today().strftime("%Y-%m-%d"), round(bal, 2)),
            )

        return {"id": acct_id}


@app.post("/api/accounts/bulk-create")
def api_bulk_create_accounts(payload: BulkAccountCreatePayload):
    if not payload.accounts:
        return {"created": [], "existing": [], "account_map": {}}

    created: List[Dict[str, Any]] = []
    existing: List[Dict[str, Any]] = []
    account_map: Dict[str, int] = {}

    with get_db() as conn:
        next_sort_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM accounts").fetchone()
        next_sort = int(next_sort_row["m"] if next_sort_row else 0)
        existing_by_key = {
            normalize_account_name_key(r["name"]): dict(r)
            for r in conn.execute("SELECT id, name FROM accounts").fetchall()
        }

        for item in payload.accounts:
            clean_name = (item.name or "").strip()
            if not clean_name:
                continue

            csv_key = (item.csv_name or clean_name).strip()
            name_key = normalize_account_name_key(clean_name)
            dup = existing_by_key.get(name_key)
            if dup:
                aid = int(dup["id"])
                existing.append({"id": aid, "name": dup["name"], "csv_name": csv_key})
                account_map[csv_key] = aid
                continue

            sync_start_clean: Optional[str] = None
            if item.sync_start_date and item.sync_start_date.strip():
                cleaned_sd = item.sync_start_date.strip()
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned_sd):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid Ignore Plaid Before date for '{clean_name}' (use YYYY-MM-DD).",
                    )
                sync_start_clean = cleaned_sd

            inst_id: Optional[int] = None
            if item.institution_name and item.institution_name.strip():
                iname = item.institution_name.strip()
                existing_inst = conn.execute(
                    "SELECT id FROM institutions WHERE provider = 'manual' AND lower(name) = lower(?)",
                    (iname,),
                ).fetchone()
                if existing_inst:
                    inst_id = int(existing_inst["id"])
                else:
                    cur_i = conn.execute(
                        "INSERT INTO institutions (provider, name, status) VALUES ('manual', ?, 'ok')",
                        (iname,),
                    )
                    inst_id = int(cur_i.lastrowid)

            mask_clean = (item.mask or "").strip()[:4] or None
            acct_type = (item.account_type or "checking").strip().lower()
            if acct_type not in ("checking", "savings", "credit", "investment", "loan", "asset"):
                acct_type = "checking"
            tracking = item.tracking_mode if item.tracking_mode in ("transactions", "balance_only") else "transactions"
            cadence = item.sync_cadence if item.sync_cadence in ("daily", "weekly", "monthly", "manual") else "manual"

            next_sort += 10
            cur = conn.execute(
                """
                INSERT INTO accounts (
                    institution_id, name, mask, account_type,
                    tracking_mode, sync_cadence, sync_day, sync_start_date, owner, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inst_id,
                    clean_name,
                    mask_clean,
                    acct_type,
                    tracking,
                    cadence,
                    item.sync_day,
                    sync_start_clean,
                    (item.owner or "Joint").strip() or "Joint",
                    next_sort,
                ),
            )
            aid = int(cur.lastrowid)

            if item.initial_balance is not None:
                conn.execute(
                    """
                    INSERT INTO account_balances (account_id, balance_date, current_balance, source)
                    VALUES (?, ?, ?, 'manual')
                    """,
                    (aid, date.today().strftime("%Y-%m-%d"), round(float(item.initial_balance), 2)),
                )

            created.append({"id": aid, "name": clean_name, "csv_name": csv_key})
            existing_by_key[name_key] = {"id": aid, "name": clean_name}
            account_map[csv_key] = aid

    return {"created": created, "existing": existing, "account_map": account_map}


@app.post("/api/accounts/reorder")
def api_reorder_accounts(payload: AccountReorderPayload):
    if not payload.ordered_ids:
        return {"reordered": 0}
    with get_db() as conn:
        for idx, aid in enumerate(payload.ordered_ids, start=1):
            conn.execute(
                "UPDATE accounts SET sort_order = ? WHERE id = ?",
                (idx * 10, int(aid)),
            )
    return {"reordered": len(payload.ordered_ids)}


@app.post("/api/accounts/group-order")
def api_save_account_group_order(payload: AccountGroupOrderPayload):
    cleaned = _sanitize_account_group_order(payload.group_order)
    with get_db() as conn:
        _upsert_app_setting(conn, "account_group_order", json.dumps(cleaned))
    return {"group_order": cleaned}


@app.post("/api/accounts/{manual_account_id}/attach-plaid")
def api_attach_plaid_to_manual_account(manual_account_id: int, payload: AccountAttachPlaidPayload):
    with get_db() as conn:
        try:
            return takeover_manual_account_with_plaid(
                conn,
                manual_account_id=manual_account_id,
                plaid_account_id=payload.plaid_account_id,
                sync_start_date=payload.sync_start_date,
                disconnect_old_institution=payload.disconnect_old_institution,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/accounts/{account_id}")
def api_update_account(account_id: int, payload: AccountUpdatePayload):
    fields = []
    params: List[Any] = []
    for key in ("name", "mask", "account_type", "tracking_mode", "sync_cadence", "sync_day", "owner", "is_hidden", "sort_order"):
        val = getattr(payload, key)
        if val is not None:
            fields.append(f"{key} = ?")
            params.append(val)
    if payload.sync_start_date is not None:
        cleaned = payload.sync_start_date.strip()
        if cleaned and not re.match(r"^\d{4}-\d{2}-\d{2}$", cleaned):
            raise HTTPException(status_code=400, detail="sync_start_date must be YYYY-MM-DD or empty")
        fields.append("sync_start_date = ?")
        params.append(cleaned or None)
    if payload.zillow_zpid is not None:
        cleaned_z = payload.zillow_zpid.strip()
        if cleaned_z:
            try:
                zpid_clean = extract_zpid(cleaned_z)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            fields.append("zillow_zpid = ?")
            params.append(zpid_clean)
            fields.append("zillow_url = ?")
            params.append(f"https://www.zillow.com/homedetails/{zpid_clean}_zpid/")
        else:
            fields.append("zillow_zpid = ?")
            params.append(None)
            fields.append("zillow_url = ?")
            params.append(None)
    if payload.display_group is not None:
        cleaned_dg = payload.display_group.strip()
        if cleaned_dg and cleaned_dg not in DEFAULT_ACCOUNT_GROUP_ORDER:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid display_group '{cleaned_dg}'. Allowed: {DEFAULT_ACCOUNT_GROUP_ORDER}",
            )
        fields.append("display_group = ?")
        params.append(cleaned_dg or None)

    with get_db() as conn:
        if payload.institution_name is not None:
            iname = payload.institution_name.strip()
            cur_row = conn.execute(
                """
                SELECT a.institution_id, i.provider
                FROM accounts a
                LEFT JOIN institutions i ON i.id = a.institution_id
                WHERE a.id = ?
                """,
                (account_id,),
            ).fetchone()
            # Only reassign institution_id for non-Plaid accounts (Plaid accounts stay bound to their Plaid Item)
            if cur_row and cur_row["provider"] != "plaid":
                if not iname:
                    fields.append("institution_id = ?")
                    params.append(None)
                else:
                    existing_inst = conn.execute(
                        "SELECT id FROM institutions WHERE provider = 'manual' AND lower(name) = lower(?)",
                        (iname,),
                    ).fetchone()
                    if existing_inst:
                        new_inst_id = int(existing_inst["id"])
                    else:
                        cur_i = conn.execute(
                            "INSERT INTO institutions (provider, name, status) VALUES ('manual', ?, 'ok')",
                            (iname,),
                        )
                        new_inst_id = int(cur_i.lastrowid)
                    fields.append("institution_id = ?")
                    params.append(new_inst_id)

        if not fields:
            return {"updated": False}
        params.append(account_id)
        conn.execute(f"UPDATE accounts SET {', '.join(fields)} WHERE id = ?", params)
    return {"updated": True}


class ZillowSettingsPayload(BaseModel):
    rapidapi_key: Optional[str] = None
    rapidapi_zillow_host: Optional[str] = None


class ZillowPropertyCreatePayload(BaseModel):
    name: Optional[str] = None
    zillow_zpid: str
    sync_cadence: str = "weekly"  # 'weekly' | 'monthly' | 'manual'
    sync_day: int = Field(default=1, ge=1, le=28)
    owner: str = "Joint"
    initial_balance: Optional[float] = None
    fetch_now: bool = True


@app.get("/api/zillow/settings")
def api_zillow_get_settings():
    s = get_settings()
    return {
        "configured": bool(s.rapidapi_key.strip()),
        "has_api_key": bool(s.rapidapi_key.strip()),
        "host": s.rapidapi_zillow_host,
    }


@app.put("/api/zillow/settings")
def api_zillow_save_settings(payload: ZillowSettingsPayload):
    s = get_settings()
    with get_db() as conn:
        if payload.rapidapi_key is not None and payload.rapidapi_key.strip():
            enc = encrypt_secret(payload.rapidapi_key.strip(), s.secret_key_path)
            if enc:
                _upsert_app_setting(conn, "rapidapi_key_encrypted", enc)
        if payload.rapidapi_zillow_host is not None and payload.rapidapi_zillow_host.strip():
            _upsert_app_setting(conn, "rapidapi_zillow_host", payload.rapidapi_zillow_host.strip())
        _upsert_app_setting(conn, "rapidapi_last_error", "")
    updated = get_settings()
    return {
        "configured": bool(updated.rapidapi_key.strip()),
        "has_api_key": bool(updated.rapidapi_key.strip()),
        "host": updated.rapidapi_zillow_host,
    }


@app.post("/api/zillow/properties")
def api_zillow_create_property(payload: ZillowPropertyCreatePayload):
    try:
        zpid_clean = extract_zpid(payload.zillow_zpid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cadence = payload.sync_cadence if payload.sync_cadence in ("weekly", "monthly", "manual") else "weekly"
    zillow_url = f"https://www.zillow.com/homedetails/{zpid_clean}_zpid/"
    acct_name = (payload.name or "").strip() or f"Home (ZPID {zpid_clean})"

    settings = get_settings()
    with get_db() as conn:
        existing_inst = conn.execute(
            "SELECT id FROM institutions WHERE provider = 'manual' AND lower(name) = 'zillow'"
        ).fetchone()
        if existing_inst:
            inst_id = int(existing_inst["id"])
        else:
            cur_i = conn.execute(
                "INSERT INTO institutions (provider, name, status) VALUES ('manual', 'Zillow', 'ok')"
            )
            inst_id = int(cur_i.lastrowid)

        cur = conn.execute(
            """
            INSERT INTO accounts (
                institution_id, name, account_type, tracking_mode,
                sync_cadence, sync_day, owner, zillow_zpid, zillow_url
            ) VALUES (?, ?, 'asset', 'balance_only', ?, ?, ?, ?, ?)
            """,
            (
                inst_id,
                acct_name,
                cadence,
                payload.sync_day,
                payload.owner or "Joint",
                zpid_clean,
                zillow_url,
            ),
        )
        acct_id = int(cur.lastrowid)

        if payload.initial_balance is not None:
            conn.execute(
                """
                INSERT INTO account_balances (account_id, balance_date, current_balance, source)
                VALUES (?, ?, ?, 'manual')
                """,
                (acct_id, date.today().isoformat(), round(float(payload.initial_balance), 2)),
            )

        sync_res: Optional[Dict[str, Any]] = None
        sync_error: Optional[str] = None
        if payload.fetch_now and settings.rapidapi_key.strip():
            try:
                sync_res = sync_zillow_account(conn, acct_id, settings=settings, force=True)
                _upsert_app_setting(conn, "rapidapi_last_error", "")
                # If user didn't pass a custom name, auto-name from Zillow street address!
                if not (payload.name or "").strip():
                    street = (sync_res.get("property_meta") or {}).get("street_address")
                    if street:
                        conn.execute("UPDATE accounts SET name = ? WHERE id = ?", (street, acct_id))
                        acct_name = street
            except (ZillowApiError, ValueError) as exc:
                sync_error = str(exc)
                _upsert_app_setting(conn, "rapidapi_last_error", sync_error[:280])

    return {
        "id": acct_id,
        "name": acct_name,
        "zillow_zpid": zpid_clean,
        "zillow_url": zillow_url,
        "sync": sync_res,
        "sync_error": sync_error,
    }


@app.post("/api/accounts/{account_id}/zillow-refresh")
def api_zillow_refresh_account(account_id: int):
    settings = get_settings()
    err_detail: Optional[str] = None
    err_status = 502
    with get_db() as conn:
        try:
            res = sync_zillow_account(conn, account_id, settings=settings, force=True)
            _upsert_app_setting(conn, "rapidapi_last_error", "")
            return res
        except ValueError as exc:
            err_detail = str(exc)
            err_status = 404
        except ZillowApiError as exc:
            err_detail = str(exc)
            err_status = 502
            _upsert_app_setting(conn, "rapidapi_last_error", err_detail[:280])
            # Exit `with get_db()` normally so property_meta.last_zestimate_error & rapidapi_last_error COMMIT!
    raise HTTPException(status_code=err_status, detail=err_detail)


@app.post("/api/accounts/{account_id}/clear-deleted-tombstones")
def api_clear_account_tombstones(account_id: int):
    reconciled: Optional[Dict[str, Any]] = None
    with get_db() as conn:
        unblocked_ids = {
            str(r["external_tx_id"]).strip()
            for r in conn.execute(
                "SELECT external_tx_id FROM deleted_external_tx_ids WHERE account_id = ?",
                (account_id,),
            ).fetchall()
            if (r["external_tx_id"] or "").strip()
        }
        cleared = clear_deleted_tombstones(conn, account_id=account_id)
        acct_inst = conn.execute(
            """
            SELECT i.id AS inst_id, i.provider, i.product_scope, i.external_item_id
            FROM accounts a
            JOIN institutions i ON i.id = a.institution_id
            WHERE a.id = ?
            """,
            (account_id,),
        ).fetchone()
        if (
            acct_inst
            and acct_inst["provider"] == "plaid"
            and (acct_inst["product_scope"] or "transactions") == "transactions"
        ):
            inst_id = int(acct_inst["inst_id"])
            # Reset incremental cursor so Plaid re-delivers unblocked & newly-posted transactions ($0 free)
            conn.execute("UPDATE institutions SET sync_cursor = NULL WHERE id = ?", (inst_id,))
            is_sim = str(acct_inst["external_item_id"] or "").startswith("sim_")
            plaid = PlaidProvider()
            if not is_sim and plaid.is_configured:
                try:
                    reconciled = sync_single_institution(
                        conn,
                        inst_id,
                        provider=plaid,
                        force_write=True,
                        reset_cursor=True,
                        reconcile_only_recent_days=14,
                        unblocked_ext_ids=unblocked_ids or None,
                    )
                except Exception:
                    reconciled = None
    if cleared > 0 or reconciled:
        publish_data_changed(source="plaid_sync", detail="clear_tombstones")
    return {"cleared": cleared, "reconciled": reconciled}


class AccountClosePayload(BaseModel):
    closed_at: Optional[str] = None


@app.post("/api/accounts/{account_id}/close")
def api_close_account(account_id: int, payload: Optional[AccountClosePayload] = None):
    close_date = ((payload.closed_at if payload else None) or "").strip() or date.today().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", close_date):
        raise HTTPException(status_code=400, detail="closed_at must be YYYY-MM-DD")

    with get_db() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Account not found")
        acct = dict(row)

        pre_close_state_raw = acct.get("pre_close_state")
        if not acct.get("is_closed"):
            existing_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT balance_date, current_balance, available_balance, credit_limit, source
                    FROM account_balances
                    WHERE account_id = ? AND balance_date >= ? AND COALESCE(source, '') != 'closed'
                    ORDER BY balance_date ASC
                    """,
                    (account_id, close_date),
                ).fetchall()
            ]
            pre_close_state_raw = json.dumps(
                {
                    "sync_cadence": acct.get("sync_cadence") or "manual",
                    "replaced_balances": existing_rows,
                }
            )

        # Remove any snapshots strictly after close_date so the $0.00 close snapshot is the latest
        # balance (they are saved in pre_close_state and restored if the account is reopened).
        conn.execute(
            "DELETE FROM account_balances WHERE account_id = ? AND balance_date > ?",
            (account_id, close_date),
        )

        # Record a $0.00 snapshot on the close date so current balance & Net Worth go to $0
        # while preserving all earlier historical balance snapshots for Net Worth charts.
        conn.execute(
            """
            INSERT INTO account_balances (
                account_id, balance_date, current_balance, available_balance, credit_limit, source
            ) VALUES (?, ?, 0.0, 0.0, NULL, 'closed')
            ON CONFLICT(account_id, balance_date) DO UPDATE SET
                current_balance = 0.0,
                available_balance = 0.0,
                credit_limit = NULL,
                source = 'closed'
            """,
            (account_id, close_date),
        )

        # Clear any stale Zestimate error so a closed property never triggers alerts
        meta = parse_property_meta(acct.get("property_meta"))
        if meta.get("last_zestimate_error"):
            meta["last_zestimate_error"] = None
            next_meta_json: Optional[str] = json.dumps(meta)
        else:
            next_meta_json = acct.get("property_meta")

        conn.execute(
            """
            UPDATE accounts
            SET is_closed = 1,
                closed_at = ?,
                sync_cadence = 'manual',
                pre_close_state = ?,
                property_meta = ?
            WHERE id = ?
            """,
            (close_date, pre_close_state_raw, next_meta_json, account_id),
        )

    return {
        "closed": True,
        "account_id": account_id,
        "closed_at": close_date,
        "current_balance": 0.0,
    }


@app.post("/api/accounts/{account_id}/reopen")
def api_reopen_account(account_id: int):
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT a.*, i.provider AS institution_provider
            FROM accounts a
            LEFT JOIN institutions i ON i.id = a.institution_id
            WHERE a.id = ?
            """,
            (account_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Account not found")
        acct = dict(row)

        saved_state: Dict[str, Any] = {}
        if acct.get("pre_close_state"):
            try:
                parsed = json.loads(acct["pre_close_state"])
                if isinstance(parsed, dict):
                    saved_state = parsed
            except Exception:
                saved_state = {}

        restored_cadence = saved_state.get("sync_cadence")
        if restored_cadence not in ("daily", "weekly", "monthly", "manual"):
            if (acct.get("zillow_zpid") or "").strip():
                restored_cadence = "weekly"
            elif acct.get("institution_provider") == "plaid":
                restored_cadence = (
                    "monthly"
                    if (acct.get("account_type") or "").lower() in ("investment", "loan", "asset")
                    else "daily"
                )
            else:
                restored_cadence = "manual"

        # Remove synthetic $0 close snapshot(s) and restore any overwritten/trimmed balance snapshots
        conn.execute(
            "DELETE FROM account_balances WHERE account_id = ? AND source = 'closed'",
            (account_id,),
        )
        replaced_list = saved_state.get("replaced_balances")
        if not isinstance(replaced_list, list):
            single = saved_state.get("replaced_balance")
            replaced_list = [single] if isinstance(single, dict) else []
        closed_at = acct.get("closed_at")
        for rep in replaced_list:
            if not isinstance(rep, dict) or rep.get("current_balance") is None:
                continue
            bdate = rep.get("balance_date") or closed_at
            if not bdate:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO account_balances (
                    account_id, balance_date, current_balance, available_balance, credit_limit, source
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    bdate,
                    float(rep["current_balance"]),
                    rep.get("available_balance"),
                    rep.get("credit_limit"),
                    rep.get("source") or "manual",
                ),
            )

        conn.execute(
            """
            UPDATE accounts
            SET is_closed = 0,
                closed_at = NULL,
                sync_cadence = ?,
                pre_close_state = NULL
            WHERE id = ?
            """,
            (restored_cadence, account_id),
        )

        latest = conn.execute(
            """
            SELECT current_balance
            FROM account_balances
            WHERE account_id = ?
            ORDER BY balance_date DESC, id DESC
            LIMIT 1
            """,
            (account_id,),
        ).fetchone()

    return {
        "reopened": True,
        "account_id": account_id,
        "sync_cadence": restored_cadence,
        "current_balance": float(latest["current_balance"]) if latest else None,
    }


@app.delete("/api/accounts/{account_id}")
def api_delete_account(account_id: int):
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT a.id, i.provider
            FROM accounts a
            LEFT JOIN institutions i ON i.id = a.institution_id
            WHERE a.id = ?
            """,
            (account_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Account not found")
        was_plaid = row["provider"] == "plaid"
        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        return {"deleted": True, "was_plaid": was_plaid}


@app.post("/api/balances/checkin")
def api_balance_checkin(payload: BalanceCheckinPayload):
    snap_date = payload.balance_date or date.today().strftime("%Y-%m-%d")
    cur_month = snap_date[:7]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    saved = 0
    with get_db() as conn:
        for item in payload.entries:
            conn.execute(
                """
                INSERT INTO account_balances (
                    account_id, balance_date, current_balance, available_balance, credit_limit, source, balance_updated_at
                ) VALUES (?, ?, ?, ?, ?, 'manual', ?)
                ON CONFLICT(account_id, balance_date) DO UPDATE SET
                    current_balance = excluded.current_balance,
                    available_balance = COALESCE(excluded.available_balance, account_balances.available_balance),
                    credit_limit = COALESCE(excluded.credit_limit, account_balances.credit_limit),
                    source = 'manual',
                    balance_updated_at = excluded.balance_updated_at
                """,
                (
                    item.account_id,
                    snap_date,
                    round(float(item.current_balance), 2),
                    round(float(item.available_balance), 2) if item.available_balance is not None else None,
                    round(float(item.credit_limit), 2) if item.credit_limit is not None else None,
                    now_iso,
                ),
            )
            conn.execute(
                "UPDATE accounts SET last_written_month = ?, last_written_date = ?, balance_updated_at = ? WHERE id = ?",
                (cur_month, snap_date, now_iso, item.account_id),
            )
            saved += 1
    return {"saved": saved, "balance_date": snap_date}


@app.get("/api/balances/history")
def api_balance_history(
    account_id: Optional[int] = Query(default=None),
    account_ids: Optional[str] = Query(default=None),
    group: Optional[str] = Query(default=None),
    include_closed: bool = Query(default=False),
):
    parsed_ids: Optional[List[int]] = None
    if account_id is not None:
        parsed_ids = [int(account_id)]
    elif account_ids:
        parsed_ids = []
        for raw in account_ids.split(","):
            raw = raw.strip()
            if raw:
                try:
                    parsed_ids.append(int(raw))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=f"Invalid account_id '{raw}'") from exc

    with get_db() as conn:
        return get_balance_history(
            conn,
            account_ids=parsed_ids,
            group=group,
            include_closed=include_closed,
        )


@app.get("/api/investments/ticker-returns")
def api_investment_ticker_returns(tickers: str = Query(default="")):
    symbols = [t.strip().upper() for t in tickers.split(",") if t.strip()][:40]
    return {"returns": get_ticker_returns(symbols)}


@app.delete("/api/balances/{balance_id}")
def api_delete_balance_snapshot(balance_id: int):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM account_balances WHERE id = ?", (int(balance_id),))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Balance snapshot not found")
    return {"deleted": True, "id": int(balance_id)}


# ---------------------------------------------------------------------------
# Category Groups, Subcategories, Bills & Budgets
# ---------------------------------------------------------------------------
@app.get("/api/categories")
def api_list_categories():
    with get_db() as conn:
        groups = [
            dict(r)
            for r in conn.execute("SELECT * FROM category_groups ORDER BY sort_order ASC, id ASC").fetchall()
        ]
        cats = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.*,
                       (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.id AND COALESCE(t.is_split_parent, 0) = 0) AS tx_count
                FROM categories c
                ORDER BY c.sort_order ASC, c.id ASC
                """
            ).fetchall()
        ]
    by_gid: Dict[int, List[Dict[str, Any]]] = {}
    for c in cats:
        if c["group_id"] is not None:
            by_gid.setdefault(int(c["group_id"]), []).append(c)
    for g in groups:
        g["subcategories"] = by_gid.get(int(g["id"]), [])
    return {"groups": groups, "categories": cats}


@app.get("/api/categories/suggestions")
def api_category_suggestions(
    tx_id: Optional[int] = Query(default=None),
    merchant: Optional[str] = Query(default=None),
    amount: Optional[float] = Query(default=None),
    account_id: Optional[int] = Query(default=None),
    tx_date: Optional[str] = Query(default=None),
    limit: int = Query(default=6, ge=1, le=12),
):
    """
    Returns dynamic, ranked category and `Transfer - <Account>` suggestions for a transaction
    (or recurring draft) using:
      1. Opposite-sign unlinked transfer candidates within ±7 days
      2. Account mask / name / institution match in merchant text
      3. Past transactions for the same merchant (categories & linked transfer accounts)
      4. Matching recurring bills & automation rules
      5. Built-in smart enrichment heuristics
      6. Recently / frequently used categories matching the transaction sign
    """
    import re as _re

    with get_db() as conn:
        tx_row = None
        if tx_id is not None:
            tx_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (int(tx_id),)).fetchone()

        eff_account_id = int(tx_row["account_id"]) if tx_row else (int(account_id) if account_id is not None else None)
        eff_amount = float(tx_row["amount"]) if tx_row else (float(amount) if amount is not None else None)
        eff_date = str(tx_row["tx_date"]) if tx_row else (tx_date or None)
        raw_text = str(tx_row["merchant_raw"] or "") if tx_row else str(merchant or "")
        clean_text = str(tx_row["merchant_clean"] or "") if tx_row else str(merchant or "")
        notes_text = str(tx_row["notes"] or "") if tx_row else ""
        haystack = f"{raw_text} {clean_text} {notes_text}".strip()
        hay_lower = haystack.lower()

        open_accounts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.name, a.mask, a.account_type, COALESCE(i.name, '') AS institution_name
                FROM accounts a
                LEFT JOIN institutions i ON i.id = a.institution_id
                WHERE COALESCE(a.is_closed, 0) = 0
                ORDER BY a.name ASC
                """
            ).fetchall()
        ]
        acct_by_id = {int(a["id"]): a for a in open_accounts}

        cat_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.id, c.name, c.budget_bucket, COALESCE(g.name, '') AS group_name, COALESCE(g.section, 'expense') AS section
                FROM categories c
                LEFT JOIN category_groups g ON g.id = c.group_id
                """
            ).fetchall()
        ]
        cat_by_id = {int(c["id"]): c for c in cat_rows}

        scored: Dict[str, Dict[str, Any]] = {}

        def _add_suggestion(
            key: str,
            item_type: str,
            score: float,
            reason: str,
            *,
            category_id: Optional[int] = None,
            transfer_account_id: Optional[int] = None,
        ) -> None:
            if item_type == "transfer_account":
                if transfer_account_id is None or int(transfer_account_id) == eff_account_id:
                    return
                acct = acct_by_id.get(int(transfer_account_id))
                if not acct:
                    return
                label = f"Transfer - {acct['name']}" + (f" ··{acct['mask']}" if acct.get("mask") else "")
                payload = {
                    "type": "transfer_account",
                    "transfer_account_id": int(transfer_account_id),
                    "label": label,
                    "group_name": "Transfer",
                    "reason": reason,
                    "score": round(score, 2),
                }
            else:
                if category_id is None:
                    return
                cat = cat_by_id.get(int(category_id))
                if not cat:
                    return
                payload = {
                    "type": "category",
                    "category_id": int(category_id),
                    "label": cat["name"],
                    "group_name": cat["group_name"],
                    "budget_bucket": cat["budget_bucket"],
                    "reason": reason,
                    "score": round(score, 2),
                }
            existing = scored.get(key)
            if existing is None or payload["score"] > existing["score"]:
                scored[key] = payload

        # 1. Opposite-sign unlinked transfer peer within ±7 days
        if eff_amount is not None and abs(eff_amount) > 0.01 and eff_date and eff_account_id is not None:
            target_signed = round(-eff_amount, 2)
            peers = conn.execute(
                """
                SELECT account_id, tx_date
                FROM transactions
                WHERE account_id != ?
                  AND COALESCE(is_split_parent, 0) = 0
                  AND is_hidden = 0
                  AND transfer_peer_tx_id IS NULL
                  AND ABS(amount - ?) < 0.02
                  AND ABS(julianday(tx_date) - julianday(?)) <= 7
                ORDER BY ABS(julianday(tx_date) - julianday(?)) ASC
                LIMIT 3
                """,
                (eff_account_id, target_signed, eff_date, eff_date),
            ).fetchall()
            for p in peers:
                aid = int(p["account_id"])
                _add_suggestion(
                    f"xfer:{aid}",
                    "transfer_account",
                    110.0,
                    f"Matching ${abs(eff_amount):,.2f} tx",
                    transfer_account_id=aid,
                )

        # 2. Account mask / name / institution match in merchant text
        transfer_hint = bool(
            _re.search(
                r"\b(transfer|xfer|payment|autopay|epay|ach|crd|card|checking|savings|brokerage|loan|mortgage|wire|zelle|venmo|online banking)\b",
                hay_lower,
            )
        )
        if hay_lower:
            for acct in open_accounts:
                aid = int(acct["id"])
                if aid == eff_account_id:
                    continue
                mask = str(acct.get("mask") or "").strip()
                if len(mask) >= 3 and mask in haystack:
                    _add_suggestion(
                        f"xfer:{aid}",
                        "transfer_account",
                        102.0,
                        f"Matches ··{mask}",
                        transfer_account_id=aid,
                    )
                    continue
                # Token overlap on account name / institution name
                name_tokens = [
                    tok
                    for tok in _re.findall(r"[a-z0-9]{3,}", f"{acct['name']} {acct['institution_name']}".lower())
                    if tok not in {"card", "account", "bank", "the", "and", "for", "credit", "debit"}
                ]
                hits = [tok for tok in set(name_tokens) if tok in hay_lower]
                if len(hits) >= 2 or (len(hits) == 1 and transfer_hint):
                    bonus = 88.0 + min(len(hits) * 4.0, 10.0) if transfer_hint else 76.0
                    _add_suggestion(
                        f"xfer:{aid}",
                        "transfer_account",
                        bonus,
                        "Matches account",
                        transfer_account_id=aid,
                    )

        # 3. Past transactions for the same merchant
        norm_clean = clean_text.strip().lower()
        norm_raw = raw_text.strip().lower()
        # Also extract a compact prefix (first 16 chars) for noisy statement strings
        raw_prefix = norm_raw[:18].strip() if len(norm_raw) >= 6 else ""
        if norm_clean or norm_raw:
            excl_id = int(tx_id) if tx_id is not None else -1
            past_rows = conn.execute(
                """
                SELECT category_id, transfer_account_id, COUNT(*) AS cnt, MAX(tx_date) AS last_dt
                FROM transactions
                WHERE id != ?
                  AND COALESCE(is_split_parent, 0) = 0
                  AND is_hidden = 0
                  AND (category_id IS NOT NULL OR transfer_account_id IS NOT NULL)
                  AND (
                      (LOWER(TRIM(COALESCE(merchant_clean, ''))) = ? AND ? != '')
                      OR (LOWER(TRIM(COALESCE(merchant_raw, ''))) = ? AND ? != '')
                      OR (? != '' AND LOWER(COALESCE(merchant_raw, '')) LIKE ? || '%')
                  )
                GROUP BY category_id, transfer_account_id
                ORDER BY cnt DESC, last_dt DESC
                LIMIT 5
                """,
                (excl_id, norm_clean, norm_clean, norm_raw, norm_raw, raw_prefix, raw_prefix),
            ).fetchall()
            for r in past_rows:
                cnt = int(r["cnt"] or 1)
                reason = f"Used {cnt}× for merchant" if cnt > 1 else "Used before"
                if r["transfer_account_id"] is not None:
                    _add_suggestion(
                        f"xfer:{int(r['transfer_account_id'])}",
                        "transfer_account",
                        94.0 + min(cnt, 10),
                        reason,
                        transfer_account_id=int(r["transfer_account_id"]),
                    )
                elif r["category_id"] is not None:
                    _add_suggestion(
                        f"cat:{int(r['category_id'])}",
                        "category",
                        92.0 + min(cnt, 10),
                        reason,
                        category_id=int(r["category_id"]),
                    )

        # 4. Matching recurring bills & automation rules
        if haystack:
            bills = [dict(r) for r in conn.execute("SELECT * FROM bills WHERE is_active = 1").fetchall()]
            for b in bills:
                pat = (b.get("match_merchant_regex") or "").strip()
                bname = (b.get("name") or "").strip().lower()
                matched = False
                if pat:
                    try:
                        matched = bool(_re.search(pat, haystack, _re.IGNORECASE))
                    except _re.error:
                        matched = False
                elif len(bname) >= 3 and bname in hay_lower:
                    matched = True
                if matched:
                    if b.get("transfer_account_id") is not None:
                        _add_suggestion(
                            f"xfer:{int(b['transfer_account_id'])}",
                            "transfer_account",
                            86.0,
                            f"Matches {b['name']}",
                            transfer_account_id=int(b["transfer_account_id"]),
                        )
                    elif b.get("category_id") is not None:
                        _add_suggestion(
                            f"cat:{int(b['category_id'])}",
                            "category",
                            86.0,
                            f"Matches {b['name']}",
                            category_id=int(b["category_id"]),
                        )

            rules = [dict(r) for r in conn.execute("SELECT * FROM rules WHERE COALESCE(enabled, 1) = 1 ORDER BY priority ASC").fetchall()]
            probe_tx = {
                "merchant_raw": raw_text,
                "merchant_clean": clean_text,
                "account_id": eff_account_id,
                "amount": eff_amount if eff_amount is not None else -1.0,
            }
            for rule in rules:
                if rule_matches_tx(rule, probe_tx) and rule.get("set_category_id") is not None:
                    _add_suggestion(
                        f"cat:{int(rule['set_category_id'])}",
                        "category",
                        84.0,
                        "Matches rule",
                        category_id=int(rule["set_category_id"]),
                    )

            # 5. Built-in smart enrichment heuristics
            enr = evaluate_transaction_enrichment(
                conn,
                probe_tx,
                rules=[],
                bills=[],
                enable_smart_fallback=True,
            )
            if enr.get("category_id") is not None:
                _add_suggestion(
                    f"cat:{int(enr['category_id'])}",
                    "category",
                    70.0,
                    "Smart match",
                    category_id=int(enr["category_id"]),
                )

        # 6. Top recently/frequently used categories matching transaction sign (fills remaining slots)
        want_section = "income" if (eff_amount is not None and eff_amount > 0) else "expense"
        freq_rows = conn.execute(
            """
            SELECT t.category_id, COUNT(*) AS cnt
            FROM transactions t
            JOIN categories c ON c.id = t.category_id
            LEFT JOIN category_groups g ON g.id = c.group_id
            WHERE COALESCE(t.is_split_parent, 0) = 0
              AND t.is_hidden = 0
              AND COALESCE(t.is_transfer, 0) = 0
              AND COALESCE(g.section, 'expense') = ?
              AND t.tx_date >= date('now', '-90 days')
            GROUP BY t.category_id
            ORDER BY cnt DESC
            LIMIT 8
            """,
            (want_section,),
        ).fetchall()
        for idx, r in enumerate(freq_rows):
            _add_suggestion(
                f"cat:{int(r['category_id'])}",
                "category",
                50.0 - idx * 2.0,
                "Frequent",
                category_id=int(r["category_id"]),
            )

    ranked = sorted(scored.values(), key=lambda x: (-x["score"], x["label"]))[:limit]
    return {"suggestions": ranked}


@app.post("/api/categories/delete-all")
def api_delete_all_categories():
    with get_db() as conn:
        return delete_all_categories(conn)


@app.post("/api/categories/seed-defaults")
def api_seed_default_categories(include_in_budget: int = Query(default=1)):
    with get_db() as conn:
        return seed_default_categories(conn, include_in_budget=1 if include_in_budget else 0)


@app.post("/api/categories/bulk-budget-visibility")
def api_bulk_category_budget_visibility(payload: CategoryBulkVisibilityPayload):
    vis = 1 if payload.include_in_budget else 0
    with get_db() as conn:
        if payload.only_with_targets:
            # Exclude ($0 planned) categories/groups that have no monthly_budgets entry > 0
            conn.execute(
                """
                UPDATE categories
                SET include_in_budget = CASE
                    WHEN id IN (SELECT DISTINCT category_id FROM monthly_budgets WHERE category_id IS NOT NULL AND planned_amount > 0)
                    THEN 1 ELSE 0 END
                WHERE budget_bucket IN ('flex', 'fixed')
                """
            )
            conn.execute(
                """
                UPDATE category_groups
                SET include_in_budget = CASE
                    WHEN id IN (SELECT DISTINCT group_id FROM monthly_budgets WHERE group_id IS NOT NULL AND planned_amount > 0)
                      OR id IN (SELECT DISTINCT group_id FROM categories WHERE include_in_budget = 1 AND group_id IS NOT NULL)
                    THEN 1 ELSE 0 END
                WHERE section = 'expense'
                """
            )
        else:
            conn.execute(
                "UPDATE category_groups SET include_in_budget = ? WHERE section = 'expense'",
                (vis,),
            )
            conn.execute(
                "UPDATE categories SET include_in_budget = ? WHERE budget_bucket IN ('flex', 'fixed')",
                (vis,),
            )
    return {"updated": True, "include_in_budget": vis}


@app.post("/api/category-groups")
def api_create_category_group(payload: CategoryGroupCreatePayload):
    with get_db() as conn:
        try:
            in_budget = int(payload.include_in_budget) if payload.section == "expense" else 0
            cur = conn.execute(
                """
                INSERT INTO category_groups (name, icon, section, budget_mode, budget_bucket, include_in_budget, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.name.strip(),
                    payload.icon,
                    payload.section,
                    payload.budget_mode,
                    payload.budget_bucket,
                    in_budget,
                    payload.sort_order,
                ),
            )
            return {"id": cur.lastrowid}
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail=f"Category group already exists: {exc}") from exc


@app.patch("/api/category-groups/{group_id}")
def api_update_category_group(group_id: int, payload: CategoryGroupUpdatePayload):
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM category_groups WHERE id = ?", (group_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Category group not found")

        new_name = payload.name.strip() if payload.name else existing["name"]
        new_icon = payload.icon if payload.icon is not None else existing["icon"]
        new_section = payload.section or existing["section"]
        new_mode = payload.budget_mode or existing["budget_mode"]
        new_bucket = payload.budget_bucket or existing["budget_bucket"]
        new_in_budget = (
            int(payload.include_in_budget)
            if payload.include_in_budget is not None
            else int(existing["include_in_budget"] if existing["include_in_budget"] is not None else 1)
        )
        if new_section != "expense":
            new_in_budget = 0
        new_sort = payload.sort_order if payload.sort_order is not None else existing["sort_order"]

        conn.execute(
            """
            UPDATE category_groups
            SET name = ?, icon = ?, section = ?, budget_mode = ?, budget_bucket = ?, include_in_budget = ?, sort_order = ?
            WHERE id = ?
            """,
            (new_name, new_icon, new_section, new_mode, new_bucket, new_in_budget, new_sort, group_id),
        )
        if new_name != existing["name"]:
            conn.execute("UPDATE categories SET group_name = ? WHERE group_id = ?", (new_name, group_id))
        return {"updated": True}


@app.delete("/api/category-groups/{group_id}")
def api_delete_category_group(group_id: int):
    with get_db() as conn:
        conn.execute("UPDATE transactions SET category_id = NULL WHERE category_id IN (SELECT id FROM categories WHERE group_id = ?)", (group_id,))
        conn.execute("UPDATE bills SET category_id = NULL WHERE category_id IN (SELECT id FROM categories WHERE group_id = ?)", (group_id,))
        conn.execute("UPDATE rules SET set_category_id = NULL WHERE set_category_id IN (SELECT id FROM categories WHERE group_id = ?)", (group_id,))
        conn.execute("DELETE FROM category_groups WHERE id = ?", (group_id,))
    return {"deleted": True}


@app.post("/api/categories")
def api_create_category(payload: CategoryCreatePayload):
    with get_db() as conn:
        grp = conn.execute("SELECT * FROM category_groups WHERE id = ?", (payload.group_id,)).fetchone()
        if not grp:
            raise HTTPException(status_code=404, detail="Category group not found")
        try:
            in_budget = int(payload.include_in_budget) if payload.budget_bucket in ("flex", "fixed") else 0
            cur = conn.execute(
                """
                INSERT INTO categories (group_id, group_name, name, icon, budget_bucket, include_in_budget, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.group_id,
                    grp["name"],
                    payload.name.strip(),
                    payload.icon,
                    payload.budget_bucket,
                    in_budget,
                    payload.sort_order,
                ),
            )
            return {"id": cur.lastrowid}
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail=f"Subcategory already exists in group: {exc}") from exc


@app.patch("/api/categories/{category_id}")
def api_update_category(category_id: int, payload: CategoryUpdatePayload):
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Category not found")

        gid = payload.group_id if payload.group_id is not None else existing["group_id"]
        grp = conn.execute("SELECT * FROM category_groups WHERE id = ?", (gid,)).fetchone()
        gname = grp["name"] if grp else existing["group_name"]
        new_name = payload.name.strip() if payload.name else existing["name"]
        new_icon = payload.icon if payload.icon is not None else existing["icon"]
        new_bucket = payload.budget_bucket or existing["budget_bucket"]
        new_in_budget = (
            int(payload.include_in_budget)
            if payload.include_in_budget is not None
            else int(existing["include_in_budget"] if existing["include_in_budget"] is not None else 1)
        )
        if new_bucket not in ("flex", "fixed"):
            new_in_budget = 0
        new_sort = payload.sort_order if payload.sort_order is not None else existing["sort_order"]

        conn.execute(
            """
            UPDATE categories
            SET group_id = ?, group_name = ?, name = ?, icon = ?, budget_bucket = ?, include_in_budget = ?, sort_order = ?
            WHERE id = ?
            """,
            (gid, gname, new_name, new_icon, new_bucket, new_in_budget, new_sort, category_id),
        )
        # If enabling a category in the Spending Plan, ensure its parent group is also visible in the Spending Plan!
        if new_in_budget == 1 and gid is not None:
            conn.execute("UPDATE category_groups SET include_in_budget = 1 WHERE id = ? AND section = 'expense'", (gid,))
        return {"updated": True}


@app.delete("/api/categories/{category_id}")
def api_delete_category(category_id: int):
    with get_db() as conn:
        conn.execute("UPDATE transactions SET category_id = NULL WHERE category_id = ?", (category_id,))
        conn.execute("UPDATE bills SET category_id = NULL WHERE category_id = ?", (category_id,))
        conn.execute("UPDATE rules SET set_category_id = NULL WHERE set_category_id = ?", (category_id,))
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    return {"deleted": True}


@app.get("/api/bills")
def api_list_bills():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT b.*, c.name AS category_name, c.icon AS category_icon, c.group_name AS category_group_name, a.name AS account_name
            FROM bills b
            LEFT JOIN categories c ON c.id = b.category_id
            LEFT JOIN accounts a ON a.id = b.account_id
            ORDER BY b.is_active DESC, b.due_day ASC, b.sort_order ASC, b.id ASC
            """
        ).fetchall()
    return {"bills": [enrich_bill_metadata(dict(r)) for r in rows]}


@app.post("/api/bills")
def api_create_bill(payload: BillCreatePayload):
    try:
        validate_regex(payload.match_merchant_regex)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    freq = (payload.frequency or "monthly").strip().lower()
    if freq not in ("weekly", "monthly", "yearly", "custom_dates"):
        raise HTTPException(status_code=400, detail="Unsupported frequency")
    anchor = (payload.anchor_date or "").strip()[:10] or None
    start_date_val = (payload.start_date or "").strip()[:10] or None
    end_date_val = (payload.end_date or "").strip()[:10] or None
    custom_list = parse_custom_dates(payload.custom_dates)
    monthly_days_list = parse_monthly_days(payload.monthly_days)
    due_day = monthly_days_list[0] if monthly_days_list else payload.due_day
    if not monthly_days_list and anchor and due_day == 1:
        try:
            due_day = date.fromisoformat(anchor).day
        except ValueError:
            pass
    interval_val = max(1, int(payload.interval_count))
    # Default anchor_date when omitted on schedules that depend on a phase/month anchor
    if not anchor and (freq in ("weekly", "yearly") or (freq == "monthly" and interval_val > 1)):
        import calendar as _cal

        td = date.today()
        clamped_d = max(1, min(int(due_day or 1), _cal.monthrange(td.year, td.month)[1]))
        anchor = date(td.year, td.month, clamped_d).isoformat()

    flow_type = (payload.flow_type or "expense").strip().lower()
    if flow_type not in ("expense", "income"):
        flow_type = "expense"

    min_amt = round(abs(float(payload.min_amount)), 2) if payload.min_amount is not None else None
    max_amt = round(abs(float(payload.max_amount)), 2) if payload.max_amount is not None else None
    exclude_contains = (payload.exclude_merchant_contains or "").strip() or None
    auto_mark_rev = 1 if payload.auto_mark_reviewed else 0
    custom_repeat = (payload.custom_dates_repeat or "none").strip().lower()
    if custom_repeat not in ("none", "yearly", "monthly"):
        custom_repeat = "none"

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO bills (
                name, expected_amount, due_day, frequency, interval_count, anchor_date, start_date, end_date,
                custom_dates, custom_dates_repeat, monthly_days,
                category_id, account_id, transfer_account_id, match_merchant_regex,
                min_amount, max_amount, exclude_merchant_contains, auto_mark_reviewed,
                is_autopay, is_subscription, flow_type, exclude_from_budget, exclude_from_reports,
                include_transfer_in_budget, include_transfer_in_reports, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                round(abs(float(payload.expected_amount)), 2),
                due_day,
                freq,
                interval_val,
                anchor,
                start_date_val,
                end_date_val,
                json.dumps(custom_list),
                custom_repeat,
                json.dumps(monthly_days_list),
                payload.category_id,
                payload.account_id,
                payload.transfer_account_id,
                (payload.match_merchant_regex or "").strip() or None,
                min_amt,
                max_amt,
                exclude_contains,
                auto_mark_rev,
                payload.is_autopay,
                payload.is_subscription,
                flow_type,
                1 if payload.exclude_from_budget else 0,
                1 if payload.exclude_from_reports else 0,
                1 if payload.include_transfer_in_budget else 0,
                1 if payload.include_transfer_in_reports else 0,
                payload.is_active,
            ),
        )
        bill_id = int(cur.lastrowid)
        matched_updated = 0
        if payload.apply_retroactive and ((payload.match_merchant_regex or "").strip() or payload.account_id is not None):
            res = apply_rules_to_existing(conn, only_uncategorized=False)
            matched_updated = res["updated"]
        return {"id": bill_id, "retroactive_updated": matched_updated}


@app.patch("/api/bills/{bill_id}")
def api_update_bill(bill_id: int, payload: BillUpdatePayload):
    if payload.match_merchant_regex is not None:
        try:
            validate_regex(payload.match_merchant_regex)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_db() as conn:
        existing = conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Bill not found")

        name = payload.name.strip() if payload.name else existing["name"]
        expected_amount = (
            round(abs(float(payload.expected_amount)), 2)
            if payload.expected_amount is not None
            else existing["expected_amount"]
        )
        existing_monthly_days = parse_monthly_days(existing["monthly_days"]) if "monthly_days" in existing.keys() else []
        if payload.monthly_days is not None:
            monthly_days_list = parse_monthly_days(payload.monthly_days)
        else:
            monthly_days_list = existing_monthly_days
        if payload.due_day is not None:
            due_day = payload.due_day
        elif payload.monthly_days is not None and monthly_days_list:
            due_day = monthly_days_list[0]
        else:
            due_day = existing["due_day"]
        monthly_days_json = json.dumps(monthly_days_list)
        prev_freq = (existing["frequency"] or "monthly").strip().lower()
        freq = (payload.frequency or prev_freq).strip().lower()
        if freq not in ("weekly", "monthly", "yearly", "custom_dates"):
            raise HTTPException(status_code=400, detail="Unsupported frequency")
        interval_count = max(1, int(payload.interval_count if payload.interval_count is not None else (existing["interval_count"] or 1)))
        anchor_date = (
            ((payload.anchor_date.strip()[:10]) or None)
            if payload.anchor_date is not None
            else existing["anchor_date"]
        )
        # Only default anchor_date when switching TO a frequency/interval that requires one;
        # editing amount/name on a legacy yearly bill without anchor_date must not move it to today's month.
        freq_changed = payload.frequency is not None and freq != prev_freq
        interval_became_multi = (
            freq == "monthly"
            and payload.interval_count is not None
            and interval_count > 1
            and int(existing["interval_count"] or 1) <= 1
        )
        if not anchor_date and (freq_changed or interval_became_multi) and (freq in ("weekly", "yearly") or (freq == "monthly" and interval_count > 1)):
            import calendar as _cal

            td = date.today()
            clamped_d = max(1, min(int(due_day or 1), _cal.monthrange(td.year, td.month)[1]))
            anchor_date = date(td.year, td.month, clamped_d).isoformat()
        start_date_val = None if payload.clear_start_date else (
            ((payload.start_date.strip()[:10]) or None)
            if payload.start_date is not None
            else (existing["start_date"] if "start_date" in existing.keys() else None)
        )
        end_date_val = None if payload.clear_end_date else (
            ((payload.end_date.strip()[:10]) or None)
            if payload.end_date is not None
            else (existing["end_date"] if "end_date" in existing.keys() else None)
        )
        custom_dates_json = (
            json.dumps(parse_custom_dates(payload.custom_dates))
            if payload.custom_dates is not None
            else (existing["custom_dates"] or "[]")
        )
        raw_repeat = (
            payload.custom_dates_repeat
            if payload.custom_dates_repeat is not None
            else (existing["custom_dates_repeat"] if "custom_dates_repeat" in existing.keys() else "none")
        )
        custom_dates_repeat = (
            str(raw_repeat or "none").strip().lower()
            if str(raw_repeat or "none").strip().lower() in ("none", "yearly", "monthly")
            else "none"
        )
        category_id = None if payload.clear_category else (
            payload.category_id if payload.category_id is not None else existing["category_id"]
        )
        account_id = None if payload.clear_account else (
            payload.account_id if payload.account_id is not None else existing["account_id"]
        )
        transfer_account_id = None if payload.clear_transfer_account else (
            payload.transfer_account_id if payload.transfer_account_id is not None else existing["transfer_account_id"]
        )
        match_regex = (
            (payload.match_merchant_regex.strip() or None)
            if payload.match_merchant_regex is not None
            else existing["match_merchant_regex"]
        )
        if payload.clear_amount_bounds:
            min_amount = None
            max_amount = None
        else:
            min_amount = (
                round(abs(float(payload.min_amount)), 2)
                if payload.min_amount is not None
                else (existing["min_amount"] if "min_amount" in existing.keys() else None)
            )
            max_amount = (
                round(abs(float(payload.max_amount)), 2)
                if payload.max_amount is not None
                else (existing["max_amount"] if "max_amount" in existing.keys() else None)
            )
        exclude_merchant_contains = (
            (payload.exclude_merchant_contains.strip() or None)
            if payload.exclude_merchant_contains is not None
            else (existing["exclude_merchant_contains"] if "exclude_merchant_contains" in existing.keys() else None)
        )
        auto_mark_reviewed = (
            int(payload.auto_mark_reviewed)
            if payload.auto_mark_reviewed is not None
            else (int(existing["auto_mark_reviewed"] or 0) if "auto_mark_reviewed" in existing.keys() else 0)
        )
        is_autopay = payload.is_autopay if payload.is_autopay is not None else existing["is_autopay"]
        is_subscription = payload.is_subscription if payload.is_subscription is not None else existing["is_subscription"]
        raw_flow = payload.flow_type if payload.flow_type is not None else (existing["flow_type"] or "expense")
        flow_type = raw_flow.strip().lower() if str(raw_flow).strip().lower() in ("expense", "income") else "expense"
        exclude_from_budget = (
            int(payload.exclude_from_budget)
            if payload.exclude_from_budget is not None
            else int(existing["exclude_from_budget"] or 0)
        )
        exclude_from_reports = (
            int(payload.exclude_from_reports)
            if payload.exclude_from_reports is not None
            else int(existing["exclude_from_reports"] or 0)
        )
        include_transfer_in_budget = (
            int(payload.include_transfer_in_budget)
            if payload.include_transfer_in_budget is not None
            else int(existing["include_transfer_in_budget"] or 0)
        )
        include_transfer_in_reports = (
            int(payload.include_transfer_in_reports)
            if payload.include_transfer_in_reports is not None
            else int(existing["include_transfer_in_reports"] or 0)
        )
        is_active = payload.is_active if payload.is_active is not None else existing["is_active"]

        conn.execute(
            """
            UPDATE bills
            SET name = ?, expected_amount = ?, due_day = ?, monthly_days = ?, frequency = ?, interval_count = ?,
                anchor_date = ?, start_date = ?, end_date = ?, custom_dates = ?, custom_dates_repeat = ?, category_id = ?, account_id = ?,
                transfer_account_id = ?, match_merchant_regex = ?, min_amount = ?, max_amount = ?,
                exclude_merchant_contains = ?, auto_mark_reviewed = ?, is_autopay = ?, is_subscription = ?,
                flow_type = ?, exclude_from_budget = ?, exclude_from_reports = ?,
                include_transfer_in_budget = ?, include_transfer_in_reports = ?,
                is_active = ?
            WHERE id = ?
            """,
            (
                name,
                expected_amount,
                due_day,
                monthly_days_json,
                freq,
                interval_count,
                anchor_date,
                start_date_val,
                end_date_val,
                custom_dates_json,
                custom_dates_repeat,
                category_id,
                account_id,
                transfer_account_id,
                match_regex,
                min_amount,
                max_amount,
                exclude_merchant_contains,
                auto_mark_reviewed,
                is_autopay,
                is_subscription,
                flow_type,
                exclude_from_budget,
                exclude_from_reports,
                include_transfer_in_budget,
                include_transfer_in_reports,
                is_active,
                bill_id,
            ),
        )
    return {"updated": True}


@app.delete("/api/bills/{bill_id}")
def api_delete_bill(bill_id: int):
    with get_db() as conn:
        conn.execute("UPDATE transactions SET is_bill = 0, bill_id = NULL WHERE bill_id = ?", (bill_id,))
        conn.execute("DELETE FROM bills WHERE id = ?", (bill_id,))
    return {"deleted": True}


class BillSkipPayload(BaseModel):
    month: str
    skip: bool = True


@app.post("/api/bills/{bill_id}/skip")
def api_skip_bill_month(bill_id: int, payload: BillSkipPayload):
    month_str = (payload.month or "").strip()[:7]
    if len(month_str) != 7 or month_str[4] != "-":
        raise HTTPException(status_code=400, detail="month must be in YYYY-MM format")
    with get_db() as conn:
        exists = conn.execute("SELECT id FROM bills WHERE id = ?", (bill_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Recurring bill not found")
        if payload.skip:
            conn.execute(
                "INSERT OR IGNORE INTO bill_skips (bill_id, month) VALUES (?, ?)",
                (bill_id, month_str),
            )
        else:
            conn.execute(
                "DELETE FROM bill_skips WHERE bill_id = ? AND month = ?",
                (bill_id, month_str),
            )
    return {"bill_id": bill_id, "month": month_str, "skipped": bool(payload.skip)}


class BillSuggestionDismissPayload(BaseModel):
    suggestion_key: str


@app.get("/api/bills/suggestions")
def api_bill_suggestions():
    with get_db() as conn:
        return {"suggestions": discover_recurring_suggestions(conn)}


@app.post("/api/bills/suggestions/dismiss")
def api_dismiss_bill_suggestion(payload: BillSuggestionDismissPayload):
    key = (payload.suggestion_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="suggestion_key is required")
    with get_db() as conn:
        try:
            existing = json.loads(_get_app_setting(conn, "dismissed_recurring_suggestions") or "[]")
            items = [str(x) for x in existing if isinstance(x, str)]
        except Exception:
            items = []
        if key not in items:
            items.append(key)
        _upsert_app_setting(conn, "dismissed_recurring_suggestions", json.dumps(items[-200:]))
        return {"dismissed": True, "suggestion_key": key}


@app.get("/api/budget")
def api_get_budget(month: Optional[str] = Query(default=None)):
    with get_db() as conn:
        return get_monthly_budget_view(conn, month=month)


@app.put("/api/budget/target")
def api_put_budget_target(payload: BudgetTargetPayload):
    with get_db() as conn:
        return upsert_monthly_budget(
            conn,
            month=payload.month,
            scope_type=payload.scope_type,
            planned_amount=payload.planned_amount,
            category_id=payload.category_id,
            group_id=payload.group_id,
            bill_id=payload.bill_id,
            bucket_name=payload.bucket_name,
        )


# ---------------------------------------------------------------------------
# Transactions Ledger, Review Queue, Splits, Linked Transfers & Bulk Actions
# ---------------------------------------------------------------------------
@app.get("/api/transactions")
def api_list_transactions(
    month: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    account_id: Optional[int] = Query(default=None),
    category_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    bucket: Optional[str] = Query(default=None),
    review_status: Optional[str] = Query(default=None),  # 'needs_review' | 'reviewed'
    include_hidden: bool = Query(default=False),
    include_ids: bool = Query(default=False),
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
):
    clauses = ["COALESCE(t.is_split_parent, 0) = 0"]
    params: List[Any] = []

    has_date_range = bool((start_date and start_date.strip()) or (end_date and end_date.strip()))
    if has_date_range:
        if start_date and start_date.strip():
            clauses.append("t.tx_date >= ?")
            params.append(start_date.strip()[:10])
        if end_date and end_date.strip():
            clauses.append("t.tx_date <= ?")
            params.append(end_date.strip()[:10])
    elif month:
        clauses.append("strftime('%Y-%m', t.tx_date) = ?")
        params.append(month)
    if not include_hidden:
        clauses.append("t.is_hidden = 0")
    if account_id is not None:
        clauses.append("t.account_id = ?")
        params.append(account_id)
    if category_id is not None:
        clauses.append("t.category_id = ?")
        params.append(category_id)
    if group_id is not None:
        clauses.append("c.group_id = ?")
        params.append(group_id)
    if review_status == "needs_review":
        clauses.append("COALESCE(t.is_reviewed, 0) = 0")
    elif review_status == "reviewed":
        clauses.append("COALESCE(t.is_reviewed, 0) = 1")

    if bucket == "uncategorized":
        clauses.append("t.category_id IS NULL AND t.is_transfer = 0 AND COALESCE(t.is_bill, 0) = 0")
    elif bucket == "bills":
        clauses.append("(t.is_bill = 1 OR t.bill_id IS NOT NULL)")
    elif bucket == "transfer":
        clauses.append("(t.is_transfer = 1 OR c.budget_bucket = 'transfer')")
    elif bucket in ("flex", "fixed", "income"):
        clauses.append("c.budget_bucket = ? AND COALESCE(t.is_bill, 0) = 0 AND t.bill_id IS NULL")
        params.append(bucket)

    if search and search.strip():
        q = f"%{search.strip()}%"
        clauses.append(
            "(t.merchant_clean LIKE ? OR t.merchant_raw LIKE ? OR t.notes LIKE ? OR COALESCE(t.tags, '') LIKE ? OR c.name LIKE ? OR a.name LIKE ?)"
        )
        params.extend([q, q, q, q, q, q])

    where_sql = " AND ".join(clauses)
    with get_db() as conn:
        stats = conn.execute(
            f"""
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(t.amount), 0) AS net_sum,
                SUM(CASE WHEN COALESCE(t.is_reviewed, 0) = 0 THEN 1 ELSE 0 END) AS unreviewed_cnt
            FROM transactions t
            JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where_sql}
            """,
            params,
        ).fetchone()

        rows = conn.execute(
            f"""
            {TX_JOINED_SELECT}
            WHERE {where_sql}
            ORDER BY t.tx_date DESC, t.id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

        matching_ids: Optional[List[int]] = None
        if include_ids:
            id_rows = conn.execute(
                f"""
                SELECT t.id
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN categories c ON c.id = t.category_id
                WHERE {where_sql}
                ORDER BY t.tx_date DESC, t.id DESC
                """,
                params,
            ).fetchall()
            matching_ids = [int(r["id"]) for r in id_rows]
        logo_map = _build_merchant_logo_map(conn)

    out = {
        "total_count": int(stats["cnt"]),
        "needs_review_count": int(stats["unreviewed_cnt"] or 0),
        "net_sum": round(float(stats["net_sum"]), 2),
        "transactions": [_attach_tx_brand(dict(r), logo_map=logo_map) for r in rows],
    }
    if matching_ids is not None:
        out["matching_ids"] = matching_ids
    return out


@app.post("/api/transactions")
def api_create_transaction(payload: TransactionCreatePayload):
    with get_db() as conn:
        ext_seed = f"manual|{payload.account_id}|{payload.tx_date}|{payload.amount}|{payload.merchant_raw}|{date.today().isoformat()}"
        ext_id = "man_" + hashlib.sha256(f"{ext_seed}|{id(payload)}".encode()).hexdigest()[:24]

        candidate = {
            "account_id": payload.account_id,
            "tx_date": payload.tx_date,
            "amount": round(float(payload.amount), 2),
            "merchant_raw": payload.merchant_raw.strip(),
            "merchant_clean": (payload.merchant_clean or "").strip(),
            "category_id": payload.category_id,
            "is_bill": 1 if (payload.is_bill or payload.bill_id) else 0,
            "bill_id": payload.bill_id,
            "is_reviewed": payload.is_reviewed,
            "is_transfer": payload.is_transfer,
            "is_hidden": payload.is_hidden,
            "exclude_from_budget": payload.exclude_from_budget,
            "exclude_from_reports": payload.exclude_from_reports,
            "include_transfer_in_budget": payload.include_transfer_in_budget,
            "include_transfer_in_reports": payload.include_transfer_in_reports,
            "tags": payload.tags.strip(),
            "notes": payload.notes,
        }
        enriched = evaluate_transaction_enrichment(conn, candidate)
        if not candidate["merchant_clean"]:
            candidate["merchant_clean"] = enriched["merchant_clean"]
        if candidate["category_id"] is None:
            candidate["category_id"] = enriched["category_id"]
        if not candidate["is_bill"] and enriched["is_bill"]:
            candidate["is_bill"] = enriched["is_bill"]
            candidate["bill_id"] = enriched["bill_id"]
        if not candidate["is_transfer"] and enriched["is_transfer"]:
            candidate["is_transfer"] = enriched["is_transfer"]

        cur = conn.execute(
            """
            INSERT INTO transactions (
                account_id, external_tx_id, tx_date, amount,
                merchant_raw, merchant_clean, category_id,
                is_bill, bill_id, is_pending, is_reviewed, is_transfer,
                is_hidden, exclude_from_budget, exclude_from_reports,
                include_transfer_in_budget, include_transfer_in_reports, tags, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate["account_id"],
                ext_id,
                candidate["tx_date"],
                candidate["amount"],
                candidate["merchant_raw"],
                candidate["merchant_clean"],
                candidate["category_id"],
                candidate["is_bill"],
                candidate["bill_id"],
                candidate["is_reviewed"],
                candidate["is_transfer"],
                candidate["is_hidden"],
                candidate["exclude_from_budget"],
                candidate["exclude_from_reports"],
                candidate["include_transfer_in_budget"],
                candidate["include_transfer_in_reports"],
                candidate["tags"],
                candidate["notes"],
            ),
        )
        tx_id = int(cur.lastrowid)
        transfer_result = None
        if payload.transfer_account_id is not None:
            try:
                transfer_result = apply_transfer_to_account(conn, tx_id, int(payload.transfer_account_id))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            auto_link_transfers(conn)
        return {"id": tx_id, "transfer": transfer_result}


@app.patch("/api/transactions/{tx_id}")
def api_update_transaction(tx_id: int, payload: TransactionUpdatePayload):
    with get_db() as conn:
        existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Transaction not found")

        old_merchant = existing["merchant_clean"] or existing["merchant_raw"] or ""
        account_id = payload.account_id if payload.account_id is not None else existing["account_id"]
        tx_date = payload.tx_date if payload.tx_date is not None else existing["tx_date"]
        amount = round(float(payload.amount), 2) if payload.amount is not None else existing["amount"]
        merchant_clean = payload.merchant_clean.strip() if payload.merchant_clean is not None else existing["merchant_clean"]
        category_id = None if payload.clear_category else (
            payload.category_id if payload.category_id is not None else existing["category_id"]
        )

        if payload.clear_bill:
            bill_id = None
            is_bill = 0
        else:
            bill_id = payload.bill_id if payload.bill_id is not None else existing["bill_id"]
            if payload.is_bill is not None:
                is_bill = int(payload.is_bill)
                if is_bill == 0:
                    bill_id = None
            elif payload.bill_id is not None:
                is_bill = 1
            else:
                is_bill = int(existing["is_bill"] or 0)

        if bill_id is not None and category_id is None and not payload.clear_category:
            bill_row = conn.execute("SELECT category_id FROM bills WHERE id = ?", (bill_id,)).fetchone()
            if bill_row and bill_row["category_id"] is not None:
                category_id = bill_row["category_id"]

        is_pending = (1 if int(payload.is_pending) else 0) if payload.is_pending is not None else int(existing["is_pending"] or 0)
        is_reviewed = int(payload.is_reviewed) if payload.is_reviewed is not None else int(existing["is_reviewed"] or 0)
        is_transfer = int(payload.is_transfer) if payload.is_transfer is not None else int(existing["is_transfer"] or 0)
        is_hidden = int(payload.is_hidden) if payload.is_hidden is not None else int(existing["is_hidden"] or 0)
        exclude_from_budget = (
            int(payload.exclude_from_budget)
            if payload.exclude_from_budget is not None
            else int(existing["exclude_from_budget"] or 0)
        )
        exclude_from_reports = (
            int(payload.exclude_from_reports)
            if payload.exclude_from_reports is not None
            else int(existing["exclude_from_reports"] or 0)
        )
        include_transfer_in_budget = (
            int(payload.include_transfer_in_budget)
            if payload.include_transfer_in_budget is not None
            else int(existing["include_transfer_in_budget"] or 0)
        )
        include_transfer_in_reports = (
            int(payload.include_transfer_in_reports)
            if payload.include_transfer_in_reports is not None
            else int(existing["include_transfer_in_reports"] or 0)
        )
        tags = payload.tags.strip() if payload.tags is not None else (existing["tags"] or "")
        notes = payload.notes if payload.notes is not None else existing["notes"]

        if payload.category_id is not None and payload.is_transfer is None:
            cat_row = conn.execute("SELECT budget_bucket FROM categories WHERE id = ?", (category_id,)).fetchone()
            if cat_row and cat_row["budget_bucket"] == "transfer":
                is_transfer = 1

        conn.execute(
            """
            UPDATE transactions
            SET account_id = ?,
                tx_date = ?,
                amount = ?,
                merchant_clean = ?,
                category_id = ?,
                is_bill = ?,
                bill_id = ?,
                is_pending = ?,
                is_reviewed = ?,
                is_transfer = ?,
                is_hidden = ?,
                exclude_from_budget = ?,
                exclude_from_reports = ?,
                include_transfer_in_budget = ?,
                include_transfer_in_reports = ?,
                tags = ?,
                notes = ?
            WHERE id = ?
            """,
            (
                account_id,
                tx_date,
                amount,
                merchant_clean,
                category_id,
                is_bill,
                bill_id,
                is_pending,
                is_reviewed,
                is_transfer,
                is_hidden,
                exclude_from_budget,
                exclude_from_reports,
                include_transfer_in_budget,
                include_transfer_in_reports,
                tags,
                notes,
                tx_id,
            ),
        )

        renamed_count = 0
        if payload.rename_all_matching and merchant_clean and old_merchant:
            cur = conn.execute(
                """
                UPDATE transactions
                SET merchant_clean = ?
                WHERE lower(COALESCE(merchant_clean, '')) = lower(?)
                   OR lower(COALESCE(merchant_raw, '')) = lower(?)
                """,
                (merchant_clean, old_merchant, existing["merchant_raw"] or old_merchant),
            )
            renamed_count = cur.rowcount

        if payload.create_rename_rule and merchant_clean:
            base_token = (existing["merchant_raw"] or old_merchant).split("#")[0].strip()
            escaped = re.escape(base_token[:28] if base_token else merchant_clean)
            conn.execute(
                """
                INSERT INTO rules (priority, match_merchant_regex, set_merchant, set_category_id, enabled)
                VALUES (15, ?, ?, ?, 1)
                """,
                (escaped, merchant_clean, category_id),
            )

        transfer_result = None
        if payload.transfer_account_id is not None:
            try:
                transfer_result = apply_transfer_to_account(conn, tx_id, int(payload.transfer_account_id))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        elif payload.clear_transfer_account:
            conn.execute("UPDATE transactions SET transfer_account_id = NULL WHERE id = ?", (tx_id,))

        return {"updated": True, "renamed_count": renamed_count, "transfer": transfer_result}


@app.get("/api/transactions/{tx_id}/merchant-summary")
def api_transaction_merchant_summary(tx_id: int):
    with get_db() as conn:
        tx = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not tx:
            raise HTTPException(status_code=404, detail="Transaction not found")
        m_name = (tx["merchant_clean"] or tx["merchant_raw"] or "").strip()
        stats = conn.execute(
            """
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(amount), 0) AS net_total,
                COALESCE(AVG(amount), 0) AS avg_amount,
                MIN(tx_date) AS first_date,
                MAX(tx_date) AS last_date
            FROM transactions
            WHERE COALESCE(is_split_parent, 0) = 0
              AND is_hidden = 0
              AND lower(COALESCE(merchant_clean, merchant_raw, '')) = lower(?)
            """,
            (m_name,),
        ).fetchone()
    return {
        "merchant": m_name,
        "tx_count": int(stats["cnt"] or 0),
        "net_total": round(float(stats["net_total"] or 0), 2),
        "avg_amount": round(float(stats["avg_amount"] or 0), 2),
        "first_date": stats["first_date"],
        "last_date": stats["last_date"],
    }


@app.get("/api/transactions/{tx_id}/transfer-candidates")
def api_transfer_candidates(tx_id: int):
    with get_db() as conn:
        return {"candidates": find_transfer_candidates(conn, tx_id)}


@app.post("/api/transactions/{tx_id}/link-transfer")
def api_link_transfer(tx_id: int, payload: TransferLinkPayload):
    with get_db() as conn:
        try:
            return link_transfer_pair(conn, tx_id, payload.peer_tx_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transactions/{tx_id}/unlink-transfer")
def api_unlink_transfer(tx_id: int):
    with get_db() as conn:
        try:
            return unlink_transfer_pair(conn, tx_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transfers/auto-link")
def api_auto_link_transfers():
    with get_db() as conn:
        return auto_link_transfers(conn)


@app.post("/api/transfers/sync")
def api_sync_linked_transfers():
    with get_db() as conn:
        return sync_all_linked_transfers(conn)


@app.post("/api/transactions/review-all")
def api_review_all_transactions(month: Optional[str] = Query(default=None)):
    with get_db() as conn:
        if month:
            cur = conn.execute(
                "UPDATE transactions SET is_reviewed = 1 WHERE strftime('%Y-%m', tx_date) = ? AND COALESCE(is_reviewed, 0) = 0",
                (month,),
            )
        else:
            cur = conn.execute("UPDATE transactions SET is_reviewed = 1 WHERE COALESCE(is_reviewed, 0) = 0")
        return {"reviewed": cur.rowcount}


@app.post("/api/transactions/{tx_id}/split")
def api_split_transaction(tx_id: int, payload: TransactionSplitPayload):
    if len(payload.splits) < 2:
        raise HTTPException(status_code=400, detail="Provide at least 2 split rows.")

    with get_db() as conn:
        parent = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not parent:
            raise HTTPException(status_code=404, detail="Transaction not found")
        if parent["split_parent_id"] is not None:
            raise HTTPException(status_code=400, detail="Cannot nested-split a child split row; unsplit first.")

        orig_amt = round(float(parent["amount"]), 2)
        split_sum = round(sum(float(s.amount) for s in payload.splits), 2)
        if abs(orig_amt - split_sum) > 0.02:
            raise HTTPException(
                status_code=400,
                detail=f"Split amounts ({split_sum:.2f}) must sum to original transaction ({orig_amt:.2f}).",
            )

        conn.execute("DELETE FROM transactions WHERE split_parent_id = ?", (tx_id,))
        conn.execute(
            "UPDATE transactions SET is_split_parent = 1, is_hidden = 1 WHERE id = ?",
            (tx_id,),
        )

        created_ids = []
        for idx, item in enumerate(payload.splits, start=1):
            child_ext = f"split_{tx_id}_{idx}_{hashlib.sha256(f'{tx_id}-{idx}-{item.amount}'.encode()).hexdigest()[:10]}"
            cur = conn.execute(
                """
                INSERT INTO transactions (
                    account_id, external_tx_id, tx_date, amount,
                    merchant_raw, merchant_clean, category_id,
                    is_bill, bill_id, is_pending, is_reviewed, is_transfer, is_hidden,
                    exclude_from_budget, exclude_from_reports,
                    split_parent_id, tags, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, ?, ?, ?, ?, ?)
                """,
                (
                    parent["account_id"],
                    child_ext,
                    parent["tx_date"],
                    round(float(item.amount), 2),
                    parent["merchant_raw"],
                    (item.merchant_clean or parent["merchant_clean"] or parent["merchant_raw"]).strip(),
                    item.category_id,
                    1 if (item.is_bill or item.bill_id) else 0,
                    item.bill_id,
                    parent["is_pending"],
                    item.exclude_from_budget,
                    item.exclude_from_reports,
                    tx_id,
                    item.tags.strip(),
                    item.notes or "",
                ),
            )
            created_ids.append(int(cur.lastrowid))

    return {"split_parent_id": tx_id, "child_ids": created_ids}


@app.get("/api/transactions/{tx_id}/splits")
def api_get_transaction_splits(tx_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Transaction not found")
        parent_id = int(row["split_parent_id"]) if row["split_parent_id"] is not None else int(row["id"])
        parent_row = conn.execute("SELECT * FROM transactions WHERE id = ?", (parent_id,)).fetchone()
        child_rows = conn.execute(
            f"""
            {TX_JOINED_SELECT}
            WHERE t.split_parent_id = ?
            ORDER BY t.id ASC
            """,
            (parent_id,),
        ).fetchall()
        logo_map = _build_merchant_logo_map(conn)
    return {
        "parent_id": parent_id,
        "parent": dict(parent_row) if parent_row else None,
        "splits": [_attach_tx_brand(dict(r), logo_map=logo_map) for r in child_rows],
    }


@app.post("/api/transactions/{tx_id}/unsplit")
def api_unsplit_transaction(tx_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Transaction not found")
        parent_id = int(row["split_parent_id"]) if row["split_parent_id"] is not None else int(row["id"])
        conn.execute("DELETE FROM transactions WHERE split_parent_id = ?", (parent_id,))
        conn.execute(
            "UPDATE transactions SET is_split_parent = 0, is_hidden = 0 WHERE id = ?",
            (parent_id,),
        )
    return {"restored_id": parent_id}


@app.post("/api/transactions/bulk")
def api_bulk_update_transactions(payload: TransactionBulkPayload):
    if not payload.tx_ids:
        return {"updated": 0}
    ids = [int(x) for x in payload.tx_ids]
    total_updated = 0
    tombstones_recorded = 0

    with get_db() as conn:
        if payload.action == "delete":
            tombstones_recorded = record_deleted_tombstones(conn, ids)

        for i in range(0, len(ids), 400):
            chunk = ids[i : i + 400]
            placeholders = ",".join("?" for _ in chunk)

            if payload.action == "categorize":
                cur = conn.execute(
                    f"UPDATE transactions SET category_id = ?, is_reviewed = 1 WHERE id IN ({placeholders})",
                    [payload.category_id, *chunk],
                )
            elif payload.action == "rename" and payload.merchant_clean:
                cur = conn.execute(
                    f"UPDATE transactions SET merchant_clean = ? WHERE id IN ({placeholders})",
                    [payload.merchant_clean.strip(), *chunk],
                )
            elif payload.action == "review":
                cur = conn.execute(
                    f"UPDATE transactions SET is_reviewed = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "unreview":
                cur = conn.execute(
                    f"UPDATE transactions SET is_reviewed = 0 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "mark_bill":
                cur = conn.execute(
                    f"UPDATE transactions SET is_bill = 1, bill_id = COALESCE(?, bill_id) WHERE id IN ({placeholders})",
                    [payload.bill_id, *chunk],
                )
            elif payload.action == "clear_bill":
                cur = conn.execute(
                    f"UPDATE transactions SET is_bill = 0, bill_id = NULL WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "mark_transfer":
                cur = conn.execute(
                    f"UPDATE transactions SET is_transfer = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "clear_transfer":
                cur = conn.execute(
                    f"UPDATE transactions SET is_transfer = 0, transfer_peer_tx_id = NULL, transfer_unlinked = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "hide_budget":
                cur = conn.execute(
                    f"UPDATE transactions SET exclude_from_budget = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "unhide_budget":
                cur = conn.execute(
                    f"UPDATE transactions SET exclude_from_budget = 0 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "hide_reports":
                cur = conn.execute(
                    f"UPDATE transactions SET exclude_from_reports = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "unhide_reports":
                cur = conn.execute(
                    f"UPDATE transactions SET exclude_from_reports = 0 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "hide":
                cur = conn.execute(
                    f"UPDATE transactions SET is_hidden = 1 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "unhide":
                cur = conn.execute(
                    f"UPDATE transactions SET is_hidden = 0, exclude_from_budget = 0, exclude_from_reports = 0 WHERE id IN ({placeholders})",
                    chunk,
                )
            elif payload.action == "tag":
                cur = conn.execute(
                    f"UPDATE transactions SET tags = ? WHERE id IN ({placeholders})",
                    [(payload.tags or "").strip(), *chunk],
                )
            elif payload.action == "delete":
                cur = conn.execute(
                    f"DELETE FROM transactions WHERE id IN ({placeholders})",
                    chunk,
                )
            else:
                raise HTTPException(status_code=400, detail=f"Unsupported bulk action: {payload.action}")
            total_updated += cur.rowcount

        return {"updated": total_updated, "plaid_tombstones_recorded": tombstones_recorded}


@app.get("/api/transactions/duplicates")
def api_find_duplicate_transactions(
    account_id: Optional[int] = Query(default=None),
    window_days: int = Query(default=4, ge=0, le=14),
):
    with get_db() as conn:
        pairs = find_duplicate_pairs(conn, account_id=account_id, window_days=window_days)
    return {"count": len(pairs), "pairs": pairs}


@app.post("/api/transactions/duplicates/merge")
def api_merge_duplicate_pair(payload: DuplicateMergePayload):
    with get_db() as conn:
        return merge_transactions(conn, keep_id=payload.keep_id, remove_id=payload.remove_id, mode=payload.mode)


@app.post("/api/transactions/duplicates/merge-all")
def api_merge_all_duplicates(payload: DuplicateMergeAllPayload):
    with get_db() as conn:
        return merge_all_duplicates(conn, account_id=payload.account_id, mode=payload.mode)


@app.delete("/api/transactions/{tx_id}")
def api_delete_transaction(tx_id: int):
    with get_db() as conn:
        tombstones = record_deleted_tombstones(conn, [tx_id])
        conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
    return {"deleted": True, "plaid_tombstones_recorded": tombstones}


# ---------------------------------------------------------------------------
# Merchants Directory & Bulk Merchant Renaming
# ---------------------------------------------------------------------------
@app.get("/api/merchants")
def api_list_merchants():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                COALESCE(t.merchant_clean, t.merchant_raw, 'Unknown') AS merchant,
                COUNT(*) AS tx_count,
                ROUND(SUM(CASE WHEN t.amount < 0 THEN -t.amount ELSE 0 END), 2) AS total_spent,
                MAX(t.tx_date) AS last_date,
                MAX(c.name) AS sample_category
            FROM transactions t
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE COALESCE(t.is_split_parent, 0) = 0 AND t.is_hidden = 0
            GROUP BY COALESCE(t.merchant_clean, t.merchant_raw, 'Unknown')
            ORDER BY tx_count DESC, total_spent DESC
            LIMIT 200
            """
        ).fetchall()
        logo_map = _build_merchant_logo_map(conn)
    out = []
    for r in rows:
        d = dict(r)
        brand = resolve_merchant_brand(d["merchant"])
        d["brand_badge"] = brand["badge"]
        d["brand_color"] = brand["color"]
        d["merchant_logo_url"] = logo_map.get((d["merchant"] or "").strip().lower())
        out.append(d)
    return {"merchants": out}


@app.post("/api/merchants/rename")
def api_rename_merchant(payload: MerchantRenamePayload):
    old_m = payload.old_merchant.strip()
    new_m = payload.new_merchant.strip()
    if not old_m or not new_m:
        raise HTTPException(status_code=400, detail="Both old_merchant and new_merchant are required.")

    with get_db() as conn:
        if payload.default_category_id is not None:
            cur = conn.execute(
                """
                UPDATE transactions
                SET merchant_clean = ?, category_id = ?
                WHERE lower(COALESCE(merchant_clean, '')) = lower(?)
                   OR lower(COALESCE(merchant_raw, '')) = lower(?)
                """,
                (new_m, payload.default_category_id, old_m, old_m),
            )
        else:
            cur = conn.execute(
                """
                UPDATE transactions
                SET merchant_clean = ?
                WHERE lower(COALESCE(merchant_clean, '')) = lower(?)
                   OR lower(COALESCE(merchant_raw, '')) = lower(?)
                """,
                (new_m, old_m, old_m),
            )
        updated = cur.rowcount

        rule_id = None
        if payload.create_rule:
            c2 = conn.execute(
                """
                INSERT INTO rules (priority, match_merchant_regex, set_merchant, set_category_id, enabled)
                VALUES (15, ?, ?, ?, 1)
                """,
                (re.escape(old_m), new_m, payload.default_category_id),
            )
            rule_id = c2.lastrowid

    return {"updated_transactions": updated, "created_rule_id": rule_id}


# ---------------------------------------------------------------------------
# Rules Engine
# ---------------------------------------------------------------------------
@app.get("/api/rules")
def api_list_rules():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                r.*,
                a.name AS match_account_name,
                c.name AS set_category_name,
                c.group_name AS set_category_group_name,
                b.name AS set_bill_name,
                ta.name AS set_transfer_account_name
            FROM rules r
            LEFT JOIN accounts a ON a.id = r.match_account_id
            LEFT JOIN categories c ON c.id = r.set_category_id
            LEFT JOIN bills b ON b.id = r.set_bill_id
            LEFT JOIN accounts ta ON ta.id = r.set_transfer_account_id
            ORDER BY r.priority ASC, r.id ASC
            """
        ).fetchall()
    return {"rules": [dict(r) for r in rows]}


def _ensure_rule_has_matcher(
    match_merchant_regex: Optional[str],
    match_account_id: Optional[int],
    min_amount: Optional[float],
    max_amount: Optional[float],
) -> None:
    if (
        not (match_merchant_regex or "").strip()
        and match_account_id is None
        and min_amount is None
        and max_amount is None
    ):
        raise HTTPException(
            status_code=400,
            detail="Rule must include at least one match criterion (match_merchant_regex, match_account_id, min_amount, or max_amount).",
        )


@app.post("/api/rules")
def api_create_rule(payload: RulePayload):
    match_type = normalize_rule_match_type(payload.match_type)
    direction = normalize_rule_direction(payload.direction)
    if match_type == "regex":
        try:
            validate_regex(payload.match_merchant_regex)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    clean_regex = (payload.match_merchant_regex or "").strip() or None
    clean_exclude = (payload.exclude_merchant_contains or "").strip() or None
    _ensure_rule_has_matcher(clean_regex, payload.match_account_id, payload.min_amount, payload.max_amount)

    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO rules (
                priority, match_type, match_merchant_regex, exclude_merchant_contains,
                direction, match_account_id, min_amount, max_amount,
                set_merchant, set_category_id, set_transfer_account_id, set_is_bill, set_bill_id,
                set_is_transfer, set_is_hidden, set_exclude_from_budget,
                set_exclude_from_reports, set_is_reviewed, set_tags, enabled
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.priority,
                match_type,
                clean_regex,
                clean_exclude,
                direction,
                payload.match_account_id,
                payload.min_amount,
                payload.max_amount,
                (payload.set_merchant or "").strip() or None,
                payload.set_category_id,
                payload.set_transfer_account_id,
                payload.set_is_bill,
                payload.set_bill_id,
                payload.set_is_transfer,
                payload.set_is_hidden,
                payload.set_exclude_from_budget,
                payload.set_exclude_from_reports,
                payload.set_is_reviewed,
                (payload.set_tags or "").strip() or None,
                payload.enabled,
            ),
        )
        rule_id = int(cur.lastrowid)
        applied = {"evaluated": 0, "updated": 0}
        if payload.apply_now:
            applied = apply_rules_to_existing(conn, only_uncategorized=False)
        return {"id": rule_id, "applied": applied}


@app.patch("/api/rules/{rule_id}")
def api_update_rule(rule_id: int, payload: RulePayload):
    fields = payload.model_fields_set

    with get_db() as conn:
        existing = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Rule not found")

        priority = payload.priority if "priority" in fields else existing["priority"]
        match_type = (
            normalize_rule_match_type(payload.match_type)
            if "match_type" in fields
            else normalize_rule_match_type(existing["match_type"])
        )
        direction = (
            normalize_rule_direction(payload.direction)
            if "direction" in fields
            else normalize_rule_direction(existing["direction"] if "direction" in existing.keys() else "any")
        )
        match_merchant_regex = (
            ((payload.match_merchant_regex or "").strip() or None)
            if "match_merchant_regex" in fields
            else existing["match_merchant_regex"]
        )
        exclude_merchant_contains = (
            ((payload.exclude_merchant_contains or "").strip() or None)
            if "exclude_merchant_contains" in fields
            else existing["exclude_merchant_contains"]
        )
        if match_type == "regex" and match_merchant_regex:
            try:
                validate_regex(match_merchant_regex)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        match_account_id = payload.match_account_id if "match_account_id" in fields else existing["match_account_id"]
        min_amount = payload.min_amount if "min_amount" in fields else existing["min_amount"]
        max_amount = payload.max_amount if "max_amount" in fields else existing["max_amount"]
        set_merchant = (
            ((payload.set_merchant or "").strip() or None)
            if "set_merchant" in fields
            else existing["set_merchant"]
        )
        set_category_id = payload.set_category_id if "set_category_id" in fields else existing["set_category_id"]
        set_transfer_account_id = (
            payload.set_transfer_account_id
            if "set_transfer_account_id" in fields
            else (existing["set_transfer_account_id"] if "set_transfer_account_id" in existing.keys() else None)
        )
        set_is_bill = payload.set_is_bill if "set_is_bill" in fields else existing["set_is_bill"]
        set_bill_id = payload.set_bill_id if "set_bill_id" in fields else existing["set_bill_id"]
        set_is_transfer = payload.set_is_transfer if "set_is_transfer" in fields else existing["set_is_transfer"]
        set_is_hidden = payload.set_is_hidden if "set_is_hidden" in fields else existing["set_is_hidden"]
        set_exclude_from_budget = (
            payload.set_exclude_from_budget
            if "set_exclude_from_budget" in fields
            else existing["set_exclude_from_budget"]
        )
        set_exclude_from_reports = (
            payload.set_exclude_from_reports
            if "set_exclude_from_reports" in fields
            else existing["set_exclude_from_reports"]
        )
        set_is_reviewed = payload.set_is_reviewed if "set_is_reviewed" in fields else existing["set_is_reviewed"]
        set_tags = (
            ((payload.set_tags or "").strip() or None)
            if "set_tags" in fields
            else existing["set_tags"]
        )
        enabled = payload.enabled if "enabled" in fields else existing["enabled"]

        _ensure_rule_has_matcher(match_merchant_regex, match_account_id, min_amount, max_amount)

        conn.execute(
            """
            UPDATE rules
            SET priority = ?,
                match_type = ?,
                match_merchant_regex = ?,
                exclude_merchant_contains = ?,
                direction = ?,
                match_account_id = ?,
                min_amount = ?,
                max_amount = ?,
                set_merchant = ?,
                set_category_id = ?,
                set_transfer_account_id = ?,
                set_is_bill = ?,
                set_bill_id = ?,
                set_is_transfer = ?,
                set_is_hidden = ?,
                set_exclude_from_budget = ?,
                set_exclude_from_reports = ?,
                set_is_reviewed = ?,
                set_tags = ?,
                enabled = ?
            WHERE id = ?
            """,
            (
                priority,
                match_type,
                match_merchant_regex,
                exclude_merchant_contains,
                direction,
                match_account_id,
                min_amount,
                max_amount,
                set_merchant,
                set_category_id,
                set_transfer_account_id,
                set_is_bill,
                set_bill_id,
                set_is_transfer,
                set_is_hidden,
                set_exclude_from_budget,
                set_exclude_from_reports,
                set_is_reviewed,
                set_tags,
                enabled,
                rule_id,
            ),
        )
        applied = {"evaluated": 0, "updated": 0}
        if payload.apply_now:
            applied = apply_rules_to_existing(conn, only_uncategorized=False)
        return {"updated": True, "applied": applied}


@app.delete("/api/rules/{rule_id}")
def api_delete_rule(rule_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    return {"deleted": True}


@app.post("/api/rules/preview")
def api_preview_rule(payload: RulePayload):
    with get_db() as conn:
        try:
            return preview_rule(conn, payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/rules/apply")
def api_apply_rules(only_uncategorized: bool = Query(default=False)):
    with get_db() as conn:
        return apply_rules_to_existing(conn, only_uncategorized=only_uncategorized)


@app.post("/api/rules/consolidate-bills")
def api_consolidate_bill_rules():
    with get_db() as conn:
        return consolidate_redundant_bill_rules(conn)


# ---------------------------------------------------------------------------
# Searchable, Drill-Down Reports View
# ---------------------------------------------------------------------------
def _parse_csv_int_list(raw: Any) -> Optional[List[int]]:
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        vals: List[int] = []
        for item in raw:
            try:
                vals.append(int(item))
            except (TypeError, ValueError):
                pass
        return vals or None
    if not isinstance(raw, str):
        return None
    vals = []
    for part in raw.split(","):
        s = part.strip()
        if not s:
            continue
        try:
            vals.append(int(s))
        except ValueError:
            pass
    return vals or None


@app.get("/api/reports")
def api_reports(
    start_month: Optional[str] = Query(default=None),
    end_month: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    spending_filter: str = Query(default="all"),
    search: Optional[str] = Query(default=None),
    account_id: Optional[int] = Query(default=None),
    group_id: Optional[int] = Query(default=None),
    category_id: Optional[int] = Query(default=None),
    group_ids: Optional[str] = Query(default=None),
    category_ids: Optional[str] = Query(default=None),
):
    parsed_group_ids = _parse_csv_int_list(group_ids)
    parsed_category_ids = _parse_csv_int_list(category_ids)
    with get_db() as conn:
        rep = get_reports_view(
            conn,
            start_month=start_month,
            end_month=end_month,
            start_date=start_date,
            end_date=end_date,
            spending_filter=spending_filter,
            search=search,
            account_id=account_id,
            group_id=group_id,
            category_id=category_id,
            group_ids=parsed_group_ids,
            category_ids=parsed_category_ids,
        )
        logo_map = _build_merchant_logo_map(conn)
    rep["matching_transactions"] = [_attach_tx_brand(tx, logo_map=logo_map) for tx in rep.get("matching_transactions", [])]
    return rep


# ---------------------------------------------------------------------------
# CSV Import & Full Portable Export (Monarch, Simplifi, & Sol Native + ZIPs)
# ---------------------------------------------------------------------------
def _parse_optional_account_id(raw_val: Optional[str]) -> Optional[int]:
    val = (raw_val or "").strip()
    if not val or val in ("auto", "none", "null"):
        return None
    return int(val)


def _parse_form_bool(raw_val: Any, default: bool = False) -> bool:
    if isinstance(raw_val, bool):
        return raw_val
    if raw_val is None:
        return default
    return str(raw_val).strip().lower() in ("1", "true", "yes", "on")


def _parse_optional_account_map(raw_val: Optional[str]) -> Optional[Dict[str, int]]:
    val = (raw_val or "").strip()
    if not val:
        return None
    try:
        parsed = json.loads(val)
        if not isinstance(parsed, dict):
            return None
        return {str(k): int(v) for k, v in parsed.items() if k and v is not None}
    except (ValueError, TypeError):
        return None


@app.get("/api/csv/presets")
def api_csv_presets():
    return {"presets": CSV_PRESETS}


@app.post("/api/csv/detect-accounts")
async def api_csv_detect_accounts(file: UploadFile = File(...)):
    raw_bytes = await file.read()
    csv_text = raw_bytes.decode("utf-8", errors="replace")
    with get_db() as conn:
        try:
            return detect_accounts_from_csv(conn, csv_text=csv_text, filename=file.filename or "")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/csv/preview")
async def api_csv_preview(
    file: UploadFile = File(...),
    account_id: str = Form(""),
    preset: str = Form("auto"),
    date_col: str = Form(""),
    merchant_col: str = Form(""),
    original_statement_col: str = Form(""),
    amount_col: str = Form(""),
    debit_col: str = Form(""),
    credit_col: str = Form(""),
    type_col: str = Form(""),
    account_col: str = Form(""),
    category_col: str = Form(""),
    notes_col: str = Form(""),
    tags_col: str = Form(""),
    reviewed_col: str = Form(""),
    pending_col: str = Form(""),
    external_id_col: str = Form(""),
    sign_convention: str = Form(""),
    auto_create_categories: str = Form("true"),
    clear_existing_categories: str = Form("false"),
    skip_dedup: str = Form("false"),
    account_map_json: str = Form(""),
):
    raw_bytes = await file.read()
    csv_text = raw_bytes.decode("utf-8", errors="replace")
    resolved_acct_id = _parse_optional_account_id(account_id)
    acct_map = _parse_optional_account_map(account_map_json)
    custom = {
        "date_col": date_col,
        "merchant_col": merchant_col,
        "original_statement_col": original_statement_col,
        "amount_col": amount_col,
        "debit_col": debit_col,
        "credit_col": credit_col,
        "type_col": type_col,
        "account_col": account_col,
        "category_col": category_col,
        "notes_col": notes_col,
        "tags_col": tags_col,
        "reviewed_col": reviewed_col,
        "pending_col": pending_col,
        "external_id_col": external_id_col,
        "sign_convention": sign_convention,
    }
    with get_db() as conn:
        try:
            summary, staged, warnings = parse_and_stage_csv(
                conn,
                csv_text=csv_text,
                account_id=resolved_acct_id,
                preset=preset,
                custom_mapping=custom,
                auto_create_categories=_parse_form_bool(auto_create_categories, True),
                clear_existing_categories=_parse_form_bool(clear_existing_categories, False),
                skip_dedup=_parse_form_bool(skip_dedup, False),
                account_map=acct_map,
            )
            return {
                "summary": summary,
                "sample_rows": staged[:80],
                "warnings": warnings[:25],
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/csv/commit")
async def api_csv_commit(
    file: UploadFile = File(...),
    account_id: str = Form(""),
    preset: str = Form("auto"),
    date_col: str = Form(""),
    merchant_col: str = Form(""),
    original_statement_col: str = Form(""),
    amount_col: str = Form(""),
    debit_col: str = Form(""),
    credit_col: str = Form(""),
    type_col: str = Form(""),
    account_col: str = Form(""),
    category_col: str = Form(""),
    notes_col: str = Form(""),
    tags_col: str = Form(""),
    reviewed_col: str = Form(""),
    pending_col: str = Form(""),
    external_id_col: str = Form(""),
    sign_convention: str = Form(""),
    auto_create_categories: str = Form("true"),
    clear_existing_categories: str = Form("false"),
    include_new_categories_in_budget: str = Form("false"),
    skip_dedup: str = Form("false"),
    merge_matched_duplicates: str = Form("true"),
    set_sync_cutoff: str = Form("false"),
    account_map_json: str = Form(""),
):
    raw_bytes = await file.read()
    csv_text = raw_bytes.decode("utf-8", errors="replace")
    resolved_acct_id = _parse_optional_account_id(account_id)
    acct_map = _parse_optional_account_map(account_map_json)
    custom = {
        "date_col": date_col,
        "merchant_col": merchant_col,
        "original_statement_col": original_statement_col,
        "amount_col": amount_col,
        "debit_col": debit_col,
        "credit_col": credit_col,
        "type_col": type_col,
        "account_col": account_col,
        "category_col": category_col,
        "notes_col": notes_col,
        "tags_col": tags_col,
        "reviewed_col": reviewed_col,
        "pending_col": pending_col,
        "external_id_col": external_id_col,
        "sign_convention": sign_convention,
    }
    with get_db() as conn:
        try:
            return commit_csv_import(
                conn,
                csv_text=csv_text,
                account_id=resolved_acct_id,
                preset=preset,
                custom_mapping=custom,
                auto_create_categories=_parse_form_bool(auto_create_categories, True),
                clear_existing_categories=_parse_form_bool(clear_existing_categories, False),
                include_new_categories_in_budget=_parse_form_bool(include_new_categories_in_budget, False),
                skip_dedup=_parse_form_bool(skip_dedup, False),
                merge_matched_duplicates=_parse_form_bool(merge_matched_duplicates, True),
                set_sync_cutoff=_parse_form_bool(set_sync_cutoff, False),
                account_map=acct_map,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/csv/balances/preview")
async def api_csv_balances_preview(
    file: UploadFile = File(...),
    account_id: str = Form(""),
    account_map_json: str = Form(""),
):
    raw_bytes = await file.read()
    csv_text = raw_bytes.decode("utf-8", errors="replace")
    resolved_acct_id = _parse_optional_account_id(account_id)
    acct_map = _parse_optional_account_map(account_map_json)
    with get_db() as conn:
        try:
            return preview_balances_csv(
                conn,
                csv_text=csv_text,
                default_account_id=resolved_acct_id,
                account_map=acct_map,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/csv/balances")
async def api_csv_balances(
    file: UploadFile = File(...),
    account_id: str = Form(""),
    account_map_json: str = Form(""),
):
    raw_bytes = await file.read()
    csv_text = raw_bytes.decode("utf-8", errors="replace")
    resolved_acct_id = _parse_optional_account_id(account_id)
    acct_map = _parse_optional_account_map(account_map_json)
    with get_db() as conn:
        try:
            return import_balances_csv(
                conn,
                csv_text=csv_text,
                default_account_id=resolved_acct_id,
                account_map=acct_map,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/export/monarch.zip")
def api_export_monarch_zip():
    with get_db() as conn:
        zip_bytes = build_export_bundle_zip(conn, fmt="monarch")
    filename = f"sol-monarch-export-{date.today().isoformat()}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/simplifi.zip")
def api_export_simplifi_zip():
    with get_db() as conn:
        zip_bytes = build_export_bundle_zip(conn, fmt="simplifi")
    filename = f"sol-simplifi-export-{date.today().isoformat()}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/sol.zip")
def api_export_sol_zip():
    with get_db() as conn:
        zip_bytes = build_export_bundle_zip(conn, fmt="sol")
    filename = f"sol-full-export-{date.today().isoformat()}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/monarch.csv")
def api_export_monarch_csv(account_id: Optional[int] = Query(default=None)):
    with get_db() as conn:
        csv_data = export_monarch_csv(conn, account_id=account_id)
    filename = f"monarch-transactions-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/monarch-balances.csv")
def api_export_monarch_balances_csv(account_id: Optional[int] = Query(default=None)):
    with get_db() as conn:
        csv_data = export_monarch_balances_csv(conn, account_id=account_id)
    filename = f"monarch-balances-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/simplifi.csv")
def api_export_simplifi_csv(
    account_id: Optional[int] = Query(default=None),
    mode: str = Query(default="template"),
):
    with get_db() as conn:
        csv_data = export_simplifi_csv(conn, account_id=account_id, mode=mode)
    filename = f"simplifi-transactions-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/simplifi-balances.csv")
def api_export_simplifi_balances_csv(account_id: Optional[int] = Query(default=None)):
    with get_db() as conn:
        csv_data = export_simplifi_balances_csv(conn, account_id=account_id)
    filename = f"simplifi-balances-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/transactions.csv")
def api_export_transactions_csv(account_id: Optional[int] = Query(default=None)):
    with get_db() as conn:
        csv_data = export_transactions_csv(conn, account_id=account_id)
    filename = f"sol-transactions-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/balances.csv")
def api_export_balances_csv(account_id: Optional[int] = Query(default=None)):
    with get_db() as conn:
        csv_data = export_balances_csv(conn, account_id=account_id)
    filename = f"sol-balances-{date.today().isoformat()}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/family-guide.pdf")
def api_export_family_guide_pdf(download: bool = Query(default=False)):
    day_str = date.today().isoformat()
    with get_db() as conn:
        pdf_bytes = build_family_financial_guide_pdf(conn, backup_date=day_str)
    disp = "attachment" if download else "inline"
    filename = f"00-START-HERE-Family-Financial-Guide-{day_str}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'{disp}; filename="{filename}"'},
    )


@app.get("/api/export/family-guide.html")
def api_export_family_guide_html(download: bool = Query(default=False)):
    day_str = date.today().isoformat()
    with get_db() as conn:
        html_doc = build_family_financial_guide_html(conn, backup_date=day_str)
    headers = {}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="00-START-HERE-Family-Financial-Guide-{day_str}.html"'
    return HTMLResponse(content=html_doc, headers=headers)


@app.get("/api/export/accounts-directory.csv")
def api_export_accounts_directory_csv():
    day_str = date.today().isoformat()
    with get_db() as conn:
        csv_data = export_accounts_directory_csv(conn)
    filename = f"Accounts-Directory-{day_str}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/recurring.csv")
def api_export_recurring_csv():
    day_str = date.today().isoformat()
    with get_db() as conn:
        csv_data = export_recurring_csv(conn)
    filename = f"Recurring-Bills-and-Subscriptions-{day_str}.csv"
    return PlainTextResponse(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/sqlite")
def api_export_sqlite_backup():
    src_conn = connect_db()
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        dst_conn = sqlite3.connect(str(tmp_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        db_bytes = tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)

    filename = f"sol-budget-backup-{date.today().isoformat()}.db"
    return Response(
        content=db_bytes,
        media_type="application/vnd.sqlite3",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/export/full.backup")
def api_export_full_backup():
    day_str = date.today().isoformat()
    archive_bytes, _manifest = build_full_backup_archive(backup_date=day_str)
    filename = f"sol-{day_str}.backup"
    return Response(
        content=archive_bytes,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/backup/restore")
async def api_restore_local_backup(file: UploadFile = File(...)):
    raw_bytes = await file.read()
    try:
        return await asyncio.to_thread(restore_from_backup_bytes, raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Restore failed: {exc}") from exc


class GoogleDriveSettingsPayload(BaseModel):
    google_client_id: Optional[str] = None
    google_client_secret: Optional[str] = None
    drive_folder: Optional[str] = None
    drive_backup_enabled: Optional[bool] = None
    drive_retention_days: Optional[int] = Field(default=None, ge=1, le=90)
    drive_emergency_enabled: Optional[bool] = None
    drive_emergency_folder: Optional[str] = None


class GoogleDriveRestorePayload(BaseModel):
    file_id: Optional[str] = None
    folder_id: Optional[str] = None


@app.get("/api/gdrive/status")
def api_gdrive_status():
    return gdrive_get_status()


@app.put("/api/gdrive/settings")
def api_gdrive_save_settings(payload: GoogleDriveSettingsPayload):
    settings = get_settings()
    with get_db() as conn:
        def _upsert_setting(key: str, value: str) -> None:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
                """,
                (key, value),
            )

        if payload.google_client_id is not None and payload.google_client_id.strip():
            _upsert_setting("google_client_id", payload.google_client_id.strip())
        if payload.google_client_secret is not None and payload.google_client_secret.strip():
            enc = encrypt_secret(payload.google_client_secret.strip(), settings.secret_key_path)
            if enc:
                _upsert_setting("google_client_secret_encrypted", enc)
        if payload.drive_folder is not None and payload.drive_folder.strip():
            _upsert_setting("drive_folder", payload.drive_folder.strip())
        if payload.drive_backup_enabled is not None:
            _upsert_setting("drive_backup_enabled", "true" if payload.drive_backup_enabled else "false")
        if payload.drive_retention_days is not None:
            _upsert_setting("drive_retention_days", str(max(1, min(90, int(payload.drive_retention_days)))))
        if payload.drive_emergency_enabled is not None:
            _upsert_setting("drive_emergency_enabled", "true" if payload.drive_emergency_enabled else "false")
        if payload.drive_emergency_folder is not None and payload.drive_emergency_folder.strip():
            _upsert_setting("drive_emergency_folder", payload.drive_emergency_folder.strip())

    if (payload.google_client_id and payload.google_client_id.strip()) or (
        payload.google_client_secret and payload.google_client_secret.strip()
    ):
        gdrive_clear_last_error()

    return gdrive_get_status()


@app.post("/api/gdrive/connect")
def api_gdrive_connect():
    try:
        return gdrive_start_device_flow()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Google sign-in error: {exc}") from exc


@app.post("/api/gdrive/disconnect")
def api_gdrive_disconnect():
    gdrive_disconnect()
    return gdrive_get_status()


@app.post("/api/gdrive/backup")
def api_gdrive_run_backup():
    try:
        return run_google_drive_backup()
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/gdrive/backups")
def api_gdrive_list_backups():
    try:
        return list_drive_backups()
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Could not list Google Drive backups: {exc}") from exc


@app.post("/api/gdrive/restore")
def api_gdrive_restore_backup(payload: GoogleDriveRestorePayload):
    try:
        return restore_from_google_drive(file_id=payload.file_id, folder_id=payload.folder_id)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Restore from Google Drive failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Sol MCP Server (Gemini Web / Streamable HTTP) & OAuth 2.1
# ---------------------------------------------------------------------------
class McpSettingsPayload(BaseModel):
    enabled: Optional[bool] = None
    allow_writes: Optional[bool] = None
    allow_dcr: Optional[bool] = None
    public_url: Optional[str] = None
    passcode: Optional[str] = None
    cf_access_enabled: Optional[bool] = None
    cf_team_domain: Optional[str] = None
    cf_aud: Optional[str] = None


class McpRotatePayload(BaseModel):
    rotate_passcode: bool = False


class McpRevokePayload(BaseModel):
    session_id: Optional[str] = None


@app.get("/api/mcp/status")
def api_mcp_status(request: Request):
    with get_db() as conn:
        origin = resolve_public_origin(conn, request.headers, request.url)
        return get_mcp_status(conn, request_origin=origin)


@app.put("/api/mcp/settings")
def api_mcp_save_settings(payload: McpSettingsPayload, request: Request):
    with get_db() as conn:
        try:
            save_mcp_settings(
                conn,
                enabled=payload.enabled,
                allow_writes=payload.allow_writes,
                allow_dcr=payload.allow_dcr,
                public_url=payload.public_url,
                passcode=payload.passcode,
                cf_access_enabled=payload.cf_access_enabled,
                cf_team_domain=payload.cf_team_domain,
                cf_aud=payload.cf_aud,
            )
            origin = resolve_public_origin(conn, request.headers, request.url)
            return get_mcp_status(conn, request_origin=origin)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/mcp/rotate-credentials")
def api_mcp_rotate_credentials(payload: McpRotatePayload, request: Request):
    with get_db() as conn:
        rotate_mcp_credentials(conn, rotate_passcode=payload.rotate_passcode)
        origin = resolve_public_origin(conn, request.headers, request.url)
        return get_mcp_status(conn, request_origin=origin)


@app.post("/api/mcp/revoke")
def api_mcp_revoke(payload: McpRevokePayload, request: Request):
    with get_db() as conn:
        revoked = revoke_mcp_tokens(conn, session_id=payload.session_id)
        origin = resolve_public_origin(conn, request.headers, request.url)
        status = get_mcp_status(conn, request_origin=origin)
        return {"revoked": revoked, **status}


@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
def oauth_protected_resource_metadata(request: Request):
    with get_db() as conn:
        origin = resolve_public_origin(conn, request.headers, request.url)
        return build_protected_resource_metadata(origin)


@app.get("/.well-known/oauth-authorization-server")
def oauth_authorization_server_metadata(request: Request):
    with get_db() as conn:
        origin = resolve_public_origin(conn, request.headers, request.url)
        return build_authorization_server_metadata(conn, origin)


@app.post("/oauth/register")
async def oauth_dynamic_register(request: Request):
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    with get_db() as conn:
        try:
            reg = register_dynamic_client(conn, body if isinstance(body, dict) else {})
            return JSONResponse(content=reg, status_code=201)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/oauth/authorize")
def oauth_authorize_get(
    client_id: str = Query(default=""),
    redirect_uri: str = Query(default=""),
    response_type: str = Query(default="code"),
    state: str = Query(default=""),
    scope: str = Query(default="sol:read sol:write"),
    code_challenge: str = Query(default=""),
    code_challenge_method: str = Query(default="S256"),
):
    if response_type != "code":
        raise HTTPException(status_code=400, detail="Unsupported response_type (expected 'code')")
    with get_db() as conn:
        status = get_mcp_status(conn)
        if not status["enabled"]:
            return HTMLResponse(
                "<h3>Sol MCP Server is disabled.</h3><p>Enable it in Sol Settings &rarr; AI &amp; MCP first.</p>",
                status_code=403,
            )
        html_doc = render_authorize_html(
            client_name=client_id or "Gemini Custom App",
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            allow_writes=bool(status["allow_writes"]),
        )
        return HTMLResponse(content=html_doc)


@app.post("/oauth/authorize")
async def oauth_authorize_post(request: Request):
    form = await request.form()
    decision = str(form.get("decision") or "deny")
    client_id = str(form.get("client_id") or "")
    redirect_uri = str(form.get("redirect_uri") or "")
    state = str(form.get("state") or "")
    scope = str(form.get("scope") or "sol:read sol:write")
    code_challenge = str(form.get("code_challenge") or "")
    code_challenge_method = str(form.get("code_challenge_method") or "S256")
    passcode = str(form.get("passcode") or "")

    sep = "&" if "?" in redirect_uri else "?"
    if decision != "approve":
        params = {"error": "access_denied"}
        if state:
            params["state"] = state
        return RedirectResponse(url=f"{redirect_uri}{sep}{urlencode(params)}", status_code=302)

    remote_ip = (
        (request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for") or "")
        .split(",")[0]
        .strip()
        or (request.client.host if request.client else "unknown")
    )
    with get_db() as conn:
        status = get_mcp_status(conn)
        code, err = create_authorization_code(
            conn,
            client_id=client_id,
            redirect_uri=redirect_uri,
            scope=scope,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            passcode=passcode,
            remote_ip=remote_ip,
        )
        if err or not code:
            html_doc = render_authorize_html(
                client_name=client_id or "Gemini Custom App",
                client_id=client_id,
                redirect_uri=redirect_uri,
                state=state,
                scope=scope,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                allow_writes=bool(status["allow_writes"]),
                error_message=err or "Authorization failed.",
            )
            return HTMLResponse(content=html_doc, status_code=400)

    params = {"code": code}
    if state:
        params["state"] = state
    return RedirectResponse(url=f"{redirect_uri}{sep}{urlencode(params)}", status_code=302)


@app.post("/oauth/token")
async def oauth_token_endpoint(request: Request):
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        data = await request.json()
    else:
        form = await request.form()
        data = dict(form)

    client_id = str(data.get("client_id") or "")
    client_secret = str(data.get("client_secret") or "")

    # Support HTTP Basic client auth (RFC 6749 client_secret_basic)
    auth_hdr = request.headers.get("authorization") or ""
    if auth_hdr.lower().startswith("basic ") and (not client_id or not client_secret):
        try:
            import base64 as _b64

            decoded = _b64.b64decode(auth_hdr[6:].strip()).decode("utf-8")
            if ":" in decoded:
                b_id, b_sec = decoded.split(":", 1)
                client_id = client_id or b_id
                client_secret = client_secret or b_sec
        except Exception:
            pass

    with get_db() as conn:
        try:
            tok = exchange_oauth_token(
                conn,
                grant_type=str(data.get("grant_type") or ""),
                code=str(data.get("code") or ""),
                redirect_uri=str(data.get("redirect_uri") or ""),
                client_id=client_id,
                client_secret=client_secret,
                code_verifier=str(data.get("code_verifier") or ""),
                refresh_token=str(data.get("refresh_token") or ""),
            )
            return JSONResponse(
                content=tok,
                headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
            )
        except PermissionError as exc:
            return JSONResponse(content={"error": "access_denied", "error_description": str(exc)}, status_code=403)
        except ValueError as exc:
            return JSONResponse(content={"error": "invalid_grant", "error_description": str(exc)}, status_code=400)


def _dispatch_mcp_tool(tool_name: str, args: Dict[str, Any]) -> Any:
    """Dispatches MCP tool calls directly to Sol's own validated API handlers."""
    # --- Read Tools ---
    if tool_name == "get_dashboard":
        return api_dashboard(month=args.get("month"))
    if tool_name == "get_spending_plan":
        return api_get_budget(month=args.get("month"))
    if tool_name == "run_report":
        return api_reports(
            start_month=args.get("start_month"),
            end_month=args.get("end_month"),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            spending_filter=args.get("spending_filter") or "all",
            search=args.get("search"),
            account_id=args.get("account_id"),
            group_id=args.get("group_id"),
            category_id=args.get("category_id"),
            group_ids=args.get("group_ids"),
            category_ids=args.get("category_ids"),
        )
    if tool_name == "list_accounts":
        return api_list_accounts()
    if tool_name == "get_balance_history":
        return api_balance_history(
            account_id=args.get("account_id"),
            account_ids=None,
            group=args.get("group"),
            include_closed=bool(args.get("include_closed", False)),
        )
    if tool_name == "list_transactions":
        return api_list_transactions(
            month=args.get("month"),
            start_date=args.get("start_date"),
            end_date=args.get("end_date"),
            search=args.get("search"),
            account_id=args.get("account_id"),
            group_id=args.get("group_id"),
            category_id=args.get("category_id"),
            bucket=args.get("bucket"),
            review_status=args.get("review_status"),
            include_hidden=bool(args.get("include_hidden", False)),
            include_ids=False,
            limit=min(500, max(1, int(args.get("limit") or 100))),
            offset=max(0, int(args.get("offset") or 0)),
        )
    if tool_name == "list_categories":
        return api_list_categories()
    if tool_name == "list_recurring_bills":
        return api_list_bills()
    if tool_name == "get_recurring_suggestions":
        return api_bill_suggestions()
    if tool_name == "list_rules":
        return api_list_rules()
    if tool_name == "list_merchants":
        return api_list_merchants()
    if tool_name == "find_transfer_candidates":
        return api_transfer_candidates(int(args["tx_id"]))
    if tool_name == "preview_rule":
        return api_preview_rule(RulePayload(**args))
    if tool_name == "get_category_suggestions":
        return api_category_suggestions(
            tx_id=int(args["tx_id"]) if args.get("tx_id") is not None else None,
            merchant=args.get("merchant"),
            amount=float(args["amount"]) if args.get("amount") is not None else None,
            account_id=int(args["account_id"]) if args.get("account_id") is not None else None,
            tx_date=args.get("tx_date"),
            limit=min(12, max(1, int(args.get("limit") or 6))),
        )

    # --- Transactions Write Tools ---
    if tool_name == "create_transaction":
        return api_create_transaction(TransactionCreatePayload(**args))
    if tool_name == "update_transaction":
        tx_id = int(args["tx_id"])
        patch_args = {k: v for k, v in args.items() if k != "tx_id"}
        return api_update_transaction(tx_id, TransactionUpdatePayload(**patch_args))
    if tool_name == "delete_transaction":
        return api_delete_transaction(int(args["tx_id"]))
    if tool_name == "split_transaction":
        return api_split_transaction(int(args["tx_id"]), TransactionSplitPayload(splits=args["splits"]))
    if tool_name == "unsplit_transaction":
        return api_unsplit_transaction(int(args["tx_id"]))
    if tool_name == "bulk_update_transactions":
        return api_bulk_update_transactions(TransactionBulkPayload(**args))
    if tool_name == "review_all_transactions":
        return api_review_all_transactions(month=args.get("month"))
    if tool_name == "link_transfer_pair":
        return api_link_transfer(int(args["tx_id"]), TransferLinkPayload(peer_tx_id=int(args["peer_tx_id"])))
    if tool_name == "unlink_transfer_pair":
        return api_unlink_transfer(int(args["tx_id"]))
    if tool_name == "auto_link_transfers":
        return api_auto_link_transfers()
    if tool_name == "sync_transfers":
        return api_sync_linked_transfers()
    if tool_name == "rename_merchant":
        return api_rename_merchant(MerchantRenamePayload(**args))

    # --- Budget & Categories / Groups Write Tools ---
    if tool_name == "set_budget_target":
        return api_put_budget_target(BudgetTargetPayload(**args))
    if tool_name == "create_category_group":
        return api_create_category_group(CategoryGroupCreatePayload(**args))
    if tool_name == "update_category_group":
        gid = int(args["group_id"])
        patch_args = {k: v for k, v in args.items() if k != "group_id"}
        return api_update_category_group(gid, CategoryGroupUpdatePayload(**patch_args))
    if tool_name == "delete_category_group":
        return api_delete_category_group(int(args["group_id"]))
    if tool_name == "create_category":
        return api_create_category(CategoryCreatePayload(**args))
    if tool_name == "update_category":
        cid = int(args["category_id"])
        patch_args = {k: v for k, v in args.items() if k != "category_id"}
        return api_update_category(cid, CategoryUpdatePayload(**patch_args))
    if tool_name == "delete_category":
        return api_delete_category(int(args["category_id"]))
    if tool_name == "bulk_category_budget_visibility":
        return api_bulk_category_budget_visibility(CategoryBulkVisibilityPayload(**args))

    # --- Recurring Bills, Subscriptions & Income Write Tools ---
    if tool_name == "create_recurring_bill":
        return api_create_bill(BillCreatePayload(**args))
    if tool_name == "update_recurring_bill":
        bid = int(args["bill_id"])
        patch_args = {k: v for k, v in args.items() if k != "bill_id"}
        return api_update_bill(bid, BillUpdatePayload(**patch_args))
    if tool_name == "delete_recurring_bill":
        return api_delete_bill(int(args["bill_id"]))
    if tool_name == "skip_recurring_bill":
        return api_skip_bill_month(
            int(args["bill_id"]),
            BillSkipPayload(month=str(args["month"]), skip=bool(args.get("skip", True))),
        )
    if tool_name == "dismiss_recurring_suggestion":
        return api_dismiss_bill_suggestion(BillSuggestionDismissPayload(suggestion_key=str(args["suggestion_key"])))

    # --- Rules Write Tools ---
    if tool_name == "create_rule":
        return api_create_rule(RulePayload(**args))
    if tool_name == "update_rule":
        rid = int(args["rule_id"])
        patch_args = {k: v for k, v in args.items() if k != "rule_id"}
        return api_update_rule(rid, RulePayload(**patch_args))
    if tool_name == "delete_rule":
        return api_delete_rule(int(args["rule_id"]))
    if tool_name == "consolidate_bill_rules":
        return api_consolidate_bill_rules()
    if tool_name == "apply_rules":
        return api_apply_rules(only_uncategorized=bool(args.get("only_uncategorized", False)))

    # --- Accounts & Balances Write Tools ---
    if tool_name == "create_account":
        return api_create_account(AccountCreatePayload(**args))
    if tool_name == "update_account":
        aid = int(args["account_id"])
        patch_args = {k: v for k, v in args.items() if k != "account_id"}
        return api_update_account(aid, AccountUpdatePayload(**patch_args))
    if tool_name == "close_account":
        aid = int(args["account_id"])
        return api_close_account(aid, AccountClosePayload(closed_at=args.get("closed_at")))
    if tool_name == "reopen_account":
        return api_reopen_account(int(args["account_id"]))
    if tool_name == "reorder_accounts":
        return api_reorder_accounts(AccountReorderPayload(ordered_ids=args["ordered_ids"]))
    if tool_name == "save_account_group_order":
        return api_save_account_group_order(AccountGroupOrderPayload(group_order=args["group_order"]))
    if tool_name == "log_balance_snapshot":
        return api_balance_checkin(BalanceCheckinPayload(**args))

    raise ValueError(f"Unsupported MCP tool: {tool_name}")


@app.post("/mcp")
async def mcp_streamable_http_post(request: Request):
    with get_db() as conn:
        origin = resolve_public_origin(conn, request.headers, request.url)
        session = verify_cf_access_jwt(conn, request.headers.get("cf-access-jwt-assertion") or "")
        if not session:
            session = verify_bearer_token(conn, request.headers.get("authorization") or "")
    if not session:
        return JSONResponse(
            content={"error": "unauthorized", "error_description": "Valid OAuth 2.1 Bearer token required."},
            status_code=401,
            headers={
                "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource/mcp"'
            },
        )
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            content={"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            status_code=400,
        )

    status_code, resp_payload = handle_mcp_rpc(
        get_db,
        body,
        dispatcher=_dispatch_mcp_tool,
        app_version=app.version,
        client_name=session.get("client_name") or "Gemini",
    )
    if (
        isinstance(body, dict)
        and body.get("method") == "tools/call"
        and isinstance(resp_payload, dict)
        and isinstance(resp_payload.get("result"), dict)
        and not resp_payload["result"].get("isError")
    ):
        tool_name = str((body.get("params") or {}).get("name") or "")
        if tool_name and tool_name not in READ_ONLY_TOOLS:
            publish_data_changed(source="mcp", detail=tool_name)
    if status_code == 202 or resp_payload is None:
        return Response(status_code=202)
    return JSONResponse(content=resp_payload, status_code=status_code)


@app.get("/mcp")
def mcp_streamable_http_get():
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@app.delete("/mcp")
def mcp_streamable_http_delete():
    return Response(status_code=200)


# ---------------------------------------------------------------------------
# Built React SPA & PWA Static File Serving
# ---------------------------------------------------------------------------
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"

if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    if FRONTEND_DIST.is_dir():
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() and str(candidate).startswith(str(FRONTEND_DIST.resolve())):
            headers = {"Cache-Control": "no-cache, no-store, must-revalidate"} if full_path in ("sw.js", "manifest.json", "index.html") else None
            return FileResponse(str(candidate), headers=headers)
        index_file = FRONTEND_DIST / "index.html"
        if index_file.is_file():
            return FileResponse(str(index_file), headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    return PlainTextResponse("Sol API is running. Build frontend in sol/frontend to serve UI.", status_code=200)
