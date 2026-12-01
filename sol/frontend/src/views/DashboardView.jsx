import { useState } from 'react';
import { api, formatMoney } from '../api';
import {
  getAccountGroupLabel,
  getDaysRemainingInMonth,
  getGroupVisual,
  getMonthPacePercent,
} from '../categoryMeta';
import AccountIcon from '../components/AccountIcon';
import { CategoryPickerSheet } from '../components/CategoryPicker';
import { NetWorthChart, PaceProgressBar } from '../components/Charts';
import SwipeableTxRow from '../components/SwipeableTxRow';
import TransactionInspector from '../components/TransactionInspector';

const DEFAULT_ACCOUNT_GROUP_ORDER = [
  'Cash & Banking',
  'Credit Cards',
  'Investments & Retirement',
  'Real Estate & Assets',
  'Loans & Mortgages',
  'Other Accounts',
];

function opensBalanceHistory(acct) {
  // Always open Transactions if the account has transactions; only open the balance graph when empty
  if (Number(acct.tx_count || 0) > 0) return false;
  return (
    acct.account_type === 'investment' ||
    acct.account_type === 'asset' ||
    Number(acct.holdings_count || 0) > 0 ||
    Boolean((acct.zillow_zpid || '').trim()) ||
    acct.tracking_mode === 'balance_only'
  );
}

export default function DashboardView({
  dashboard,
  categoriesTree,
  bills = [],
  onNavigate,
  onRefresh,
  onSeedDemo,
  seeding,
  notify,
}) {
  const [inspectorState, setInspectorState] = useState(null);
  const [quickCatTx, setQuickCatTx] = useState(null);
  const [reorderMode, setReorderMode] = useState(false);
  const [optimisticGroupOrder, setOptimisticGroupOrder] = useState(null);
  const [optimisticAccountIds, setOptimisticAccountIds] = useState(null);
  const [savingOrder, setSavingOrder] = useState(false);

  if (!dashboard) return null;

  const {
    month,
    budget,
    net_worth: netWorth,
    accounts = [],
    account_group_order: serverGroupOrder = DEFAULT_ACCOUNT_GROUP_ORDER,
    recent_transactions: recentTxs = [],
    needs_review_transactions: reviewQueue = [],
    needs_review_count: reviewCount = 0,
  } = dashboard;

  const wf = budget?.waterfall || {};
  const billItems = budget?.bills_section?.items || [];
  const groups = budget?.expense_groups || [];
  const activeAccounts = accounts.filter((a) => !a.is_hidden && !a.is_closed);
  const isEmpty = activeAccounts.length === 0 && recentTxs.length === 0;

  const pacePct = getMonthPacePercent(month);
  const daysLeft = getDaysRemainingInMonth(month);
  const catPlanned = wf.total_category_planned || 0;
  const catSpent = wf.total_category_spent || 0;
  const catLeft = catPlanned - catSpent;
  const dailySafe = daysLeft > 0 ? Math.max(0, Math.round(catLeft / daysLeft)) : 0;
  const expectedByToday = ((pacePct || 0) / 100) * catPlanned;
  const paceDelta = Math.round(expectedByToday - catSpent);

  const effectiveGroupOrder =
    optimisticGroupOrder ||
    (Array.isArray(serverGroupOrder) && serverGroupOrder.length > 0
      ? serverGroupOrder
      : DEFAULT_ACCOUNT_GROUP_ORDER);

  const orderedActiveAccounts = optimisticAccountIds
    ? [...activeAccounts].sort((a, b) => {
        const ia = optimisticAccountIds.indexOf(a.id);
        const ib = optimisticAccountIds.indexOf(b.id);
        if (ia === -1 && ib === -1) return (a.sort_order ?? 0) - (b.sort_order ?? 0) || a.id - b.id;
        if (ia === -1) return 1;
        if (ib === -1) return -1;
        return ia - ib;
      })
    : [...activeAccounts].sort(
        (a, b) =>
          (a.sort_order ?? 0) - (b.sort_order ?? 0) ||
          (a.name || '').localeCompare(b.name || '', undefined, { sensitivity: 'base' })
      );

  const groupedMap = {};
  orderedActiveAccounts.forEach((a) => {
    const label = getAccountGroupLabel(a.account_type, a.display_group);
    if (!groupedMap[label]) groupedMap[label] = [];
    groupedMap[label].push(a);
  });

  const fullGroupOrder = [...effectiveGroupOrder];
  DEFAULT_ACCOUNT_GROUP_ORDER.forEach((lbl) => {
    if (!fullGroupOrder.includes(lbl)) fullGroupOrder.push(lbl);
  });

  const groupedEntries = [];
  fullGroupOrder.forEach((label) => {
    if (groupedMap[label]?.length) {
      groupedEntries.push([label, groupedMap[label]]);
    }
  });

  const paidBillsCount = billItems.filter((b) => b.is_paid).length;

  async function handleMoveGroup(groupTitle, delta) {
    const visibleKeys = groupedEntries.map(([title]) => title);
    const curVisIdx = visibleKeys.indexOf(groupTitle);
    const targetVisIdx = curVisIdx + delta;
    if (curVisIdx < 0 || targetVisIdx < 0 || targetVisIdx >= visibleKeys.length) return;

    const targetTitle = visibleKeys[targetVisIdx];
    const nextOrder = [...fullGroupOrder];
    const iA = nextOrder.indexOf(groupTitle);
    const iB = nextOrder.indexOf(targetTitle);
    if (iA < 0 || iB < 0) return;
    [nextOrder[iA], nextOrder[iB]] = [nextOrder[iB], nextOrder[iA]];

    setOptimisticGroupOrder(nextOrder);
    setSavingOrder(true);
    try {
      await api.saveAccountGroupOrder(nextOrder);
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    } finally {
      setOptimisticGroupOrder(null);
      setSavingOrder(false);
    }
  }

  async function handleMoveAccountInGroup(groupTitle, idx, delta) {
    const entry = groupedEntries.find(([title]) => title === groupTitle);
    if (!entry) return;
    const list = [...entry[1]];
    const targetIdx = idx + delta;
    if (targetIdx < 0 || targetIdx >= list.length) return;
    [list[idx], list[targetIdx]] = [list[targetIdx], list[idx]];

    const nextActiveIds = [];
    groupedEntries.forEach(([title, items]) => {
      const source = title === groupTitle ? list : items;
      source.forEach((a) => nextActiveIds.push(a.id));
    });
    const activeSet = new Set(nextActiveIds);
    const remainingIds = accounts.filter((a) => !activeSet.has(a.id)).map((a) => a.id);
    const fullOrderedIds = [...nextActiveIds, ...remainingIds];

    setOptimisticAccountIds(fullOrderedIds);
    setSavingOrder(true);
    try {
      await api.reorderAccounts(fullOrderedIds);
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    } finally {
      setOptimisticAccountIds(null);
      setSavingOrder(false);
    }
  }

  async function handleToggleReviewed(tx) {
    try {
      await api.updateTransaction(tx.id, { is_reviewed: tx.is_reviewed ? 0 : 1 });
      notify(tx.is_reviewed ? 'Marked Needs Review' : '✓ Marked Reviewed');
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleReviewAll() {
    try {
      const res = await api.reviewAllTransactions();
      notify(`✓ Marked ${res.reviewed} transaction(s) reviewed`);
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  return (
    <>
      {isEmpty && (
        <section className="welcome-banner" aria-label="Getting started">
          <div>
            <h2 style={{ fontSize: 20, fontWeight: 800, letterSpacing: '-0.02em' }}>
              Welcome to Sol — Modern Household Finance
            </h2>
            <p style={{ color: 'var(--ink-secondary)', marginTop: 4, maxWidth: 620 }}>
              Connect OAuth banks via Plaid, upload a CSV export (with smart auto-categorization &amp; transfer matching), or load 4 months of sample household data.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <button
              id="btn-seed-demo"
              type="button"
              className="btn btn-primary"
              disabled={seeding}
              onClick={onSeedDemo}
            >
              {seeding ? 'Loading Sample Data…' : '✨ Load Demo Household Data'}
            </button>
            <button
              id="btn-goto-checkin"
              type="button"
              className="btn"
              onClick={() => onNavigate('checkin')}
            >
              Import CSV / Check-In
            </button>
          </div>
        </section>
      )}

      <div className="two-col-grid">
        {/* Left Primary Column */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Household Net Worth</h2>
                <p className="panel-subtitle">
                  Assets <span className="num amt-positive">{formatMoney(netWorth?.current_assets || 0, { decimals: 0 })}</span> · Liabilities <span className="num">{formatMoney(netWorth?.current_liabilities || 0, { decimals: 0 })}</span>
                </p>
              </div>
            </div>
            <div className="panel-body">
              <NetWorthChart points={netWorth?.points || []} />
            </div>
          </section>

          {/* Monarch Signature: Transactions to Review Queue */}
          {reviewCount > 0 && (
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">
                    Transactions to Review <span className="badge badge-danger" style={{ marginLeft: 6 }}>{reviewCount}</span>
                  </h2>
                  <p className="panel-subtitle">
                    Swipe right (or tap ✓) to review · Swipe left to categorize, split, or hide
                  </p>
                </div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button type="button" className="btn btn-subtle btn-sm" onClick={handleReviewAll}>
                    ✓ Review All
                  </button>
                  <button type="button" className="btn btn-sm" onClick={() => onNavigate('transactions', { review_status: 'needs_review' })}>
                    Open Queue
                  </button>
                </div>
              </div>
              <div>
                {reviewQueue.map((tx) => (
                  <SwipeableTxRow
                    key={tx.id}
                    tx={tx}
                    onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                    onQuickCategorize={(t) => setQuickCatTx(t)}
                    onToggleReviewed={handleToggleReviewed}
                    onQuickHideBudget={async (t) => {
                      await api.updateTransaction(t.id, { exclude_from_budget: t.exclude_from_budget ? 0 : 1 });
                      notify(t.exclude_from_budget ? 'Restored to Budget' : 'Hidden from Budget');
                      if (onRefresh) onRefresh();
                    }}
                  />
                ))}
              </div>
            </section>
          )}

          {/* Spending Pace Card */}
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Spending Pace</h2>
                <p className="panel-subtitle">
                  Category budgets · Today is {pacePct}% through the month
                </p>
              </div>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('budget')}>
                Spending Plan
              </button>
            </div>
            <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', flexWrap: 'wrap', gap: 10 }}>
                <div>
                  <span className={`num ${catLeft < 0 ? 'amt-over' : ''}`} style={{ fontSize: 24, fontWeight: 800 }}>
                    {formatMoney(catLeft, { decimals: 0 })}
                  </span>
                  <span style={{ marginLeft: 8, fontSize: 13, color: 'var(--ink-secondary)' }}>
                    left of {formatMoney(catPlanned, { decimals: 0 })} budgeted
                  </span>
                </div>

                {catPlanned > 0 && daysLeft > 0 && (
                  <span className={`badge ${paceDelta >= 0 ? 'badge-income' : 'badge-danger'}`}>
                    {paceDelta >= 0
                      ? `${formatMoney(paceDelta, { decimals: 0 })} under pace`
                      : `${formatMoney(Math.abs(paceDelta), { decimals: 0 })} ahead of pace`}
                  </span>
                )}
              </div>

              <PaceProgressBar
                spent={catSpent}
                planned={catPlanned}
                color="var(--accent-sol)"
                pacePct={pacePct}
              />

              {daysLeft > 0 && catPlanned > 0 && (
                <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                  Safe daily pace: <strong className="num" style={{ color: 'var(--ink-primary)' }}>{formatMoney(dailySafe, { decimals: 0 })}/day</strong> for {daysLeft} days left
                </div>
              )}

              <div style={{ borderTop: '1px solid var(--border-hairline)', paddingTop: 12, display: 'flex', flexDirection: 'column', gap: 10 }}>
                {groups
                  .filter((g) => g.planned_amount > 0 || g.actual_spent > 0)
                  .slice(0, 5)
                  .map((g, idx) => {
                    const vis = getGroupVisual(g.name, idx);
                    const over = g.actual_spent > g.planned_amount && g.actual_spent > 0;
                    return (
                      <div key={g.id} style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13 }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            <span className="squircle-sm" style={{ background: vis.tint, width: 26, height: 26, fontSize: 13 }}>{g.icon || vis.icon}</span>
                            <span style={{ fontWeight: 700 }}>{g.name}</span>
                          </div>
                          <span className={`num ${over ? 'amt-over' : ''}`} style={{ fontWeight: 650 }}>
                            {formatMoney(g.actual_spent, { decimals: 0 })} / {formatMoney(g.planned_amount, { decimals: 0 })}
                          </span>
                        </div>
                        <PaceProgressBar
                          spent={g.actual_spent}
                          planned={g.planned_amount}
                          color={vis.color}
                          pacePct={pacePct}
                          height={5}
                        />
                      </div>
                    );
                  })}
              </div>
            </div>
          </section>
        </div>

        {/* Right Column: Cash Flow + Grouped Accounts + Recent Activity */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Monthly Cash Flow</h2>
                <p className="panel-subtitle">Income minus Top Bills &amp; Category Spending</p>
              </div>
              <span className={`badge ${wf.net_cash_flow_actual >= 0 ? 'badge-income' : 'badge-danger'}`}>
                {formatMoney(wf.net_cash_flow_actual, { signed: true, decimals: 0 })} net
              </span>
            </div>
            <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13.5 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--ink-secondary)' }}>Income Inflows</span>
                <span className="num amt-positive">+{formatMoney(wf.actual_income)}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--ink-secondary)' }}>Top Bills &amp; Subscriptions ({paidBillsCount}/{billItems.length} paid)</span>
                <span className="num">-{formatMoney(wf.actual_bills_paid)}</span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                <span style={{ color: 'var(--ink-secondary)' }}>Category Spending (Excl. Bills)</span>
                <span className="num">-{formatMoney(wf.total_category_spent)}</span>
              </div>
            </div>
          </section>

          {groupedEntries.length > 0 && (
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Accounts</h2>
                  {reorderMode && (
                    <p className="panel-subtitle">
                      Move groups or reorder accounts inside each group
                    </p>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <button
                    type="button"
                    className={`btn btn-sm ${reorderMode ? 'btn-primary' : 'btn-subtle'}`}
                    onClick={() => setReorderMode((v) => !v)}
                  >
                    {reorderMode ? 'Done' : 'Reorder'}
                  </button>
                  {!reorderMode && (
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      onClick={() => onNavigate('settings', { subTab: 'plaid' })}
                    >
                      Manage
                    </button>
                  )}
                </div>
              </div>
              <div>
                {groupedEntries.map(([groupTitle, list], groupIdx) => {
                  const sum = list.reduce((acc, a) => acc + Number(a.current_balance || 0), 0);
                  const isInvestmentGroup = groupTitle === 'Investments & Retirement';
                  const isRealEstateGroup = groupTitle === 'Real Estate & Assets';
                  const isLoansGroup = groupTitle === 'Loans & Mortgages';
                  const isCreditGroup = groupTitle === 'Credit Cards';
                  const creditLimitCards = isCreditGroup
                    ? list.filter((a) => Number(a.credit_limit) > 0)
                    : [];
                  const totalCreditLimit = creditLimitCards.reduce(
                    (acc, a) => acc + Number(a.credit_limit || 0),
                    0
                  );
                  const totalCreditUsed = creditLimitCards.reduce(
                    (acc, a) => acc + Number(a.credit_used ?? Math.max(0, -Number(a.current_balance || 0))),
                    0
                  );
                  const groupUtilPct =
                    totalCreditLimit > 0 ? Math.round((totalCreditUsed / totalCreditLimit) * 100) : null;
                  const compactLimitLabel =
                    totalCreditLimit >= 1000
                      ? `$${totalCreditLimit >= 10000 ? Math.round(totalCreditLimit / 1000) : (totalCreditLimit / 1000).toFixed(1).replace(/\.0$/, '')}k`
                      : formatMoney(totalCreditLimit, { decimals: 0 });
                  const showGroupGraph =
                    !reorderMode && (isInvestmentGroup || isRealEstateGroup || isLoansGroup);

                  const openGroupGraph = () => {
                    if (list.length === 1) {
                      onNavigate('account_history', { account_id: list[0].id });
                    } else if (isInvestmentGroup) {
                      onNavigate('account_history', { group: 'investments' });
                    } else if (isRealEstateGroup) {
                      onNavigate('account_history', { group: 'zillow' });
                    } else {
                      onNavigate('account_history', { group: 'loans' });
                    }
                  };

                  return (
                    <div key={groupTitle}>
                      <div className="date-group-header">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                          <span>{groupTitle}</span>
                          {showGroupGraph && (
                            <button
                              type="button"
                              className="group-graph-btn"
                              onClick={openGroupGraph}
                              title={`View combined ${groupTitle} balance graph`}
                            >
                              Graph ›
                            </button>
                          )}
                        </div>
                        {reorderMode ? (
                          <div className="overview-reorder-pair">
                            <button
                              type="button"
                              className="overview-reorder-btn"
                              disabled={savingOrder || groupIdx === 0}
                              aria-label={`Move ${groupTitle} group up`}
                              title="Move group up"
                              onClick={() => handleMoveGroup(groupTitle, -1)}
                            >
                              ↑
                            </button>
                            <button
                              type="button"
                              className="overview-reorder-btn"
                              disabled={savingOrder || groupIdx === groupedEntries.length - 1}
                              aria-label={`Move ${groupTitle} group down`}
                              title="Move group down"
                              onClick={() => handleMoveGroup(groupTitle, 1)}
                            >
                              ↓
                            </button>
                          </div>
                        ) : (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            {isCreditGroup && groupUtilPct !== null && (
                              <span
                                className="badge badge-neutral num"
                                style={{ fontSize: 10.5, padding: '1px 7px', fontWeight: 700 }}
                              >
                                {groupUtilPct}% of {compactLimitLabel}
                              </span>
                            )}
                            <span className="num" style={{ color: 'var(--ink-primary)' }}>
                              {formatMoney(sum, { decimals: 0 })}
                            </span>
                          </div>
                        )}
                      </div>
                      {list.map((acct, acctIdx) => {
                        const goToAccount = () => {
                          if (reorderMode) return;
                          if (opensBalanceHistory(acct)) {
                            onNavigate('account_history', { account_id: acct.id });
                          } else {
                            onNavigate('transactions', { account_id: acct.id });
                          }
                        };

                        return (
                          <div
                            key={acct.id}
                            role={reorderMode ? undefined : 'button'}
                            tabIndex={reorderMode ? undefined : 0}
                            className="tx-feed-row"
                            style={reorderMode ? { cursor: 'default' } : undefined}
                            onKeyDown={(e) => {
                              if (!reorderMode && (e.key === 'Enter' || e.key === ' ')) {
                                e.preventDefault();
                                goToAccount();
                              }
                            }}
                            onClick={goToAccount}
                          >
                            {reorderMode && (
                              <div className="overview-reorder-pair" style={{ marginRight: 4 }}>
                                <button
                                  type="button"
                                  className="overview-reorder-btn"
                                  disabled={savingOrder || acctIdx === 0}
                                  aria-label={`Move ${acct.name} up`}
                                  title="Move account up"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleMoveAccountInGroup(groupTitle, acctIdx, -1);
                                  }}
                                >
                                  ↑
                                </button>
                                <button
                                  type="button"
                                  className="overview-reorder-btn"
                                  disabled={savingOrder || acctIdx === list.length - 1}
                                  aria-label={`Move ${acct.name} down`}
                                  title="Move account down"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    handleMoveAccountInGroup(groupTitle, acctIdx, 1);
                                  }}
                                >
                                  ↓
                                </button>
                              </div>
                            )}
                            <AccountIcon account={acct} size={36} />
                            <div style={{ minWidth: 0, flex: 1 }}>
                              <div style={{ fontWeight: 700, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {acct.name}
                                {acct.mask && <span className="mono" style={{ color: 'var(--ink-muted)', fontSize: 12 }}> ··{acct.mask}</span>}
                              </div>
                              <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                                {acct.zillow_zpid ? 'Zillow' : acct.institution_name || 'Manual'} · {acct.sync_cadence}
                              </div>
                              {isCreditGroup && Number(acct.credit_limit) > 0 && (() => {
                                const limit = Number(acct.credit_limit);
                                const used = Number(acct.credit_used ?? Math.max(0, -Number(acct.current_balance || 0)));
                                const pct = acct.utilization_pct !== null && acct.utilization_pct !== undefined
                                  ? Number(acct.utilization_pct)
                                  : Math.round((used / limit) * 1000) / 10;
                                const barColor =
                                  pct >= 70
                                    ? 'var(--accent-danger)'
                                    : pct >= 30
                                      ? '#d97706'
                                      : 'var(--accent-income)';
                                return (
                                  <div style={{ marginTop: 5 }}>
                                    <div
                                      style={{
                                        height: 4,
                                        width: '100%',
                                        maxWidth: 190,
                                        borderRadius: 99,
                                        background: 'var(--border-hairline)',
                                        overflow: 'hidden',
                                      }}
                                    >
                                      <div
                                        style={{
                                          height: '100%',
                                          width: `${Math.min(100, Math.max(0, pct))}%`,
                                          background: barColor,
                                          borderRadius: 99,
                                        }}
                                      />
                                    </div>
                                    <div className="num" style={{ fontSize: 11, color: 'var(--ink-muted)', marginTop: 2 }}>
                                      {formatMoney(used, { decimals: 0 })} / {formatMoney(limit, { decimals: 0 })} · {Math.round(pct)}%
                                    </div>
                                  </div>
                                );
                              })()}
                            </div>
                            <span className={`num ${Number(acct.current_balance || 0) >= 0 ? 'amt-positive' : ''}`} style={{ fontWeight: 700, flexShrink: 0 }}>
                              {acct.current_balance !== null && acct.current_balance !== undefined
                                ? formatMoney(acct.current_balance, { decimals: 0 })
                                : '—'}
                            </span>
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
            </section>
          )}

          <section className="panel">
            <div className="panel-header">
              <h2 className="panel-title">Recent Activity</h2>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('transactions')}>
                See All
              </button>
            </div>
            {recentTxs.length === 0 ? (
              <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
                No transactions yet.
              </div>
            ) : (
              <div>
                {recentTxs.slice(0, 6).map((tx) => (
                  <SwipeableTxRow
                    key={tx.id}
                    tx={tx}
                    onOpenInspector={(t, mode) => setInspectorState({ tx: t, mode })}
                    onQuickCategorize={(t) => setQuickCatTx(t)}
                    onToggleReviewed={handleToggleReviewed}
                  />
                ))}
              </div>
            )}
          </section>
        </div>
      </div>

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
              }
              if (onRefresh) onRefresh();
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
          onSaved={onRefresh}
          onFilterReportsByMerchant={(mName) => onNavigate('reports', { search: mName })}
          notify={notify}
        />
      )}
    </>
  );
}
