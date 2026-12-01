import { useEffect, useState } from 'react';
import { api, formatMoney, shiftMonth } from '../api';
import { getCategoryIcon, getGroupVisual } from '../categoryMeta';
import AccountPicker from '../components/AccountPicker';
import CategoryPicker from '../components/CategoryPicker';
import { CashFlowBarChart, CategoryDonutChart } from '../components/Charts';
import SwipeableTxRow from '../components/SwipeableTxRow';
import TransactionInspector from '../components/TransactionInspector';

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

export default function ReportsView({
  month,
  accounts = [],
  categoriesTree,
  bills = [],
  initialFilter = {},
  onDataChanged,
  onNavigate,
  notify,
}) {
  const [rangePreset, setRangePreset] = useState(initialFilter.search ? '12m' : '1m');
  const [spendingFilter, setSpendingFilter] = useState('all');
  const [search, setSearch] = useState(initialFilter.search || '');
  const [accountId, setAccountId] = useState('');
  const [selectedGroupIds, setSelectedGroupIds] = useState([]);
  const [selectedCategoryIds, setSelectedCategoryIds] = useState([]);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [showDateStrip, setShowDateStrip] = useState(false);
  const [selectedDonutGroup, setSelectedDonutGroup] = useState(null);
  const now = new Date();
  const currentMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
  const lastMonth = shiftMonth(currentMonth, -1);
  const startMonth =
    rangePreset === '1m'
      ? currentMonth
      : rangePreset === 'last_m'
        ? lastMonth
        : rangePreset === '3m'
          ? shiftMonth(currentMonth, -2)
          : rangePreset === '6m'
            ? shiftMonth(currentMonth, -5)
            : rangePreset === 'ytd'
              ? `${currentMonth.slice(0, 4)}-01`
              : shiftMonth(currentMonth, -11);
  const endMonth = rangePreset === 'last_m' ? lastMonth : currentMonth;
  const hasDateRange = Boolean(startDate || endDate);
  const groupIdsParam = selectedGroupIds.join(',');
  const categoryIdsParam = selectedCategoryIds.join(',');

  function buildReportParams() {
    if (hasDateRange) {
      return {
        start_date: startDate,
        end_date: endDate,
        spending_filter: spendingFilter,
        search,
        account_id: accountId,
        group_ids: groupIdsParam,
        category_ids: categoryIdsParam,
      };
    }
    return {
      start_month: startMonth,
      end_month: endMonth,
      spending_filter: spendingFilter,
      search,
      account_id: accountId,
      group_ids: groupIdsParam,
      category_ids: categoryIdsParam,
    };
  }

  const [report, setReport] = useState(
    () => api.getCachedReports(buildReportParams()) || null
  );
  const [inspectorState, setInspectorState] = useState(null);

  function fetchReport() {
    return api
      .getReports(buildReportParams())
      .then((data) => {
        setReport(data);
      })
      .catch((err) => notify(err.message));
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
    const params = hasDateRange
      ? {
          start_date: startDate,
          end_date: endDate,
          spending_filter: spendingFilter,
          search,
          account_id: accountId,
          group_ids: groupIdsParam,
          category_ids: categoryIdsParam,
        }
      : {
          start_month: startMonth,
          end_month: endMonth,
          spending_filter: spendingFilter,
          search,
          account_id: accountId,
          group_ids: groupIdsParam,
          category_ids: categoryIdsParam,
        };
    api
      .getReports(params)
      .then((data) => {
        if (active) {
          setReport(data);
          setSelectedDonutGroup(null);
        }
      })
      .catch((err) => {
        if (active) notify(err.message);
      });
    return () => {
      active = false;
    };
  }, [hasDateRange, startDate, endDate, endMonth, startMonth, spendingFilter, search, accountId, groupIdsParam, categoryIdsParam, notify, liveTick]);

  if (!report) return null;

  const {
    summary = {},
    category_groups: groups = [],
    top_merchants: merchants = [],
    monthly_trend: trend = [],
    matching_transactions: matchingTxs = [],
  } = report;

  const displayedDrilldownTxs = selectedDonutGroup
    ? matchingTxs.filter((t) => (t.group_name || t.category_group_name) === selectedDonutGroup)
    : matchingTxs;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Searchable Reports Explorer Toolbar */}
      <section className="panel">
        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              id="reports-search-input"
              type="search"
              className="input"
              style={{ flex: '1 1 250px' }}
              placeholder="🔍 Search Reports by merchant, category, #tag, or note (e.g. Costco, Netflix, Coffee)…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />

            <AccountPicker
              accounts={accounts}
              value={accountId}
              placeholder="All Accounts"
              includeClosed
              compact
              onChange={(val) => setAccountId(val)}
            />

            <CategoryPicker
              categoriesTree={categoriesTree}
              selectedCategoryIds={selectedCategoryIds}
              selectedGroupIds={selectedGroupIds}
              multiSelect
              placeholder="All Categories"
              allowTransferAccounts={false}
              showSuggestions={false}
              allowGroupSelect
              compact
              onChange={({ category_ids, group_ids }) => {
                setSelectedCategoryIds(category_ids || []);
                setSelectedGroupIds(group_ids || []);
              }}
            />

            {(search || accountId || selectedGroupIds.length > 0 || selectedCategoryIds.length > 0 || hasDateRange || selectedDonutGroup) && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() => {
                  setSearch('');
                  setAccountId('');
                  setSelectedGroupIds([]);
                  setSelectedCategoryIds([]);
                  setStartDate('');
                  setEndDate('');
                  setShowDateStrip(false);
                  setSelectedDonutGroup(null);
                }}
              >
                Clear Filters
              </button>
            )}
          </div>

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
              Showing{' '}
              <strong>
                {hasDateRange
                  ? `${startDate || 'Start'} → ${endDate || 'Today'}`
                  : startMonth === endMonth
                    ? endMonth
                    : `${startMonth} → ${endMonth}`}
              </strong>{' '}
              · Includes Top Bills &amp; Subscriptions (unless hidden from Reports)
            </div>

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <div className="segmented">
                {[
                  ['1m', '1M'],
                  ['last_m', 'Last Month'],
                  ['3m', '3M'],
                  ['6m', '6M'],
                  ['ytd', 'YTD'],
                  ['12m', '1Y'],
                ].map(([val, lbl]) => (
                  <button
                    key={val}
                    type="button"
                    className={!hasDateRange && rangePreset === val ? 'active' : ''}
                    onClick={() => {
                      setStartDate('');
                      setEndDate('');
                      setShowDateStrip(false);
                      setRangePreset(val);
                    }}
                  >
                    {lbl}
                  </button>
                ))}
              </div>

              <button
                type="button"
                className={`filter-pill ${hasDateRange || showDateStrip ? 'active' : ''}`}
                onClick={() => setShowDateStrip((v) => !v)}
              >
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
                  <rect x="3" y="4" width="18" height="18" rx="3" />
                  <path d="M16 2v4M8 2v4M3 10h18" />
                </svg>
                {formatShortRange(startDate, endDate)}
              </button>

              <div className="segmented">
                {[
                  ['all', 'All Spending'],
                  ['non_bills', 'Excl. Bills'],
                  ['bills_only', 'Bills & Subs'],
                ].map(([val, lbl]) => (
                  <button
                    key={val}
                    type="button"
                    className={spendingFilter === val ? 'active' : ''}
                    onClick={() => setSpendingFilter(val)}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {showDateStrip && (
            <div
              style={{
                paddingTop: 10,
                borderTop: '1px solid var(--border-hairline)',
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                flexWrap: 'wrap',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: '1 1 130px' }}>
                <label htmlFor="reports-date-from" style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-muted)' }}>
                  From
                </label>
                <input
                  id="reports-date-from"
                  type="date"
                  className="input mono"
                  style={{ flex: 1, padding: '6px 9px', fontSize: 13 }}
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                />
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flex: '1 1 130px' }}>
                <label htmlFor="reports-date-to" style={{ fontSize: 12, fontWeight: 600, color: 'var(--ink-muted)' }}>
                  To
                </label>
                <input
                  id="reports-date-to"
                  type="date"
                  className="input mono"
                  style={{ flex: 1, padding: '6px 9px', fontSize: 13 }}
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                />
              </div>
              {hasDateRange && (
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() => {
                    setStartDate('');
                    setEndDate('');
                  }}
                >
                  Clear
                </button>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Dynamic KPI Strip */}
      <section className="kpi-strip">
        <div className="kpi-cell">
          <span className="kpi-label">Filtered Spending</span>
          <span className="kpi-value">{formatMoney(summary.total_spending, { decimals: 0 })}</span>
          <span className="kpi-meta">{summary.tx_count || 0} transactions (avg {formatMoney(summary.avg_transaction || 0)})</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">From Bills &amp; Subs</span>
          <span className="kpi-value">{formatMoney(summary.total_bills_spending, { decimals: 0 })}</span>
          <span className="kpi-meta">Top-of-budget items</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Everyday Categories</span>
          <span className="kpi-value">{formatMoney(summary.total_non_bill_spending, { decimals: 0 })}</span>
          <span className="kpi-meta">Non-bill spending</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Income Inflows</span>
          <span className="kpi-value amt-positive">{formatMoney(summary.total_income, { decimals: 0 })}</span>
          <span className="kpi-meta">Net: {formatMoney(summary.net_savings, { signed: true, decimals: 0 })}</span>
        </div>
      </section>

      <div className="two-col-grid">
        {/* Interactive Donut Chart + Category Group Breakdown */}
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Spending by Category Group</h2>
              <p className="panel-subtitle">Tap any ring slice or group to filter the drill-down transactions below</p>
            </div>
          </div>

          {groups.length === 0 ? (
            <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
              No matching spending for this search/filter.
            </div>
          ) : (
            <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 22 }}>
              <CategoryDonutChart
                groups={groups}
                totalSpending={summary.total_spending}
                selectedGroup={selectedDonutGroup}
                onSelectGroup={setSelectedDonutGroup}
              />

              <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                {groups.map((g, idx) => {
                  const vis = getGroupVisual(g.group_name, idx);
                  const isSel = selectedDonutGroup === g.group_name;

                  return (
                    <div
                      key={g.group_name}
                      style={{
                        padding: 14,
                        borderRadius: 14,
                        border: isSel ? `1.5px solid ${vis.color}` : '1px solid var(--border-hairline)',
                        background: isSel ? 'var(--bg-canvas)' : 'transparent',
                        cursor: 'pointer',
                      }}
                      onClick={() => setSelectedDonutGroup(isSel ? null : g.group_name)}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                          <span className="squircle-sm" style={{ background: vis.tint }}>{g.group_icon || vis.icon}</span>
                          <div>
                            <span style={{ fontWeight: 800, fontSize: 14.5 }}>{g.group_name}</span>
                            <span className="mono" style={{ marginLeft: 8, fontSize: 12, color: 'var(--ink-muted)' }}>
                              {g.share_pct}%
                            </span>
                          </div>
                        </div>
                        <div style={{ textAlign: 'right' }}>
                          <span className="num" style={{ fontWeight: 800, fontSize: 15 }}>{formatMoney(g.total_spent)}</span>
                          {g.bills_spent > 0 && g.non_bill_spent > 0 && (
                            <div style={{ fontSize: 11.5, color: 'var(--ink-secondary)' }}>
                              <span className="num">{formatMoney(g.bills_spent)}</span> bills +{' '}
                              <span className="num">{formatMoney(g.non_bill_spent)}</span> everyday
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="budget-sub-list" onClick={(e) => e.stopPropagation()}>
                        {g.subcategories.map((sc) => (
                          <div
                            key={sc.name}
                            style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13 }}
                          >
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                              <span>{getCategoryIcon(sc.name, g.group_name, sc.icon)}</span>
                              <span
                                style={{ cursor: 'pointer', fontWeight: 600 }}
                                onClick={() => setSearch(sc.name)}
                                title="Click to filter Reports by this subcategory"
                              >
                                {sc.name}
                              </span>
                              {sc.bills_spent > 0 && (
                                <span className="badge badge-fixed">
                                  ★ {formatMoney(sc.bills_spent)} Bills/Subs
                                </span>
                              )}
                            </div>
                            <span className="num" style={{ fontWeight: 600 }}>{formatMoney(sc.total_spent)}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </section>

        {/* Right Column: Dynamic Monthly Trend + Clickable Top Merchants */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Monthly Trend {search ? `for "${search}"` : ''}</h2>
                <p className="panel-subtitle">Updates dynamically when you search or filter</p>
              </div>
            </div>
            <div className="panel-body">
              <CashFlowBarChart months={trend} />
            </div>
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Top Merchants (Click to Filter)</h2>
                <p className="panel-subtitle">Tap any merchant to isolate its trend &amp; transactions</p>
              </div>
            </div>
            {merchants.length === 0 ? (
              <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
                No merchant data for active filter.
              </div>
            ) : (
              <div>
                {merchants.map((m) => (
                  <div
                    key={m.merchant}
                    className="tx-feed-row"
                    onClick={() => setSearch(search === m.merchant ? '' : m.merchant)}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
                      <span className="squircle-sm" style={{ background: 'var(--bg-subtle)' }}>
                        {getCategoryIcon(m.category_name || '')}
                      </span>
                      <div style={{ minWidth: 0 }}>
                        <div style={{ fontWeight: 700 }}>
                          {m.merchant}{' '}
                          {m.is_bill && <span className="badge badge-fixed">★ Bill/Sub</span>}
                        </div>
                        <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                          {m.category_name} · {m.tx_count} tx · avg {formatMoney(m.avg_spent)}
                        </div>
                      </div>
                    </div>
                    <span className="num" style={{ fontWeight: 700 }}>{formatMoney(m.total_spent)}</span>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      </div>

      {/* Matching Drill-Down Transactions (Inspect & Edit Right Inside Reports!) */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              Matching Transactions {selectedDonutGroup ? `— ${selectedDonutGroup}` : ''} ({displayedDrilldownTxs.length})
            </h2>
            <p className="panel-subtitle">
              Tap any row to edit, split, rename merchant, or toggle <em>Hide from Reports</em>
            </p>
          </div>
          <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('transactions', { search })}>
            Open in Full Ledger →
          </button>
        </div>
        {displayedDrilldownTxs.length === 0 ? (
          <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
            No matching transactions.
          </div>
        ) : (
          <div>
            {displayedDrilldownTxs.slice(0, 60).map((tx) => (
              <SwipeableTxRow
                key={tx.id}
                tx={tx}
                onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                onToggleReviewed={async (t) => {
                  await api.updateTransaction(t.id, { is_reviewed: t.is_reviewed ? 0 : 1 });
                  await fetchReport();
                  if (onDataChanged) onDataChanged();
                }}
              />
            ))}
          </div>
        )}
      </section>

      {inspectorState && (
        <TransactionInspector
          tx={inspectorState.tx}
          initialMode={inspectorState.mode}
          accounts={accounts}
          categoriesTree={categoriesTree}
          bills={bills}
          onClose={() => setInspectorState(null)}
          onSaved={async () => {
            await fetchReport();
            if (onDataChanged) onDataChanged();
          }}
          onFilterReportsByMerchant={(mName) => setSearch(mName)}
          notify={notify}
        />
      )}
    </div>
  );
}
