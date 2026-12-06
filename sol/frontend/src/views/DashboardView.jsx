import { useState } from 'react';
import { api, formatMoney } from '../api';
import {
  getDaysRemainingInMonth,
  getGroupVisual,
  getMonthPacePercent,
} from '../categoryMeta';
import AccountsPanel from '../components/AccountsPanel';
import { CategoryPickerSheet } from '../components/CategoryPicker';
import { NetWorthChart, PaceProgressBar } from '../components/Charts';
import SwipeableTxRow from '../components/SwipeableTxRow';
import TransactionInspector from '../components/TransactionInspector';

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

  if (!dashboard) return null;

  const {
    month,
    budget,
    net_worth: netWorth,
    accounts = [],
    account_group_order: serverGroupOrder,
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

  const paidBillsCount = billItems.filter((b) => b.is_paid).length;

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

          <AccountsPanel
            accounts={accounts}
            serverGroupOrder={serverGroupOrder}
            onNavigate={onNavigate}
            onRefresh={onRefresh}
            notify={notify}
          />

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
