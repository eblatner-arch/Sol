import { useEffect, useRef, useState } from 'react';
import { api, formatMoney } from '../api';

const INITIAL_VISIBLE_POSTED = 50;
const VISIBLE_POSTED_STEP = 50;
import AccountPicker from '../components/AccountPicker';
import CategoryPicker, { CategoryPickerSheet } from '../components/CategoryPicker';
import { useConfirm } from '../components/ConfirmDialog';
import SheetModal from '../components/SheetModal';
import SwipeableTxRow from '../components/SwipeableTxRow';
import TransactionInspector from '../components/TransactionInspector';

function formatDayHeader(isoDate) {
  if (!isoDate) return '';
  const dt = new Date(`${isoDate}T12:00:00`);
  return dt.toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  });
}

function formatShortRange(start, end) {
  const fmt = (d) => {
    if (!d) return '';
    const dt = new Date(`${d}T12:00:00`);
    return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  };
  if (start && end) return `${fmt(start)} – ${fmt(end)}`;
  if (start) return `From ${fmt(start)}`;
  if (end) return `Until ${fmt(end)}`;
  return 'Dates';
}

export default function TransactionsView({
  month,
  budget,
  accounts = [],
  categoriesTree,
  bills = [],
  initialFilter = {},
  onDataChanged,
  onNavigate,
  notify,
}) {
  const confirm = useConfirm();
  const [startDate, setStartDate] = useState(initialFilter.start_date || '');
  const [endDate, setEndDate] = useState(initialFilter.end_date || '');
  const [showDateStrip, setShowDateStrip] = useState(Boolean(initialFilter.start_date || initialFilter.end_date));
  const [search, setSearch] = useState(initialFilter.search || '');
  const [accountId, setAccountId] = useState(initialFilter.account_id || '');
  const [categoryId, setCategoryId] = useState(initialFilter.category_id || '');
  const [bucket, setBucket] = useState(initialFilter.bucket || '');
  const [reviewStatus, setReviewStatus] = useState(initialFilter.review_status || '');
  const [includeHidden, setIncludeHidden] = useState(false);

  const [initialCachedTx] = useState(() =>
    api.getCachedTransactions({
      month: '',
      start_date: initialFilter.start_date || '',
      end_date: initialFilter.end_date || '',
      search: initialFilter.search || '',
      account_id: initialFilter.account_id || '',
      category_id: initialFilter.category_id || '',
      bucket: initialFilter.bucket || '',
      review_status: initialFilter.review_status || '',
      include_hidden: false,
      limit: 500,
    })
  );
  const [txData, setTxData] = useState(
    () => initialCachedTx || { total_count: 0, needs_review_count: 0, net_sum: 0, transactions: [] }
  );
  const [hasLoaded, setHasLoaded] = useState(() => Boolean(initialCachedTx));
  const [loading, setLoading] = useState(false);
  const [pendingExpanded, setPendingExpanded] = useState(null);
  const filterKey = `${startDate}|${endDate}|${search}|${accountId}|${categoryId}|${bucket}|${reviewStatus}|${includeHidden}`;
  const [visibleState, setVisibleState] = useState({ key: filterKey, count: INITIAL_VISIBLE_POSTED });
  const visibleCount = visibleState.key === filterKey ? visibleState.count : INITIAL_VISIBLE_POSTED;
  const loadMoreRef = useRef(null);

  // Sheets & Modals
  const [showFilterSheet, setShowFilterSheet] = useState(false);
  const [showAddSheet, setShowAddSheet] = useState(false);

  // Multi-select Bulk Actions
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState([]);
  const [bulkCatId, setBulkCatId] = useState('');
  const [selectingAll, setSelectingAll] = useState(false);

  // Duplicates Finder Modal
  const [dupCount, setDupCount] = useState(
    () => api.getCachedDuplicates({ account_id: initialFilter.account_id || '' })?.count || 0
  );
  const [showDupModal, setShowDupModal] = useState(false);
  const [dupPairs, setDupPairs] = useState([]);
  const [dupLoading, setDupLoading] = useState(false);
  const [mergingDups, setMergingDups] = useState(false);

  // Slide-Up Inspector & Quick Categorize Sheet
  const [inspectorState, setInspectorState] = useState(null);
  const [quickCatTx, setQuickCatTx] = useState(null);
  const [ruleSuggestionPrompt, setRuleSuggestionPrompt] = useState(null);

  // Manual Add Transaction Draft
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
      month: '',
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

  const [liveTick, setLiveTick] = useState(0);

  useEffect(() => {
    function onLive() {
      setLiveTick((t) => t + 1);
    }
    window.addEventListener('sol:data-changed', onLive);
    return () => window.removeEventListener('sol:data-changed', onLive);
  }, []);

  useEffect(() => {
    let active = true;
    api
      .getTransactions({
        month: '',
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
        if (active) {
          setTxData(res);
          setHasLoaded(true);
        }
      })
      .catch((err) => {
        if (active) notify(err.message);
      })
      .finally(() => {
        if (active) setHasLoaded(true);
      });
    return () => {
      active = false;
    };
  }, [startDate, endDate, search, accountId, categoryId, bucket, reviewStatus, includeHidden, notify, liveTick]);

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
        notify('Merged duplicate');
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
    const ok = await confirm({
      title: `Merge ${dupPairs.length} Duplicate Pair${dupPairs.length === 1 ? '' : 's'}?`,
      message: "Sol keeps your Plaid links, copies CSV categories & notes onto them, and remembers aliases so they won't duplicate again.",
      confirmLabel: 'Merge All',
      danger: false,
    });
    if (!ok) return;
    setMergingDups(true);
    try {
      const res = await api.mergeAllDuplicates({
        account_id: accountId ? Number(accountId) : null,
        mode: 'smart',
      });
      notify(`Merged ${res.merged} duplicate pair(s)`);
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
      if (tx.is_split_group && tx.split_child_ids?.length) {
        await api.bulkUpdateTransactions({
          tx_ids: tx.split_child_ids,
          action: tx.is_reviewed ? 'unreview' : 'review',
        });
      } else {
        await api.updateTransaction(tx.id, { is_reviewed: tx.is_reviewed ? 0 : 1 });
      }
      notify(tx.is_reviewed ? 'Marked Needs Review' : 'Reviewed');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleQuickHideBudget(tx) {
    try {
      const next = tx.exclude_from_budget ? 0 : 1;
      if (tx.is_split_group && tx.split_child_ids?.length) {
        await api.bulkUpdateTransactions({
          tx_ids: tx.split_child_ids,
          action: next ? 'hide_budget' : 'unhide_budget',
        });
      } else {
        await api.updateTransaction(tx.id, { exclude_from_budget: next });
      }
      notify(next ? 'Hidden from Spending Plan' : 'Restored to Spending Plan');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleReviewAll() {
    try {
      const res = await api.reviewAllTransactions('');
      notify(`Marked ${res.reviewed} transaction(s) reviewed`);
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
          ? `Linked ${res.linked_pairs} transfer pair(s)`
          : 'All eligible transfer pairs are already linked'
      );
      setShowFilterSheet(false);
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleBulkAction(action, extra = {}) {
    if (selectedIds.length === 0) return;
    if (action === 'delete') {
      const ok = await confirm({
        title: `Delete ${selectedIds.length} Transaction${selectedIds.length === 1 ? '' : 's'}?`,
        message: "Any Plaid-synced transactions deleted here will be remembered so Plaid won't recreate them.",
        confirmLabel: `Delete (${selectedIds.length})`,
        danger: true,
      });
      if (!ok) return;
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
          ? ` (${res.plaid_tombstones_recorded} Plaid IDs blocked)`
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
      setShowAddSheet(false);
      setNewTx({ ...newTx, merchant_raw: '', amount: '', tags: '', notes: '' });
      notify('Transaction added');
      await loadTransactions();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  function toggleSelectId(id, txObj) {
    const targetIds =
      txObj?.is_split_group && txObj?.split_child_ids?.length
        ? txObj.split_child_ids
        : [id];
    setSelectedIds((prev) => {
      const prevSet = new Set(prev);
      const allSelected = targetIds.every((cid) => prevSet.has(cid));
      if (allSelected) {
        const removeSet = new Set(targetIds);
        return prev.filter((x) => !removeSet.has(x));
      }
      const next = [...prev];
      targetIds.forEach((cid) => {
        if (!prevSet.has(cid)) next.push(cid);
      });
      return next;
    });
  }

  function clearAllFilters() {
    setStartDate('');
    setEndDate('');
    setShowDateStrip(false);
    setAccountId('');
    setCategoryId('');
    setBucket('');
    setReviewStatus('');
    setIncludeHidden(false);
    setSelectedIds([]);
  }

  const activeFilterCount =
    (accountId ? 1 : 0) +
    (categoryId ? 1 : 0) +
    (bucket && bucket !== 'uncategorized' ? 1 : 0) +
    (hasDateRange ? 1 : 0) +
    (includeHidden ? 1 : 0);

  const selectedAccountName = accountId ? accounts.find((a) => String(a.id) === String(accountId))?.name : '';
  const selectedCategoryName = categoryId
    ? (categoriesTree?.categories || []).find((c) => String(c.id) === String(categoryId))?.name
    : '';

  // Collapse split child rows sharing the same split_parent_id into one combined display row
  const displayTxs = [];
  const splitGroupsByParent = new Map();
  (txData.transactions || []).forEach((tx) => {
    if (tx.split_parent_id != null) {
      const pid = tx.split_parent_id;
      let entry = splitGroupsByParent.get(pid);
      if (!entry) {
        entry = { children: [], index: displayTxs.length };
        splitGroupsByParent.set(pid, entry);
        displayTxs.push(null);
      }
      entry.children.push(tx);
    } else {
      displayTxs.push(tx);
    }
  });
  splitGroupsByParent.forEach((entry, pid) => {
    const children = entry.children;
    const first = children[0];
    displayTxs[entry.index] = {
      ...first,
      id: pid,
      split_parent_id: pid,
      is_split_group: true,
      split_children: children,
      split_child_ids: children.map((c) => c.id),
      amount: Number(children.reduce((s, c) => s + Number(c.amount || 0), 0).toFixed(2)),
      is_reviewed: children.every((c) => Boolean(c.is_reviewed)) ? 1 : 0,
      is_pending: children.some((c) => Boolean(c.is_pending)) ? 1 : 0,
      is_hidden: children.every((c) => Boolean(c.is_hidden)) ? 1 : 0,
      exclude_from_budget: children.every((c) => Boolean(c.exclude_from_budget)) ? 1 : 0,
      exclude_from_reports: children.every((c) => Boolean(c.exclude_from_reports)) ? 1 : 0,
    };
  });

  const pendingTxs = displayTxs
    .filter((tx) => Boolean(tx.is_pending))
    .sort(
      (a, b) =>
        (b.tx_date || '').localeCompare(a.tx_date || '') ||
        Number(b.id || 0) - Number(a.id || 0)
    );
  const postedTxs = displayTxs.filter((tx) => !tx.is_pending);
  const isPendingOpen = pendingExpanded !== null ? pendingExpanded : pendingTxs.length > 0;
  const pendingNet = pendingTxs.reduce((s, t) => s + Number(t.amount || 0), 0);

  const visiblePostedTxs = postedTxs.slice(0, visibleCount);
  const hasMorePosted = postedTxs.length > visibleCount;
  const remainingPosted = Math.max(0, postedTxs.length - visibleCount);

  useEffect(() => {
    if (!hasMorePosted) return undefined;
    const node = loadMoreRef.current;
    if (!node || typeof IntersectionObserver === 'undefined') return undefined;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setVisibleState((prev) => ({
            key: filterKey,
            count: (prev.key === filterKey ? prev.count : INITIAL_VISIBLE_POSTED) + VISIBLE_POSTED_STEP,
          }));
        }
      },
      { rootMargin: '400px 0px' }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [hasMorePosted, filterKey, visibleCount]);

  const byDate = {};
  visiblePostedTxs.forEach((tx) => {
    if (!byDate[tx.tx_date]) byDate[tx.tx_date] = [];
    byDate[tx.tx_date].push(tx);
  });
  const sortedDates = Object.keys(byDate).sort((a, b) => b.localeCompare(a));

  const selectedIdSet = new Set(selectedIds);
  const isRowSelected = (tx) =>
    tx.is_split_group && tx.split_child_ids?.length
      ? tx.split_child_ids.every((cid) => selectedIdSet.has(cid))
      : selectedIdSet.has(tx.id);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* Row 1: Calm Monarch-Style Search Bar + Compact Actions */}
      <div className="search-bar-row">
        <div className="search-pill-wrap">
          <span className="search-pill-icon">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-3.5-3.5" strokeLinecap="round" />
            </svg>
          </span>
          <input
            id="tx-search-input"
            type="search"
            className="search-pill-input"
            placeholder="Search merchants, notes, tags…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <button
          type="button"
          className={`btn btn-sm ${activeFilterCount > 0 ? 'btn-primary' : ''}`}
          style={{ borderRadius: 999, padding: '8px 13px' }}
          onClick={() => setShowFilterSheet(true)}
          aria-label="Filters"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
            <path d="M4 6h16M7 12h10M10 18h4" />
          </svg>
          <span>Filter{activeFilterCount > 0 ? ` (${activeFilterCount})` : ''}</span>
        </button>

        <button
          id="btn-add-manual-tx"
          type="button"
          className="btn btn-primary btn-sm"
          style={{ borderRadius: 999, width: 36, height: 36, padding: 0 }}
          onClick={() => setShowAddSheet(true)}
          title="Add transaction"
          aria-label="Add transaction"
        >
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
            <path d="M12 5v14M5 12h14" />
          </svg>
        </button>
      </div>

      {/* Row 2: Single Sleek Pill Rail */}
      <div className="pill-rail">
        <button
          type="button"
          className={`filter-pill ${!bucket && !reviewStatus ? 'active' : ''}`}
          onClick={() => {
            setBucket('');
            setReviewStatus('');
          }}
        >
          All
        </button>

        <button
          type="button"
          className={`filter-pill ${reviewStatus === 'needs_review' ? 'active' : txData.needs_review_count > 0 ? 'accent' : ''}`}
          onClick={() => setReviewStatus((s) => (s === 'needs_review' ? '' : 'needs_review'))}
        >
          Needs Review{txData.needs_review_count > 0 ? ` (${txData.needs_review_count})` : ''}
        </button>

        <button
          type="button"
          className={`filter-pill ${bucket === 'uncategorized' ? 'active' : ''}`}
          onClick={() => setBucket((b) => (b === 'uncategorized' ? '' : 'uncategorized'))}
        >
          Uncategorized
        </button>

        <button
          type="button"
          className={`filter-pill ${hasDateRange || showDateStrip ? 'active' : ''}`}
          onClick={() => setShowDateStrip((v) => !v)}
        >
          {formatShortRange(startDate, endDate)}
        </button>

        {dupCount > 0 && (
          <button
            type="button"
            className="filter-pill accent active"
            onClick={openDuplicatesModal}
          >
            Duplicates ({dupCount})
          </button>
        )}

        {selectedAccountName && (
          <button type="button" className="filter-pill active" onClick={() => setAccountId('')}>
            {selectedAccountName} ✕
          </button>
        )}

        {selectedCategoryName && (
          <button type="button" className="filter-pill active" onClick={() => setCategoryId('')}>
            {selectedCategoryName} ✕
          </button>
        )}
      </div>

      {/* Collapsible Compact Date Picker Strip */}
      {showDateStrip && (
        <div
          className="panel"
          style={{
            padding: '12px 14px',
            display: 'flex',
            alignItems: 'center',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: '1 1 130px' }}>
            <label htmlFor="tx-date-from" style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-muted)' }}>
              From
            </label>
            <input
              id="tx-date-from"
              type="date"
              className="input mono"
              style={{ flex: 1, padding: '6px 9px', fontSize: 13 }}
              value={startDate}
              onChange={(e) => {
                setStartDate(e.target.value);
                setSelectedIds([]);
              }}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: '1 1 130px' }}>
            <label htmlFor="tx-date-to" style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-muted)' }}>
              To
            </label>
            <input
              id="tx-date-to"
              type="date"
              className="input mono"
              style={{ flex: 1, padding: '6px 9px', fontSize: 13 }}
              value={endDate}
              onChange={(e) => {
                setEndDate(e.target.value);
                setSelectedIds([]);
              }}
            />
          </div>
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
              Clear
            </button>
          )}
        </div>
      )}

      {/* Quick 1-Tap Rule Prompt after manual categorization */}
      {ruleSuggestionPrompt && (
        <div
          className="panel"
          style={{
            padding: '10px 14px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
            flexWrap: 'wrap',
            borderColor: 'var(--accent-primary)',
          }}
        >
          <span style={{ fontSize: 12.5, color: 'var(--ink-primary)' }}>
            Always categorize <strong>{ruleSuggestionPrompt.merchant}</strong> as{' '}
            <strong>{ruleSuggestionPrompt.category_name}</strong>?
          </span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={async () => {
                try {
                  const res = await api.createRule({
                    priority: 50,
                    match_type: 'contains',
                    match_merchant_regex: ruleSuggestionPrompt.merchant,
                    set_category_id: ruleSuggestionPrompt.category_id,
                    apply_now: true,
                  });
                  notify(`Rule created · Updated ${res.applied?.updated || 0} transaction(s)`);
                  setRuleSuggestionPrompt(null);
                  await loadTransactions();
                  if (onDataChanged) onDataChanged();
                } catch (err) {
                  notify(err?.message || 'Failed to create rule', 'error');
                }
              }}
            >
              Create Rule
            </button>
            <button
              type="button"
              className="btn btn-subtle btn-sm"
              onClick={() => setRuleSuggestionPrompt(null)}
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* Quiet Summary + Select Controls Line */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, padding: '0 4px', fontSize: 12.5, color: 'var(--ink-secondary)' }}>
        <span>
          <strong style={{ color: 'var(--ink-primary)' }}>{txData.total_count}</strong>{' '}
          {txData.total_count === 1 ? 'transaction' : 'transactions'} · Net{' '}
          <strong className={`num ${txData.net_sum >= 0 ? 'amt-positive' : ''}`} style={{ color: txData.net_sum < 0 ? 'var(--ink-primary)' : undefined }}>
            {formatMoney(txData.net_sum, { signed: true })}
          </strong>
          {loading ? ' …' : ''}
        </span>

        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          {txData.needs_review_count > 0 && !selectMode && (
            <button type="button" className="btn btn-subtle btn-sm" onClick={handleReviewAll}>
              Review All
            </button>
          )}
          <button
            type="button"
            className={`btn btn-sm ${selectMode && selectedIds.length >= txData.total_count && txData.total_count > 0 ? 'btn-primary' : 'btn-subtle'}`}
            disabled={txData.total_count === 0 || selectingAll}
            onClick={handleToggleSelectAll}
          >
            {selectingAll
              ? 'Selecting…'
              : selectMode && selectedIds.length >= txData.total_count && txData.total_count > 0
                ? 'Deselect All'
                : 'Select All'}
          </button>
          <button
            type="button"
            className={`btn btn-sm ${selectMode ? 'btn-primary' : 'btn-subtle'}`}
            onClick={() => {
              setSelectMode((v) => !v);
              setSelectedIds([]);
            }}
          >
            {selectMode ? 'Done' : 'Select'}
          </button>
        </div>
      </div>

      {/* Multi-Select Bulk Action Bar */}
      {selectMode && (
        <div
          className="panel"
          style={{
            padding: '12px 14px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 10,
          }}
        >
          <span style={{ fontSize: 13, fontWeight: 700 }}>{selectedIds.length} selected</span>

          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            <CategoryPicker
              categoriesTree={categoriesTree}
              accounts={accounts}
              categoryId={bulkCatId}
              placeholder="Category…"
              allowTransferAccounts={false}
              showSuggestions={false}
              compact
              onChange={({ category_id }) => setBulkCatId(category_id)}
            />
            <button
              type="button"
              className="btn btn-sm"
              disabled={!bulkCatId || selectedIds.length === 0}
              onClick={() => handleBulkAction('categorize', { category_id: Number(bulkCatId) })}
            >
              Apply
            </button>
            <button type="button" className="btn btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('review')}>
              Review
            </button>
            <button type="button" className="btn btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('hide_budget')}>
              Hide Plan
            </button>
            <button type="button" className="btn btn-danger btn-sm" disabled={selectedIds.length === 0} onClick={() => handleBulkAction('delete')}>
              Delete
            </button>
          </div>
        </div>
      )}

      {/* Horizontal Scrolling Recurring Strip (filtered by selected account) */}
      {(() => {
        const allRec = budget?.bills_section?.all_recurring_tiles || budget?.bills_section?.all_recurring || [];
        const railItems = allRec
          .filter((item) => item.occurs_this_month || item.matched_tx_count > 0)
          .filter((item) => {
            if (!accountId) return true;
            return (
              String(item.account_id || '') === String(accountId) ||
              String(item.transfer_account_id || '') === String(accountId)
            );
          })
          .sort((a, b) => {
            const rank = (x) => (x.is_skipped ? 2 : x.is_paid ? 1 : 0);
            if (rank(a) !== rank(b)) return rank(a) - rank(b);
            const da = (a.occurrences_in_month || [])[0] || '9999-99-99';
            const db = (b.occurrences_in_month || [])[0] || '9999-99-99';
            return da.localeCompare(db);
          });

        if (railItems.length === 0) return null;

        const fmtShort = (iso) => {
          if (!iso) return '';
          const dt = new Date(`${iso.slice(0, 10)}T12:00:00`);
          return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
        };

        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '0 2px' }}>
              <span style={{ fontSize: 11.5, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--ink-muted)' }}>
                Recurring ({railItems.length})
              </span>
              {onNavigate && (
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  style={{ padding: '2px 8px', fontSize: 11.5 }}
                  onClick={() => onNavigate('recurring')}
                >
                  Calendar →
                </button>
              )}
            </div>
            <div className="recurring-rail" data-no-drawer-swipe="true">
              {railItems.map((item) => {
                const firstDate = (item.occurrences_in_month || [])[0];
                return (
                  <div
                    key={`rail-${item.tile_key || item.id}`}
                    role="button"
                    tabIndex={0}
                    className={`recurring-rail-card ${item.is_paid && !item.is_skipped ? 'is-paid' : ''} ${item.is_skipped ? 'is-skipped' : ''}`}
                    onClick={() => {
                      if (onNavigate) onNavigate('recurring');
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        if (onNavigate) onNavigate('recurring');
                      }
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                      <span
                        style={{
                          fontSize: 13,
                          fontWeight: 700,
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                          textDecoration: item.is_skipped ? 'line-through' : 'none',
                        }}
                      >
                        {item.name}
                      </span>
                      <span
                        style={{
                          fontSize: 10.5,
                          fontWeight: 700,
                          flexShrink: 0,
                          color: item.is_skipped
                            ? 'var(--ink-muted)'
                            : item.is_paid
                              ? 'var(--accent-income)'
                              : 'var(--accent-sol)',
                        }}
                      >
                        {item.is_skipped ? 'Skipped' : item.is_paid ? '✓ Paid' : firstDate ? fmtShort(firstDate) : 'Due'}
                      </span>
                    </div>

                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 6 }}>
                      <span
                        className="num"
                        style={{
                          fontSize: 14,
                          fontWeight: 750,
                          textDecoration: item.is_skipped ? 'line-through' : 'none',
                        }}
                      >
                        {formatMoney(item.is_paid && item.actual_paid > 0 ? item.actual_paid : (item.planned_amount || item.expected_amount))}
                      </span>
                      {!item.is_paid && (
                        <button
                          type="button"
                          className="btn btn-subtle btn-sm"
                          style={{ padding: '2px 7px', fontSize: 10.5 }}
                          onClick={async (e) => {
                            e.stopPropagation();
                            try {
                              await api.skipBillMonth(item.id, { month, skip: !item.is_skipped });
                              notify(item.is_skipped ? `Restored "${item.name}"` : `Skipped "${item.name}" for ${month}`);
                              if (onDataChanged) await onDataChanged();
                            } catch (err) {
                              notify(err?.message || 'Could not skip recurring');
                            }
                          }}
                        >
                          {item.is_skipped ? 'Unskip' : 'Skip'}
                        </button>
                      )}
                    </div>

                    {!accountId && (item.account_name || item.transfer_account_name) && (
                      <div
                        style={{
                          fontSize: 11,
                          color: 'var(--ink-muted)',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {item.transfer_account_name
                          ? `⇄ ${item.transfer_account_name}`
                          : item.account_name}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        );
      })()}

      {/* Clean Date-Grouped Feed with Collapsible Pending Section */}
      <section className="panel">
        {pendingTxs.length === 0 && sortedDates.length === 0 && !hasLoaded ? (
          <div className="panel-body" style={{ textAlign: 'center', padding: 40, color: 'var(--ink-muted)', fontSize: 13 }}>
            Loading transactions…
          </div>
        ) : pendingTxs.length === 0 && sortedDates.length === 0 ? (
          <div className="panel-body" style={{ textAlign: 'center', padding: 40, color: 'var(--ink-muted)' }}>
            <div style={{ fontWeight: 700, color: 'var(--ink-secondary)', marginBottom: 4 }}>No matching transactions</div>
            {activeFilterCount > 0 && (
              <button type="button" className="btn btn-subtle btn-sm" style={{ marginTop: 8 }} onClick={clearAllFilters}>
                Clear filters
              </button>
            )}
          </div>
        ) : (
          <>
            <div>
              <button
                type="button"
                className="date-group-header date-group-header-btn"
                aria-expanded={isPendingOpen}
                onClick={() => setPendingExpanded(!isPendingOpen)}
              >
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <span className={isPendingOpen ? 'date-group-chevron is-open' : 'date-group-chevron'}>
                    <svg aria-hidden="true" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M9 18l6-6-6-6" />
                    </svg>
                  </span>
                  <span>Pending ({pendingTxs.length})</span>
                </span>
                <span className="num">{formatMoney(pendingNet, { signed: pendingNet > 0 })}</span>
              </button>
              {isPendingOpen && (
                pendingTxs.length === 0 ? (
                  <div style={{ padding: '12px 18px', fontSize: 12.5, color: 'var(--ink-muted)', borderBottom: '1px solid var(--border-hairline)' }}>
                    No pending transactions
                  </div>
                ) : (
                  pendingTxs.map((tx) => (
                    <SwipeableTxRow
                      key={tx.is_split_group ? `split-${tx.split_parent_id}` : tx.id}
                      tx={tx}
                      showShortDate
                      selectable={selectMode}
                      selected={isRowSelected(tx)}
                      onToggleSelect={toggleSelectId}
                      onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                      onQuickCategorize={(t) => (t.is_split_group ? setInspectorState({ tx: t, mode: 'split' }) : setQuickCatTx(t))}
                      onToggleReviewed={handleToggleReviewed}
                      onQuickHideBudget={handleQuickHideBudget}
                    />
                  ))
                )
              )}
            </div>
            {sortedDates.map((dt) => {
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
                      key={tx.is_split_group ? `split-${tx.split_parent_id}` : tx.id}
                      tx={tx}
                      selectable={selectMode}
                      selected={isRowSelected(tx)}
                      onToggleSelect={toggleSelectId}
                      onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                      onQuickCategorize={(t) => (t.is_split_group ? setInspectorState({ tx: t, mode: 'split' }) : setQuickCatTx(t))}
                      onToggleReviewed={handleToggleReviewed}
                      onQuickHideBudget={handleQuickHideBudget}
                    />
                  ))}
                </div>
              );
            })}
            {hasMorePosted && (
              <div
                ref={loadMoreRef}
                style={{ padding: '14px 16px', textAlign: 'center', borderTop: '1px solid var(--border-hairline)' }}
              >
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() =>
                    setVisibleState((prev) => ({
                      key: filterKey,
                      count: (prev.key === filterKey ? prev.count : INITIAL_VISIBLE_POSTED) + VISIBLE_POSTED_STEP,
                    }))
                  }
                >
                  Show more ({remainingPosted} remaining)
                </button>
              </div>
            )}
          </>
        )}
      </section>

      {/* Filter & Tools Sheet (Swipe down to close) */}
      {showFilterSheet && (
        <SheetModal
          title="Filter Transactions"
          maxWidth={480}
          onClose={() => setShowFilterSheet(false)}
          headerRight={
            activeFilterCount > 0 && (
              <button type="button" className="btn btn-subtle btn-sm" onClick={clearAllFilters}>
                Reset
              </button>
            )
          }
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div className="form-grid-2">
              <div className="field">
                <label>From Date</label>
                <input
                  type="date"
                  className="input mono"
                  value={startDate}
                  onChange={(e) => {
                    setStartDate(e.target.value);
                    setSelectedIds([]);
                  }}
                />
              </div>
              <div className="field">
                <label>To Date</label>
                <input
                  type="date"
                  className="input mono"
                  value={endDate}
                  onChange={(e) => {
                    setEndDate(e.target.value);
                    setSelectedIds([]);
                  }}
                />
              </div>
            </div>

            <div className="form-grid">
              <div className="field">
                <label>Account</label>
                <AccountPicker
                  accounts={accounts}
                  value={accountId}
                  placeholder="All Accounts"
                  includeClosed
                  onChange={(val) => setAccountId(val)}
                />
              </div>
              <div className="field">
                <label>Category</label>
                <CategoryPicker
                  categoriesTree={categoriesTree}
                  accounts={accounts}
                  categoryId={categoryId}
                  placeholder="All Categories"
                  allowTransferAccounts={false}
                  showSuggestions={false}
                  onChange={({ category_id }) => setCategoryId(category_id)}
                />
              </div>
            </div>

            <div className="field">
              <label>Type</label>
              <div className="pill-rail">
                {[
                  ['', 'All'],
                  ['uncategorized', 'Uncategorized'],
                  ['bills', 'Recurring'],
                  ['income', 'Income'],
                  ['transfer', 'Transfers'],
                ].map(([val, lbl]) => (
                  <button
                    key={val || 'all'}
                    type="button"
                    className={`filter-pill ${bucket === val ? 'active' : ''}`}
                    onClick={() => setBucket(val)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap', fontSize: 13.5 }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                <input type="checkbox" checked={includeHidden} onChange={(e) => setIncludeHidden(e.target.checked)} />
                Include hidden
              </label>
            </div>

            <div style={{ borderTop: '1px solid var(--border-hairline)', paddingTop: 12, display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn-subtle btn-sm" onClick={handleAutoMatchTransfers}>
                  Match Transfers
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() => {
                    setShowFilterSheet(false);
                    openDuplicatesModal();
                  }}
                >
                  Check Duplicates{dupCount > 0 ? ` (${dupCount})` : ''}
                </button>
              </div>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => setShowFilterSheet(false)}>
                Done
              </button>
            </div>
          </div>
        </SheetModal>
      )}

      {/* Add Transaction Sheet (Swipe down to close) */}
      {showAddSheet && (
        <SheetModal title="New Transaction" maxWidth={500} onClose={() => setShowAddSheet(false)}>
          <form onSubmit={handleAddTx} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div className="form-grid">
              <div className="field">
                <label>Merchant</label>
                <input
                  className="input"
                  placeholder="e.g. Trader Joe's"
                  value={newTx.merchant_raw}
                  onChange={(e) => setNewTx({ ...newTx, merchant_raw: e.target.value })}
                  required
                  autoFocus
                />
              </div>
              <div className="field">
                <label>Amount ($)</label>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  placeholder="42.50"
                  value={newTx.amount}
                  onChange={(e) => setNewTx({ ...newTx, amount: e.target.value })}
                  required
                />
              </div>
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
                <label>Type</label>
                <select className="select" value={newTx.type} onChange={(e) => setNewTx({ ...newTx, type: e.target.value })}>
                  <option value="expense">Expense (-)</option>
                  <option value="income">Income (+)</option>
                </select>
              </div>
              <div className="field">
                <label>Account</label>
                <AccountPicker
                  accounts={accounts}
                  value={newTx.account_id ? String(newTx.account_id) : (accounts[0]?.id ? String(accounts[0].id) : '')}
                  allowClear={false}
                  placeholder="Select Account"
                  onChange={(val) => setNewTx({ ...newTx, account_id: val })}
                />
              </div>
              <div className="field">
                <label>Category</label>
                <CategoryPicker
                  categoriesTree={categoriesTree}
                  accounts={accounts}
                  excludeAccountId={newTx.account_id || accounts[0]?.id}
                  categoryId={newTx.category_id ? String(newTx.category_id) : ''}
                  placeholder="Auto-categorize"
                  allowTransferAccounts={false}
                  txContext={{
                    merchant_raw: newTx.merchant_raw,
                    amount: newTx.amount ? (newTx.type === 'income' ? Math.abs(Number(newTx.amount)) : -Math.abs(Number(newTx.amount))) : undefined,
                    account_id: newTx.account_id || accounts[0]?.id,
                  }}
                  onChange={({ category_id }) => setNewTx({ ...newTx, category_id })}
                />
              </div>
            </div>
            <div className="field">
              <label>Notes</label>
              <input
                className="input"
                placeholder="Optional memo"
                value={newTx.notes}
                onChange={(e) => setNewTx({ ...newTx, notes: e.target.value })}
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 4 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setShowAddSheet(false)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Add Transaction</button>
            </div>
          </form>
        </SheetModal>
      )}

      {/* Duplicates Finder Sheet (Swipe down to close) */}
      {showDupModal && (
        <SheetModal
          title="Duplicate Transactions"
          subtitle="Keeps Plaid links, copies CSV categories & notes, and remembers aliases"
          maxWidth={680}
          onClose={() => setShowDupModal(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {dupLoading ? (
              <div style={{ textAlign: 'center', padding: 24, color: 'var(--ink-muted)' }}>Scanning…</div>
            ) : dupPairs.length === 0 ? (
              <div style={{ textAlign: 'center', padding: 28, color: 'var(--ink-secondary)' }}>
                <div style={{ fontSize: 28, marginBottom: 6 }}>✓</div>
                <strong>No duplicates found</strong>
              </div>
            ) : (
              <>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                  <span style={{ fontSize: 13, fontWeight: 700 }}>
                    {dupPairs.length} duplicate pair{dupPairs.length === 1 ? '' : 's'}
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
                      borderRadius: 14,
                      padding: 13,
                      background: 'var(--bg-canvas)',
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 12,
                      flexWrap: 'wrap',
                    }}
                  >
                    <div style={{ flex: '1 1 300px', display: 'flex', flexDirection: 'column', gap: 5, fontSize: 12.5 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                        <span className="badge badge-income">Keep · {pair.keep.source}</span>
                        <span className="mono">{pair.keep.tx_date}</span>
                        <strong>{pair.keep.merchant_clean || pair.keep.merchant_raw}</strong>
                        <span className="num" style={{ fontWeight: 700 }}>{formatMoney(pair.keep.amount, { signed: true })}</span>
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap', color: 'var(--ink-secondary)' }}>
                        <span className="badge badge-neutral">Merge · {pair.remove.source}</span>
                        <span className="mono">{pair.remove.tx_date}</span>
                        <span>{pair.remove.merchant_clean || pair.remove.merchant_raw}</span>
                        {pair.remove.category_name && <span className="badge badge-flex">{pair.remove.category_name}</span>}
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
        </SheetModal>
      )}

      {quickCatTx && (
        <CategoryPickerSheet
          title="Categorize"
          subtitle={`${formatMoney(quickCatTx.amount, { signed: true })} · ${quickCatTx.merchant_clean || quickCatTx.merchant_raw}`}
          categoriesTree={categoriesTree}
          accounts={accounts}
          excludeAccountId={quickCatTx.account_id}
          categoryId={quickCatTx.category_id ? String(quickCatTx.category_id) : ''}
          transferAccountId={quickCatTx.transfer_account_id ? String(quickCatTx.transfer_account_id) : ''}
          placeholder="— Uncategorized —"
          txContext={quickCatTx}
          onClose={() => setQuickCatTx(null)}
          onSelect={async ({ category_id, transfer_account_id, is_transfer }) => {
            const target = quickCatTx;
            try {
              const payload = transfer_account_id
                ? {
                    transfer_account_id: Number(transfer_account_id),
                    is_transfer: 1,
                    include_transfer_in_budget: 0,
                    include_transfer_in_reports: 0,
                  }
                : {
                    category_id: category_id ? Number(category_id) : null,
                    transfer_account_id: null,
                    is_transfer: is_transfer ? 1 : 0,
                  };
              const res = await api.updateTransaction(target.id, payload);
              if (res?.transfer?.action === 'created') {
                notify('Transfer linked & counterpart created (Needs Review)');
              } else if (res?.transfer?.action === 'linked') {
                notify('Transfer linked to matching transaction');
              } else {
                notify('Category updated');
                if (!transfer_account_id && category_id) {
                  const merch = (target.merchant_clean || target.merchant_raw || '').trim();
                  const catObj = (categoriesTree?.categories || []).find((c) => Number(c.id) === Number(category_id));
                  if (merch && catObj) {
                    setRuleSuggestionPrompt({
                      merchant: merch,
                      category_id: Number(category_id),
                      category_name: catObj.name,
                    });
                  }
                }
              }
              await loadTransactions();
              if (onDataChanged) onDataChanged();
            } catch (err) {
              notify(err?.message || 'Failed to update category', 'error');
            }
          }}
        />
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
