import { useEffect, useState } from 'react';
import { api, formatMoney } from '../api';
import SwipeableTxRow from '../components/SwipeableTxRow';
import TransactionInspector from '../components/TransactionInspector';

function formatDayHeader(isoDate) {
  const [y, m, d] = isoDate.split('-').map(Number);
  return new Date(y, m - 1, d).toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });
}

export default function TransactionsView({
  month,
  accounts = [],
  categoriesTree,
  bills = [],
  initialFilter = {},
  onDataChanged,
  onNavigate,
  notify,
}) {
  const [scopeAllMonths, setScopeAllMonths] = useState(Boolean(initialFilter.review_status));
  const [startDate, setStartDate] = useState(initialFilter.start_date || '');
  const [endDate, setEndDate] = useState(initialFilter.end_date || '');
  const [search, setSearch] = useState(initialFilter.search || '');
  const [accountId, setAccountId] = useState(initialFilter.account_id || '');
  const [categoryId, setCategoryId] = useState(initialFilter.category_id || '');
  const [bucket, setBucket] = useState(initialFilter.bucket || '');
  const [reviewStatus, setReviewStatus] = useState(initialFilter.review_status || '');
  const [includeHidden, setIncludeHidden] = useState(false);

  const [txData, setTxData] = useState({ total_count: 0, needs_review_count: 0, net_sum: 0, transactions: [] });
  const [loading, setLoading] = useState(false);

  // Multi-select Bulk Actions
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState([]);
  const [bulkCatId, setBulkCatId] = useState('');
  const [selectingAll, setSelectingAll] = useState(false);

  // Duplicates Finder Modal
  const [dupCount, setDupCount] = useState(0);
  const [showDupModal, setShowDupModal] = useState(false);
  const [dupPairs, setDupPairs] = useState([]);
  const [dupLoading, setDupLoading] = useState(false);
  const [mergingDups, setMergingDups] = useState(false);

  // Slide-Up / Modal Inspector
  const [inspectorState, setInspectorState] = useState(null);

  // Manual Add Transaction Drawer
  const [showAddTx, setShowAddTx] = useState(false);
  const [newTx, setNewTx] = useState(() => ({
    account_id: '',
    tx_date: new Date().toISOString().slice(0, 10),
    merchant_raw: '',
    amount: '',
    type: 'expense',
    category_id: '',
    is_bill: 0,
    tags: '',
    notes: '',
  }));

  const hasDateRange = Boolean(startDate || endDate);

  function buildFilterParams(extra = {}) {
    return {
      month: hasDateRange || scopeAllMonths ? '' : month,
      start_date: startDate || '',
      end_date: endDate || '',
      search,
      account_id: accountId,
      category_id: categoryId,
      bucket,
      review_status: reviewStatus,
      include_hidden: includeHidden,
      limit: 500,
      ...extra,
    };
  }

  function loadTransactions() {
    setLoading(true);
    return api
      .getTransactions(buildFilterParams())
      .then((res) => setTxData(res))
      .catch((err) => notify(err.message))
      .finally(() => setLoading(false));
  }

  function refreshDuplicateCount() {
    return api
      .findDuplicates({ account_id: accountId })
      .then((res) => {
        setDupCount(res.count || 0);
        if (showDupModal) setDupPairs(res.pairs || []);
      })
      .catch(() => {});
  }

  useEffect(() => {
    let active = true;
    const usingRange = Boolean(startDate || endDate);
    api
      .getTransactions({
        month: usingRange || scopeAllMonths ? '' : month,
        start_date: startDate || '',
        end_date: endDate || '',
        search,
        account_id: accountId,
        category_id: categoryId,
        bucket,
        review_status: reviewStatus,
        include_hidden: includeHidden,
        limit: 500,
      })
      .then((res) => {
        if (active) setTxData(res);
      })
      .catch((err) => {
        if (active) notify(err.message);
      });
    return () => {
      active = false;
    };
  }, [month, scopeAllMonths, startDate, endDate, search, accountId, categoryId, bucket, reviewStatus, includeHidden, notify]);

  useEffect(() => {
    let active = true;
    api
      .findDuplicates({ account_id: accountId })
      .then((res) => {
        if (active) setDupCount(res.count || 0);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [accountId, txData.total_count]);

  async function openDuplicatesModal() {
    setShowDupModal(true);
    setDupLoading(true);
    try {
      const res = await api.findDuplicates({ account_id: accountId });
      setDupPairs(res.pairs || []);
      setDupCount(res.count || 0);
    } catch (err) {
      notify(err.message);
    } finally {
      setDupLoading(false);
    }
  }

  async function handleMergePair(pair) {
    setMergingDups(true);
    try {
      const res = await api.mergeDuplicatePair({
        keep_id: pair.keep.id,
        remove_id: pair.remove.id,
        mode: 'smart',
      });
      if (res.merged) {
        notify('Merged duplicate & remembered ID alias');
        const next = await api.findDuplicates({ account_id: accountId });
        setDupPairs(next.pairs || []);
        setDupCount(next.count || 0);
        await loadTransactions();
        if (onDataChanged) onDataChanged();
      }
    } catch (err) {
      notify(err.message);
    } finally {
      setMergingDups(false);
    }
  }

  async function handleMergeAllDuplicates() {
    if (!dupPairs.length) return;
    if (
      !window.confirm(
        `Merge all ${dupPairs.length} duplicate pair(s)? Sol keeps your Plaid bank links, copies CSV/Monarch categories & notes onto them, and remembers aliases so they won't duplicate again.`
      )
    ) {
      return;
    }
    setMergingDups(true);
    try {
      const res = await api.mergeAllDuplicates({
        account_id: accountId ? Number(accountId) : null,
        mode: 'smart',
      });
      notify(`Merged ${res.merged} duplicate pair(s) cleanly`);
      setDupPairs([]);
      setDupCount(0);
      setShowDupModal(false);
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setMergingDups(false);
    }
  }

  async function handleToggleSelectAll() {
    if (selectMode && selectedIds.length > 0 && selectedIds.length >= txData.total_count) {
      setSelectedIds([]);
      return;
    }
    setSelectMode(true);
    if (txData.total_count <= txData.transactions.length) {
      setSelectedIds(txData.transactions.map((t) => t.id));
      return;
    }
    setSelectingAll(true);
    try {
      const res = await api.getTransactions(buildFilterParams({ include_ids: true, limit: 1 }));
      setSelectedIds(res.matching_ids || txData.transactions.map((t) => t.id));
    } catch (err) {
      notify(err.message);
      setSelectedIds(txData.transactions.map((t) => t.id));
    } finally {
      setSelectingAll(false);
    }
  }

  async function handleToggleReviewed(tx) {
    try {
      await api.updateTransaction(tx.id, { is_reviewed: tx.is_reviewed ? 0 : 1 });
      notify(tx.is_reviewed ? 'Marked Needs Review' : '✓ Reviewed');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleQuickHideBudget(tx) {
    try {
      const next = tx.exclude_from_budget ? 0 : 1;
      await api.updateTransaction(tx.id, { exclude_from_budget: next });
      notify(next ? 'Hidden from Spending Plan / Budget' : 'Restored to Budget');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleReviewAll() {
    try {
      const res = await api.reviewAllTransactions(scopeAllMonths || hasDateRange ? '' : month);
      notify(`✓ Marked ${res.reviewed} transaction(s) reviewed`);
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleAutoMatchTransfers() {
    try {
      const res = await api.autoLinkTransfers();
      notify(
        res.linked_pairs > 0
          ? `⇄ Linked ${res.linked_pairs} cross-account transfer pair(s)`
          : 'All eligible transfer pairs are already linked'
      );
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleBulkAction(action, extra = {}) {
    if (selectedIds.length === 0) return;
    if (
      action === 'delete' &&
      !window.confirm(
        `Delete ${selectedIds.length} selected transaction(s)? Any Plaid-synced transactions deleted here will be remembered so Plaid won't re-import them.`
      )
    ) {
      return;
    }
    try {
      const res = await api.bulkUpdateTransactions({
        tx_ids: selectedIds,
        action,
        ...extra,
      });
      setSelectedIds([]);
      const tombNote =
        action === 'delete' && res.plaid_tombstones_recorded > 0
          ? ` · ${res.plaid_tombstones_recorded} Plaid ID(s) blocked from re-import`
          : '';
      notify(
        action === 'delete'
          ? `Deleted ${res.updated} transaction(s)${tombNote}`
          : `Updated ${res.updated} transaction(s)`
      );
      await loadTransactions();
      await refreshDuplicateCount();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleAddTx(e) {
    e.preventDefault();
    const targetAcct = newTx.account_id || accounts[0]?.id;
    if (!targetAcct) {
      notify('Create an account first before adding a transaction.');
      return;
    }
    const rawNum = Math.abs(parseFloat(newTx.amount || '0'));
    const signedAmount = newTx.type === 'income' ? rawNum : -rawNum;

    try {
      await api.createTransaction({
        account_id: Number(targetAcct),
        tx_date: newTx.tx_date,
        amount: signedAmount,
        merchant_raw: newTx.merchant_raw.trim(),
        category_id: newTx.category_id ? Number(newTx.category_id) : null,
        is_bill: Number(newTx.is_bill),
        tags: newTx.tags,
        notes: newTx.notes,
      });
      setShowAddTx(false);
      setNewTx({ ...newTx, merchant_raw: '', amount: '', tags: '', notes: '' });
      notify('Transaction added (auto-cleaned & categorized)');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  function toggleSelectId(id) {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  const groups = categoriesTree?.groups || [];

  const byDate = {};
  txData.transactions.forEach((tx) => {
    if (!byDate[tx.tx_date]) byDate[tx.tx_date] = [];
    byDate[tx.tx_date].push(tx);
  });
  const sortedDates = Object.keys(byDate).sort((a, b) => b.localeCompare(a));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Search, Review Queue & Bulk Toolbar */}
      <section className="panel">
        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              id="tx-search-input"
              type="search"
              className="input"
              style={{ flex: '1 1 230px' }}
              placeholder="Search merchants, raw descriptions, categories, #tags, or notes…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />

            <select
              aria-label="Filter by account"
              className="select"
              value={accountId}
              onChange={(e) => setAccountId(e.target.value)}
            >
              <option value="">All Accounts</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>

            <select
              aria-label="Filter by category"
              className="select"
              value={categoryId}
              onChange={(e) => setCategoryId(e.target.value)}
            >
              <option value="">All Categories</option>
              {groups.map((g) => (
                <optgroup key={g.id} label={g.name}>
                  {g.subcategories.map((sc) => (
                    <option key={sc.id} value={sc.id}>{sc.name}</option>
                  ))}
                </optgroup>
              ))}
            </select>

            <button
              type="button"
              className={`btn btn-sm ${selectMode && selectedIds.length > 0 && selectedIds.length >= txData.total_count ? 'btn-primary' : ''}`}
              disabled={txData.total_count === 0 || selectingAll}
              onClick={handleToggleSelectAll}
              title="Select all matching transactions across the current filter/date range"
            >
              {selectingAll
                ? 'Selecting…'
                : selectMode && selectedIds.length > 0 && selectedIds.length >= txData.total_count
                  ? `☑ Deselect All (${selectedIds.length})`
                  : `☑ Select All (${txData.total_count})`}
            </button>

            <button
              type="button"
              className={`btn btn-sm ${selectMode ? 'btn-primary' : 'btn-subtle'}`}
              onClick={() => {
                setSelectMode((v) => !v);
                setSelectedIds([]);
              }}
            >
              {selectMode ? 'Done Selecting' : 'Bulk Edit'}
            </button>

            <button
              id="btn-add-manual-tx"
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => setShowAddTx((v) => !v)}
            >
              {showAddTx ? 'Close' : '+ Transaction'}
            </button>
          </div>

          {/* Date Range Picker Row */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              <label style={{ fontSize: 12, fontWeight: 700, color: 'var(--ink-secondary)' }} htmlFor="tx-date-from">
                📅 From
              </label>
              <input
                id="tx-date-from"
                type="date"
                className="input mono"
                style={{ padding: '5px 8px', fontSize: 12.5, width: 145 }}
                value={startDate}
                onChange={(e) => {
                  setStartDate(e.target.value);
                  setSelectedIds([]);
                }}
              />
              <label style={{ fontSize: 12, fontWeight: 700, color: 'var(--ink-secondary)' }} htmlFor="tx-date-to">
                To
              </label>
              <input
                id="tx-date-to"
                type="date"
                className="input mono"
                style={{ padding: '5px 8px', fontSize: 12.5, width: 145 }}
                value={endDate}
                onChange={(e) => {
                  setEndDate(e.target.value);
                  setSelectedIds([]);
                }}
              />
              {hasDateRange && (
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() => {
                    setStartDate('');
                    setEndDate('');
                    setSelectedIds([]);
                  }}
                >
                  ✕ Clear Dates
                </button>
              )}
            </div>

            <button
              type="button"
              className={`btn btn-sm ${dupCount > 0 ? 'btn-primary' : 'btn-subtle'}`}
              onClick={openDuplicatesModal}
              title="Find and merge duplicate transactions across Plaid, CSV, and manual entries"
            >
              🔍 {dupCount > 0 ? `Duplicates (${dupCount})` : 'Check Duplicates'}
            </button>
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <div className="segmented" style={{ overflowX: 'auto' }}>
                {[
                  ['', 'All'],
                  ['uncategorized', 'Uncategorized'],
                  ['bills', '★ Bills & Subs'],
                  ['flex', 'Flex'],
                  ['fixed', 'Fixed'],
                  ['income', 'Income'],
                  ['transfer', '⇄ Transfers'],
                ].map(([val, lbl]) => (
                  <button
                    key={val || 'all'}
                    type="button"
                    className={bucket === val ? 'active' : ''}
                    onClick={() => setBucket(val)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              <button
                type="button"
                className={`btn btn-sm ${reviewStatus === 'needs_review' ? 'btn-primary' : 'btn-subtle'}`}
                onClick={() => setReviewStatus((s) => (s === 'needs_review' ? '' : 'needs_review'))}
              >
                ● Needs Review ({txData.needs_review_count})
              </button>

              {txData.needs_review_count > 0 && (
                <button type="button" className="btn btn-subtle btn-sm" onClick={handleReviewAll}>
                  ✓ Review All
                </button>
              )}

              <button type="button" className="btn btn-subtle btn-sm" onClick={handleAutoMatchTransfers}>
                ⇄ Match Transfers
              </button>
            </div>

            <div style={{ display: 'flex', gap: 14, alignItems: 'center', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
              {!hasDateRange && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={scopeAllMonths}
                    onChange={(e) => setScopeAllMonths(e.target.checked)}
                  />
                  All months
                </label>
              )}
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={includeHidden}
                  onChange={(e) => setIncludeHidden(e.target.checked)}
                />
                Hidden
              </label>
              <span>
                <strong>{txData.total_count}</strong> · Net{' '}
                <strong className={`num ${txData.net_sum >= 0 ? 'amt-positive' : ''}`}>
                  {formatMoney(txData.net_sum, { signed: true })}
                </strong>
                {loading ? ' …' : ''}
              </span>
            </div>
          </div>

          {/* Multi-Select Bulk Action Bar */}
          {selectMode && (
            <div style={{ padding: '10px 14px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  disabled={selectingAll}
                  onClick={handleToggleSelectAll}
                >
                  {selectedIds.length > 0 && selectedIds.length >= txData.total_count
                    ? 'Deselect All'
                    : `Select All (${txData.total_count})`}
                </button>
                <span style={{ fontSize: 12.5, fontWeight: 700 }}>{selectedIds.length} selected</span>
              </div>

              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                <select
                  className="select"
                  style={{ padding: '4px 8px', fontSize: 12 }}
                  value={bulkCatId}
                  onChange={(e) => setBulkCatId(e.target.value)}
                >
                  <option value="">Bulk Category…</option>
                  {groups.map((g) => (
                    <optgroup key={g.id} label={g.name}>
                      {g.subcategories.map((sc) => (
                        <option key={sc.id} value={sc.id}>{sc.name}</option>
                      ))}
                    </optgroup>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!bulkCatId || selectedIds.length === 0}
                  onClick={() => handleBulkAction('categorize', { category_id: Number(bulkCatId) })}
                >
                  Apply Cat
                </button>
                <button type="button" className="btn btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('review')}>
                  ✓ Review
                </button>
                <button type="button" className="btn btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('hide_budget')}>
                  Hide Budget
                </button>
                <button type="button" className="btn btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('hide_reports')}>
                  Hide Reports
                </button>
                <button type="button" className="btn btn-danger btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('delete')}>
                  Delete
                </button>
              </div>
            </div>
          )}
        </div>

        {showAddTx && (
          <form
            onSubmit={handleAddTx}
            style={{ padding: 18, background: 'var(--bg-canvas)', borderTop: '1px solid var(--border-hairline)' }}
          >
            <div className="form-grid">
              <div className="field">
                <label>Date</label>
                <input
                  type="date"
                  className="input mono"
                  value={newTx.tx_date}
                  onChange={(e) => setNewTx({ ...newTx, tx_date: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Account</label>
                <select
                  className="select"
                  value={newTx.account_id || accounts[0]?.id || ''}
                  onChange={(e) => setNewTx({ ...newTx, account_id: e.target.value })}
                >
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Merchant (Raw or Clean)</label>
                <input
                  className="input"
                  placeholder="e.g. SQ *VERVE COFFEE 0029"
                  value={newTx.merchant_raw}
                  onChange={(e) => setNewTx({ ...newTx, merchant_raw: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Type &amp; Amount ($)</label>
                <div style={{ display: 'flex', gap: 6 }}>
                  <select
                    className="select"
                    value={newTx.type}
                    onChange={(e) => setNewTx({ ...newTx, type: e.target.value })}
                  >
                    <option value="expense">Expense (-)</option>
                    <option value="income">Income (+)</option>
                  </select>
                  <input
                    type="number"
                    step="0.01"
                    className="input num"
                    style={{ width: '100%' }}
                    placeholder="42.50"
                    value={newTx.amount}
                    onChange={(e) => setNewTx({ ...newTx, amount: e.target.value })}
                    required
                  />
                </div>
              </div>
              <div className="field">
                <label>Category (Blank = Smart Auto-Guess!)</label>
                <select
                  className="select"
                  value={newTx.category_id}
                  onChange={(e) => setNewTx({ ...newTx, category_id: e.target.value })}
                >
                  <option value="">✨ Smart Auto-Categorize…</option>
                  {groups.map((g) => (
                    <optgroup key={g.id} label={g.name}>
                      {g.subcategories.map((sc) => (
                        <option key={sc.id} value={sc.id}>{sc.name}</option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Tags</label>
                <input
                  className="input"
                  placeholder="vacation, date-night"
                  value={newTx.tags}
                  onChange={(e) => setNewTx({ ...newTx, tags: e.target.value })}
                />
              </div>
            </div>
            <div style={{ marginTop: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={Boolean(newTx.is_bill)}
                  onChange={(e) => setNewTx({ ...newTx, is_bill: e.target.checked ? 1 : 0 })}
                />
                ★ Count in Top Bills &amp; Subscriptions
              </label>
              <button type="submit" className="btn btn-primary">Add Transaction</button>
            </div>
          </form>
        )}
      </section>

      {/* Swipeable Date-Grouped Feed */}
      <section className="panel">
        <div style={{ padding: '8px 18px', fontSize: 12, color: 'var(--ink-muted)', borderBottom: '1px solid var(--border-hairline)', display: 'flex', justifyContent: 'space-between' }}>
          <span>Tip: On touch screens, swipe right to ✓ Review · swipe left to 🏷️ Categorize, ✂️ Split, or 🙈 Hide</span>
          <span>Tap any row to open full Inspector</span>
        </div>

        {sortedDates.length === 0 ? (
          <div className="panel-body" style={{ textAlign: 'center', padding: 36, color: 'var(--ink-muted)' }}>
            No matching transactions found.
          </div>
        ) : (
          sortedDates.map((dt) => {
            const list = byDate[dt];
            const dayNet = list.reduce((s, t) => s + Number(t.amount || 0), 0);
            return (
              <div key={dt}>
                <div className="date-group-header">
                  <span>{formatDayHeader(dt)}</span>
                  <span className="num">{formatMoney(dayNet, { signed: dayNet > 0 })}</span>
                </div>
                {list.map((tx) => (
                  <SwipeableTxRow
                    key={tx.id}
                    tx={tx}
                    selectable={selectMode}
                    selected={selectedIds.includes(tx.id)}
                    onToggleSelect={toggleSelectId}
                    onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                    onToggleReviewed={handleToggleReviewed}
                    onQuickHideBudget={handleQuickHideBudget}
                  />
                ))}
              </div>
            );
          })
        )}
      </section>

      {showDupModal && (
        <div className="modal-backdrop" onClick={() => setShowDupModal(false)}>
          <div className="modal-card" style={{ maxWidth: 760 }} onClick={(e) => e.stopPropagation()}>
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Find &amp; Merge Duplicates</h2>
                <p className="panel-subtitle">
                  Matches same-account transactions with identical amounts within ±4 days across Plaid, CSV, and manual entries. Merging keeps your Plaid link, brings over CSV categories/notes, and remembers aliases so they never re-duplicate.
                </p>
              </div>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowDupModal(false)}>✕</button>
            </div>
            <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12, maxHeight: '65vh', overflowY: 'auto' }}>
              {dupLoading ? (
                <div style={{ textAlign: 'center', padding: 24, color: 'var(--ink-muted)' }}>Scanning for duplicates…</div>
              ) : dupPairs.length === 0 ? (
                <div style={{ textAlign: 'center', padding: 28, color: 'var(--ink-secondary)' }}>
                  <div style={{ fontSize: 28, marginBottom: 6 }}>✅</div>
                  <strong>No duplicates found!</strong>
                  <div style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                    All transactions look unique across your accounts.
                  </div>
                </div>
              ) : (
                <>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                    <span style={{ fontSize: 13, fontWeight: 700 }}>
                      Found {dupPairs.length} duplicate pair{dupPairs.length === 1 ? '' : 's'}
                    </span>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={mergingDups}
                      onClick={handleMergeAllDuplicates}
                    >
                      {mergingDups ? 'Merging…' : `Merge All (${dupPairs.length})`}
                    </button>
                  </div>

                  {dupPairs.map((pair) => (
                    <div
                      key={`${pair.keep.id}-${pair.remove.id}`}
                      style={{
                        border: '1px solid var(--border-hairline)',
                        borderRadius: 12,
                        padding: 12,
                        background: 'var(--bg-canvas)',
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: 12,
                        flexWrap: 'wrap',
                      }}
                    >
                      <div style={{ flex: '1 1 360px', display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12.5 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                          <span className="badge badge-fixed">Keep · {pair.keep.source}</span>
                          <span className="mono">{pair.keep.tx_date}</span>
                          <strong>{pair.keep.merchant_clean || pair.keep.merchant_raw}</strong>
                          <span className="num" style={{ fontWeight: 700 }}>{formatMoney(pair.keep.amount, { signed: true })}</span>
                          {pair.keep.category_name && <span className="badge badge-flex">{pair.keep.category_name}</span>}
                        </div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', color: 'var(--ink-secondary)' }}>
                          <span className="badge">Merge &amp; Remove · {pair.remove.source}</span>
                          <span className="mono">{pair.remove.tx_date}</span>
                          <span>{pair.remove.merchant_clean || pair.remove.merchant_raw}</span>
                          {pair.remove.category_name && <span className="badge badge-flex">{pair.remove.category_name}</span>}
                          <span style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                            {pair.keep.account_name} · {pair.day_diff === 0 ? 'same day' : `${pair.day_diff}d apart`}
                          </span>
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={mergingDups}
                        onClick={() => handleMergePair(pair)}
                      >
                        Merge
                      </button>
                    </div>
                  ))}
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {inspectorState && (
        <TransactionInspector
          tx={inspectorState.tx}
          initialMode={inspectorState.mode}
          accounts={accounts}
          categoriesTree={categoriesTree}
          bills={bills}
          onClose={() => setInspectorState(null)}
          onSaved={async () => {
            await loadTransactions();
            if (onDataChanged) onDataChanged();
          }}
          onFilterReportsByMerchant={(mName) => onNavigate && onNavigate('reports', { search: mName })}
          notify={notify}
        />
      )}
    </div>
  );
}
