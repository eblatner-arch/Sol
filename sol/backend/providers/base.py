from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class NormalizedAccount:
    external_account_id: str
    name: str
    official_name: Optional[str]
    mask: Optional[str]
    account_type: str  # 'checking' | 'savings' | 'credit' | 'investment' | 'loan' | 'asset'
    current_balance: Optional[float]  # Positive for assets, negative for liabilities/credit owed; None if omitted
    available_balance: Optional[float] = None
    credit_limit: Optional[float] = None


@dataclass
class NormalizedTransaction:
    external_tx_id: str
    external_account_id: str
    tx_date: str  # 'YYYY-MM-DD'
    amount: float  # Outflow negative, inflow positive
    merchant_raw: str
    merchant_clean: Optional[str] = None
    is_pending: bool = False
    pending_external_tx_id: Optional[str] = None
    merchant_logo_url: Optional[str] = None
    merchant_website: Optional[str] = None
    counterparty_name: Optional[str] = None
    payment_channel: Optional[str] = None
    raw_payload: str = "{}"


@dataclass
class NormalizedHolding:
    external_account_id: str
    security_id: str
    security_name: str
    ticker_symbol: Optional[str] = None
    security_type: Optional[str] = None
    quantity: float = 0.0
    institution_price: Optional[float] = None
    institution_value: float = 0.0
    cost_basis: Optional[float] = None
    iso_currency_code: str = "USD"


@dataclass
class ProviderSyncResult:
    accounts: List[NormalizedAccount] = field(default_factory=list)
    holdings: List[NormalizedHolding] = field(default_factory=list)
    added: List[NormalizedTransaction] = field(default_factory=list)
    modified: List[NormalizedTransaction] = field(default_factory=list)
    removed_external_tx_ids: List[str] = field(default_factory=list)
    next_cursor: Optional[str] = None
    status: str = "ok"  # 'ok' | 'needs_reauth' | 'error'
    error_message: Optional[str] = None
    plaid_last_update_at: Optional[str] = None
    plaid_last_failed_at: Optional[str] = None
    consent_expiration_time: Optional[str] = None
    last_error_code: Optional[str] = None
    last_error_message: Optional[str] = None
    item_status_fetched: bool = False
    plaid_institution_id: Optional[str] = None
    plaid_update_type: Optional[str] = None
    last_error_type: Optional[str] = None
    last_error_reason: Optional[str] = None
    last_suggested_action: Optional[str] = None
    institution_status: Optional[Dict[str, Any]] = None
    institution_status_fetched: bool = False
    accounts_from_sync: int = 0
    accounts_from_get: int = 0
    sync_pages: int = 0


class SyncProvider(ABC):
    provider_name: str = "base"

    @abstractmethod
    def sync_institution(
        self,
        decrypted_credential: str,
        sync_cursor: Optional[str] = None,
        product_scope: str = "transactions",
    ) -> ProviderSyncResult:
        """
        Fetch cached balances and incremental transactions/holdings for one connected institution.
        Must normalize transaction signs (outflow < 0, inflow > 0) and liability balances (< 0).
        """
        raise NotImplementedError
