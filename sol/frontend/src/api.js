const API_BASE = './api';

// In-memory prefetch cache & in-flight deduplication for instant tab switching
const _getCache = new Map();
const _inFlight = new Map();
let _cacheEpoch = 0;

export function clearApiCache() {
  _cacheEpoch += 1;
  _getCache.clear();
  _inFlight.clear();
}

function buildQueryPath(base, params = {}) {
  const qs = new URLSearchParams();
  Object.keys(params)
    .sort()
    .forEach((k) => {
      const v = params[k];
      if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
    });
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  return `${base}${suffix}`;
}

function getCachedPath(path) {
  return _getCache.has(path) ? _getCache.get(path) : undefined;
}

function isIntegrationAlertPath(path) {
  return (
    path.startsWith('/plaid') ||
    path.startsWith('/sync') ||
    path.startsWith('/institutions') ||
    path.startsWith('/settings/plaid') ||
    path.startsWith('/zillow') ||
    path.includes('/zillow-refresh') ||
    path.endsWith('/close') ||
    path.endsWith('/reopen') ||
    path.startsWith('/gdrive')
  );
}

async function request(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const isGet = method === 'GET';

  if (isGet && _inFlight.has(path)) {
    return _inFlight.get(path);
  }

  const reqEpoch = _cacheEpoch;
  const promise = (async () => {
    try {
      const res = await fetch(`${API_BASE}${path}`, {
        cache: 'no-store',
        headers: options.body instanceof FormData
          ? undefined
          : { 'Content-Type': 'application/json', ...(options.headers || {}) },
        ...options,
      });

      if (!res.ok) {
        let detail = `Request failed (${res.status})`;
        try {
          const errJson = await res.json();
          if (errJson?.detail) detail = errJson.detail;
        } catch {
          // ignore non-json error body
        }
        throw new Error(detail);
      }
      const data = await res.json();
      if (isGet) {
        if (_cacheEpoch === reqEpoch) {
          _getCache.set(path, data);
        }
      } else {
        clearApiCache();
      }
      return data;
    } finally {
      if (isGet) _inFlight.delete(path);
      if (typeof window !== 'undefined' && isIntegrationAlertPath(path)) {
        window.dispatchEvent(new CustomEvent('sol:alerts-dirty'));
      }
    }
  })();

  if (isGet) _inFlight.set(path, promise);
  return promise;
}

export const api = {
  getHealth: () => request('/health'),
  getAlerts: () => request('/alerts'),
  clearAlert: (payload) =>
    request('/alerts/clear', { method: 'POST', body: JSON.stringify(payload) }),
  seedDemo: () => request('/demo/seed', { method: 'POST' }),
  resetData: () => request('/demo/reset', { method: 'POST' }),

  getDashboard: (month) => request(`/dashboard${month ? `?month=${encodeURIComponent(month)}` : ''}`),
  getBudget: (month) => request(`/budget${month ? `?month=${encodeURIComponent(month)}` : ''}`),
  putBudgetTarget: (payload) =>
    request('/budget/target', { method: 'PUT', body: JSON.stringify(payload) }),

  getCategories: () => request('/categories'),
  getCategorySuggestions: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
    });
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request(`/categories/suggestions${suffix}`);
  },
  deleteAllCategories: () =>
    request('/categories/delete-all', { method: 'POST' }),
  seedDefaultCategories: (includeInBudget = 1) =>
    request(`/categories/seed-defaults?include_in_budget=${includeInBudget}`, { method: 'POST' }),
  bulkCategoryBudgetVisibility: (payload) =>
    request('/categories/bulk-budget-visibility', { method: 'POST', body: JSON.stringify(payload) }),
  createCategoryGroup: (payload) =>
    request('/category-groups', { method: 'POST', body: JSON.stringify(payload) }),
  updateCategoryGroup: (id, payload) =>
    request(`/category-groups/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteCategoryGroup: (id) =>
    request(`/category-groups/${id}`, { method: 'DELETE' }),

  createCategory: (payload) =>
    request('/categories', { method: 'POST', body: JSON.stringify(payload) }),
  updateCategory: (id, payload) =>
    request(`/categories/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteCategory: (id) =>
    request(`/categories/${id}`, { method: 'DELETE' }),

  getBills: () => request('/bills'),
  createBill: (payload) =>
    request('/bills', { method: 'POST', body: JSON.stringify(payload) }),
  updateBill: (id, payload) =>
    request(`/bills/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteBill: (id) =>
    request(`/bills/${id}`, { method: 'DELETE' }),
  skipBillMonth: (id, payload) =>
    request(`/bills/${id}/skip`, { method: 'POST', body: JSON.stringify(payload) }),
  getBillSuggestions: () => request('/bills/suggestions'),
  getCachedBillSuggestions: () => getCachedPath('/bills/suggestions'),
  dismissBillSuggestion: (suggestionKey) =>
    request('/bills/suggestions/dismiss', {
      method: 'POST',
      body: JSON.stringify({ suggestion_key: suggestionKey }),
    }),

  getTransactions: (params = {}) => request(buildQueryPath('/transactions', params)),
  getCachedTransactions: (params = {}) => {
    const exact = getCachedPath(buildQueryPath('/transactions', params));
    if (exact) return exact;
    if (!params.include_hidden && !params.start_date && !params.end_date && !params.search) {
      const allCached = getCachedPath(buildQueryPath('/transactions', { include_hidden: false, limit: 500 }));
      if (allCached?.transactions) {
        const filtered = allCached.transactions.filter((tx) => {
          if (params.account_id && String(tx.account_id) !== String(params.account_id)) return false;
          if (params.category_id && String(tx.category_id) !== String(params.category_id)) return false;
          if (params.review_status === 'needs_review' && tx.is_reviewed) return false;
          if (params.review_status === 'reviewed' && !tx.is_reviewed) return false;
          if (params.bucket === 'uncategorized' && (tx.category_id || tx.is_transfer || tx.is_bill || tx.bill_id)) return false;
          if (params.bucket === 'bills' && !(tx.is_bill || tx.bill_id)) return false;
          if (params.bucket === 'transfer' && !(tx.is_transfer || tx.category_bucket === 'transfer')) return false;
          if (params.bucket === 'income' && !(tx.category_bucket === 'income' && !tx.is_bill && !tx.bill_id)) return false;
          return true;
        });
        return {
          total_count: filtered.length,
          needs_review_count: filtered.filter((t) => !t.is_reviewed).length,
          net_sum: Number(filtered.reduce((s, t) => s + Number(t.amount || 0), 0).toFixed(2)),
          transactions: filtered,
          _derived: true,
        };
      }
    }
    return undefined;
  },
  createTransaction: (payload) =>
    request('/transactions', { method: 'POST', body: JSON.stringify(payload) }),
  updateTransaction: (id, payload) =>
    request(`/transactions/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteTransaction: (id) =>
    request(`/transactions/${id}`, { method: 'DELETE' }),
  getTransactionSplits: (txId) =>
    request(`/transactions/${txId}/splits`),
  splitTransaction: (id, payload) =>
    request(`/transactions/${id}/split`, { method: 'POST', body: JSON.stringify(payload) }),
  unsplitTransaction: (id) =>
    request(`/transactions/${id}/unsplit`, { method: 'POST' }),
  bulkUpdateTransactions: (payload) =>
    request('/transactions/bulk', { method: 'POST', body: JSON.stringify(payload) }),
  reviewAllTransactions: (month) =>
    request(`/transactions/review-all${month ? `?month=${encodeURIComponent(month)}` : ''}`, { method: 'POST' }),

  findDuplicates: (params = {}) => request(buildQueryPath('/transactions/duplicates', params)),
  getCachedDuplicates: (params = {}) => getCachedPath(buildQueryPath('/transactions/duplicates', params)),
  mergeDuplicatePair: (payload) =>
    request('/transactions/duplicates/merge', { method: 'POST', body: JSON.stringify(payload) }),
  mergeAllDuplicates: (payload = {}) =>
    request('/transactions/duplicates/merge-all', { method: 'POST', body: JSON.stringify(payload) }),

  getMerchantSummary: (txId) => request(`/transactions/${txId}/merchant-summary`),
  getTransferCandidates: (txId) => request(`/transactions/${txId}/transfer-candidates`),
  linkTransfer: (txId, peerTxId) =>
    request(`/transactions/${txId}/link-transfer`, {
      method: 'POST',
      body: JSON.stringify({ peer_tx_id: peerTxId }),
    }),
  unlinkTransfer: (txId) =>
    request(`/transactions/${txId}/unlink-transfer`, { method: 'POST' }),
  autoLinkTransfers: () =>
    request('/transfers/auto-link', { method: 'POST' }),
  syncTransfers: () =>
    request('/transfers/sync', { method: 'POST' }),

  getMerchants: () => request('/merchants'),
  getCachedMerchants: () => getCachedPath('/merchants'),
  renameMerchant: (payload) =>
    request('/merchants/rename', { method: 'POST', body: JSON.stringify(payload) }),

  getRules: () => request('/rules'),
  getCachedRules: () => getCachedPath('/rules'),
  createRule: (payload) =>
    request('/rules', { method: 'POST', body: JSON.stringify(payload) }),
  updateRule: (id, payload) =>
    request(`/rules/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deleteRule: (id) =>
    request(`/rules/${id}`, { method: 'DELETE' }),
  previewRule: (payload) =>
    request('/rules/preview', { method: 'POST', body: JSON.stringify(payload) }),
  applyRules: (onlyUncategorized = false) =>
    request(`/rules/apply?only_uncategorized=${onlyUncategorized}`, { method: 'POST' }),
  consolidateBillRules: () =>
    request('/rules/consolidate-bills', { method: 'POST' }),

  getReports: (params = {}) => request(buildQueryPath('/reports', params)),
  getCachedReports: (params = {}) => getCachedPath(buildQueryPath('/reports', params)),

  getAccounts: () => request('/accounts'),
  createAccount: (payload) =>
    request('/accounts', { method: 'POST', body: JSON.stringify(payload) }),
  bulkCreateAccounts: (payload) =>
    request('/accounts/bulk-create', { method: 'POST', body: JSON.stringify(payload) }),
  updateAccount: (id, payload) =>
    request(`/accounts/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  reorderAccounts: (orderedIds) =>
    request('/accounts/reorder', { method: 'POST', body: JSON.stringify({ ordered_ids: orderedIds }) }),
  saveAccountGroupOrder: (groupOrder) =>
    request('/accounts/group-order', { method: 'POST', body: JSON.stringify({ group_order: groupOrder }) }),
  attachPlaidToManualAccount: (manualAccountId, payload) =>
    request(`/accounts/${manualAccountId}/attach-plaid`, { method: 'POST', body: JSON.stringify(payload) }),
  closeAccount: (id, payload = {}) =>
    request(`/accounts/${id}/close`, { method: 'POST', body: JSON.stringify(payload) }),
  reopenAccount: (id) =>
    request(`/accounts/${id}/reopen`, { method: 'POST' }),
  deleteAccount: (id) =>
    request(`/accounts/${id}`, { method: 'DELETE' }),
  clearAccountTombstones: (id) =>
    request(`/accounts/${id}/clear-deleted-tombstones`, { method: 'POST' }),
  submitBalanceCheckin: (payload) =>
    request('/balances/checkin', { method: 'POST', body: JSON.stringify(payload) }),
  getBalanceHistory: (params = {}) => request(buildQueryPath('/balances/history', params)),
  getCachedBalanceHistory: (params = {}) => getCachedPath(buildQueryPath('/balances/history', params)),
  getTickerReturns: (tickers = []) =>
    request(`/investments/ticker-returns?tickers=${encodeURIComponent((tickers || []).join(','))}`),
  deleteBalanceSnapshot: (balanceId) =>
    request(`/balances/${balanceId}`, { method: 'DELETE' }),

  getInstitutions: () => request('/institutions'),
  getCachedInstitutions: () => getCachedPath('/institutions'),
  savePlaidSettings: (payload) =>
    request('/settings/plaid', { method: 'PUT', body: JSON.stringify(payload) }),
  createPlaidLinkToken: (payload) =>
    request('/plaid/link-token', { method: 'POST', body: JSON.stringify(payload) }),
  exchangePlaidToken: (payload) =>
    request('/plaid/exchange', { method: 'POST', body: JSON.stringify(payload) }),
  simulatePlaid: (payload) =>
    request('/plaid/simulate', { method: 'POST', body: JSON.stringify(payload) }),
  disconnectInstitution: (id) =>
    request(`/institutions/${id}/disconnect`, { method: 'POST' }),
  refreshInstitutionLogos: (force = false) =>
    request(`/institutions/refresh-logos?force=${force ? 'true' : 'false'}`, { method: 'POST' }),
  completeReauthSync: (instId) =>
    request(`/institutions/${instId}/mark-reauth-complete`, { method: 'POST' }),
  runSync: (payload = {}) =>
    request('/sync/run', { method: 'POST', body: JSON.stringify(payload) }),

  getCsvPresets: () => request('/csv/presets'),
  detectCsvAccounts: (formData) =>
    request('/csv/detect-accounts', { method: 'POST', body: formData }),
  previewCsv: (formData) =>
    request('/csv/preview', { method: 'POST', body: formData }),
  commitCsv: (formData) =>
    request('/csv/commit', { method: 'POST', body: formData }),
  previewBalancesCsv: (formData) =>
    request('/csv/balances/preview', { method: 'POST', body: formData }),
  importBalancesCsv: (formData) =>
    request('/csv/balances', { method: 'POST', body: formData }),

  getGoogleDriveStatus: () => request('/gdrive/status'),
  getCachedGoogleDriveStatus: () => getCachedPath('/gdrive/status'),
  saveGoogleDriveSettings: (payload) =>
    request('/gdrive/settings', { method: 'PUT', body: JSON.stringify(payload) }),
  connectGoogleDrive: () =>
    request('/gdrive/connect', { method: 'POST' }),
  disconnectGoogleDrive: () =>
    request('/gdrive/disconnect', { method: 'POST' }),
  runGoogleDriveBackup: () =>
    request('/gdrive/backup', { method: 'POST' }),
  listGoogleDriveBackups: () => request('/gdrive/backups'),
  restoreGoogleDriveBackup: (payload) =>
    request('/gdrive/restore', { method: 'POST', body: JSON.stringify(payload) }),
  restoreLocalBackup: (formData) =>
    request('/backup/restore', { method: 'POST', body: formData }),

  getZillowSettings: () => request('/zillow/settings'),
  getCachedZillowSettings: () => getCachedPath('/zillow/settings'),
  saveZillowSettings: (payload) =>
    request('/zillow/settings', { method: 'PUT', body: JSON.stringify(payload) }),
  createZillowProperty: (payload) =>
    request('/zillow/properties', { method: 'POST', body: JSON.stringify(payload) }),
  refreshZillowAccount: (accountId) =>
    request(`/accounts/${accountId}/zillow-refresh`, { method: 'POST' }),

  getMcpStatus: () => request('/mcp/status'),
  getCachedMcpStatus: () => getCachedPath('/mcp/status'),
  saveMcpSettings: (payload) =>
    request('/mcp/settings', { method: 'PUT', body: JSON.stringify(payload) }),
  rotateMcpCredentials: (payload = {}) =>
    request('/mcp/rotate-credentials', { method: 'POST', body: JSON.stringify(payload) }),
  revokeMcpTokens: (payload = {}) =>
    request('/mcp/revoke', { method: 'POST', body: JSON.stringify(payload) }),

  prefetchBackground: async (month, accounts = []) => {
    const startEpoch = _cacheEpoch;
    const phase1Tasks = [
      () => api.getTransactions({ include_hidden: false, limit: 500 }),
      () => api.findDuplicates({}),
      () => api.getReports({ start_month: month, end_month: month, spending_filter: 'all' }),
      () => api.getInstitutions(),
      () => api.getRules(),
      () => api.getMerchants(),
      () => api.getBalanceHistory({ group: 'investments' }),
      () => api.getBalanceHistory({ group: 'zillow' }),
      () => api.getBillSuggestions(),
      () => api.getGoogleDriveStatus(),
      () => api.getZillowSettings(),
      () => api.getMcpStatus(),
    ];
    await Promise.allSettled(phase1Tasks.map((fn) => fn().catch(() => null)));
    if (_cacheEpoch !== startEpoch || !Array.isArray(accounts) || accounts.length === 0) return;

    const openVisible = accounts.filter((a) => !a.is_closed && !a.is_hidden);
    const phase2Tasks = [];
    for (const a of openVisible) {
      if (Number(a.tx_count || 0) > 0) {
        phase2Tasks.push(() => api.getTransactions({ account_id: a.id, include_hidden: false, limit: 500 }));
      }
      if (
        Number(a.tx_count || 0) === 0 ||
        a.account_type === 'investment' ||
        a.account_type === 'asset' ||
        Boolean((a.zillow_zpid || '').trim())
      ) {
        phase2Tasks.push(() => api.getBalanceHistory({ account_id: a.id }));
      }
    }
    for (let i = 0; i < phase2Tasks.length; i += 3) {
      if (_cacheEpoch !== startEpoch) break;
      const batch = phase2Tasks.slice(i, i + 3);
      await Promise.allSettled(batch.map((fn) => fn().catch(() => null)));
    }
  },
};

export function formatMoney(value, { signed = false, decimals = 2 } = {}) {
  const num = Number(value || 0);
  const absFormatted = Math.abs(num).toLocaleString('en-US', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  if (num < 0) return `-$${absFormatted}`;
  if (signed && num > 0) return `+$${absFormatted}`;
  return `$${absFormatted}`;
}

export function formatMonthLabel(monthStr) {
  if (!monthStr || !monthStr.includes('-')) return monthStr || '';
  const [y, m] = monthStr.split('-').map(Number);
  const d = new Date(y, m - 1, 1);
  return d.toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
}

export function formatMonthShort(monthStr) {
  if (!monthStr || !monthStr.includes('-')) return monthStr || '';
  const [y, m] = monthStr.split('-').map(Number);
  const d = new Date(y, m - 1, 1);
  return d.toLocaleDateString('en-US', { month: 'short', year: 'numeric' });
}

export function shiftMonth(monthStr, delta) {
  const [y, m] = monthStr.split('-').map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  const ny = d.getFullYear();
  const nm = String(d.getMonth() + 1).padStart(2, '0');
  return `${ny}-${nm}`;
}
