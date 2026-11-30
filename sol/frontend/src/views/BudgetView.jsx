import { useState } from 'react';
import { api, formatMoney } from '../api';
import { getCategoryIcon, getGroupVisual, getMonthPacePercent } from '../categoryMeta';
import { PaceProgressBar } from '../components/Charts';
import { useConfirm } from '../components/ConfirmDialog';
import SheetModal from '../components/SheetModal';

export default function BudgetView({
  month,
  budget,
  categoriesTree,
  onRefresh,
  notify,
  onNavigate,
}) {
  const confirm = useConfirm();
  const [incomeExpanded, setIncomeExpanded] = useState(false);
  const [billsExpanded, setBillsExpanded] = useState(false);
  const [otherExpanded, setOtherExpanded] = useState(false);
  const [showNewGroupSheet, setShowNewGroupSheet] = useState(false);
  const [newGroupName, setNewGroupName] = useState('');
  const [newSubName, setNewSubName] = useState('');
  const [editingCat, setEditingCat] = useState(null);

  if (!budget) return null;

  const wf = budget.waterfall || {};
  const fmtDay = (iso) => new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  const recurringIncome = budget.income_section?.items || [];
  const receivedIncomeCount = recurringIncome.filter((i) => i.is_paid).length;
  const bills = budget.bills_section?.items || [];
  const adhocBills = budget.bills_section?.adhoc_bill_transactions || [];
  const expenseGroups = budget.expense_groups || [];
  const otherSpend = {
    total_spent: budget.other_unplanned_spending?.total_spent || 0,
    categories: budget.other_unplanned_spending?.categories || [],
  };
  const pacePct = getMonthPacePercent(month);

  const allExpenseGroups = (categoriesTree?.groups || []).filter((g) => g.section === 'expense');

  const incBasis = Math.max(1, wf.income_basis || 1);
  const pctBills = Math.min(100, ((wf.effective_bills_total || 0) / incBasis) * 100);
  const pctCats = Math.min(100 - pctBills, ((wf.total_category_planned || 0) / incBasis) * 100);
  const pctSavings = Math.max(0, 100 - pctBills - pctCats);
  const paidBillsCount = bills.filter((b) => b.is_paid).length;

  const recurringIncomeHeaderTotal =
    wf.effective_recurring_income != null
      ? wf.effective_recurring_income
      : (wf.actual_recurring_income || 0) > 0
        ? (wf.actual_recurring_income || 0) + (wf.remaining_recurring_income || 0)
        : (wf.planned_recurring_income || 0);
  const totalSpendingActual =
    wf.total_non_recurring_spent != null
      ? wf.total_non_recurring_spent
      : (wf.total_category_spent || 0) + (otherSpend.total_spent || 0);
  const actualIncome = wf.actual_income || 0;
  const totalActualSpend =
    wf.total_all_spent != null
      ? wf.total_all_spent
      : (wf.actual_bills_paid || 0) + totalSpendingActual;
  const netCashFlow =
    wf.net_cash_flow_actual != null
      ? wf.net_cash_flow_actual
      : actualIncome - totalActualSpend;

  async function saveTarget(scopeType, amountStr, extra = {}) {
    const val = parseFloat(amountStr);
    if (Number.isNaN(val) || val < 0) return;
    try {
      await api.putBudgetTarget({
        month,
        scope_type: scopeType,
        planned_amount: val,
        ...extra,
      });
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateGroup(e) {
    e.preventDefault();
    if (!newGroupName.trim()) return;
    try {
      await api.createCategoryGroup({
        name: newGroupName.trim(),
        section: 'expense',
        budget_mode: 'subcategory',
        budget_bucket: 'flex',
        include_in_budget: 1,
      });
      setNewGroupName('');
      setShowNewGroupSheet(false);
      notify('Created category group');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleAddSubFromModal(groupId) {
    if (!newSubName.trim()) return;
    try {
      await api.createCategory({
        group_id: groupId,
        name: newSubName.trim(),
        budget_bucket: 'flex',
        include_in_budget: 1,
      });
      setNewSubName('');
      notify('Added subcategory');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSaveCategoryEdit(e) {
    e.preventDefault();
    if (!editingCat) return;
    try {
      if (editingCat.kind === 'group') {
        await api.updateCategoryGroup(editingCat.id, {
          name: editingCat.name.trim(),
          icon: editingCat.icon || null,
          budget_mode: editingCat.budget_mode,
        });
      } else {
        await api.updateCategory(editingCat.id, {
          name: editingCat.name.trim(),
          icon: editingCat.icon || null,
          group_id: Number(editingCat.group_id),
        });
      }
      setEditingCat(null);
      notify('Saved changes');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteCategoryItem() {
    if (!editingCat) return;
    const ok = await confirm({
      title: `Delete "${editingCat.name}"?`,
      message: 'Existing transactions will become Uncategorized.',
      confirmLabel: 'Delete',
      danger: true,
    });
    if (!ok) return;
    try {
      if (editingCat.kind === 'group') {
        await api.deleteCategoryGroup(editingCat.id);
      } else {
        await api.deleteCategory(editingCat.id);
      }
      setEditingCat(null);
      notify(`Deleted "${editingCat.name}"`);
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function setGroupPlanVisibility(groupId, groupName, visible) {
    try {
      await api.updateCategoryGroup(groupId, { include_in_budget: visible ? 1 : 0 });
      notify(visible ? `"${groupName}" added to Plan` : `"${groupName}" hidden from Plan`);
      setEditingCat(null);
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function setCategoryPlanVisibility(cat, visible) {
    try {
      if (visible && cat.group_id) {
        await api.updateCategoryGroup(cat.group_id, { include_in_budget: 1 });
      }
      await api.updateCategory(cat.id, { include_in_budget: visible ? 1 : 0 });
      notify(visible ? `"${cat.name}" added to Plan` : `"${cat.name}" hidden from Plan`);
      setEditingCat(null);
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  const leftToBudget = wf.left_to_budget || 0;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {/* 1. Compact Monthly Summary Card */}
      <section className="panel" style={{ padding: '14px 16px' }}>
        <div className="plan-summary-grid">
          <div className="plan-metric">
            <span className="kpi-label">Income</span>
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: 2 }}>
              <span style={{ fontSize: 13, color: 'var(--ink-muted)' }}>$</span>
              <input
                key={`inc-${month}-${wf.planned_income}-${wf.income_basis}`}
                type="number"
                step="50"
                defaultValue={Math.round(wf.income_basis || wf.planned_income || wf.actual_income || 0)}
                onBlur={(e) => {
                  const shown = Math.round(wf.income_basis || wf.planned_income || wf.actual_income || 0);
                  if (Number(e.target.value) !== shown) saveTarget('income', e.target.value, { bucket_name: 'income' });
                }}
                onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                className="inline-input num"
                style={{ width: 82, fontWeight: 800, fontSize: 16, padding: '1px 4px', color: 'var(--accent-income)' }}
              />
            </div>
          </div>

          <button
            type="button"
            className="plan-metric"
            style={{ background: 'none', border: 'none', textAlign: 'left', cursor: 'pointer', padding: 0 }}
            onClick={() => onNavigate('recurring')}
          >
            <span className="kpi-label">Recurring</span>
            <span className="num" style={{ fontSize: 16, fontWeight: 800 }}>
              {formatMoney(wf.effective_bills_total || 0, { decimals: 0 })}
            </span>
          </button>

          <div className="plan-metric">
            <span className="kpi-label">Budgeted</span>
            <span className="num" style={{ fontSize: 16, fontWeight: 800 }}>
              {formatMoney(wf.total_category_planned || 0, { decimals: 0 })}
            </span>
          </div>

          <div className="plan-metric" style={{ textAlign: 'right' }}>
            <span className="kpi-label">{leftToBudget < 0 ? 'Over Plan' : 'Left to Plan'}</span>
            <span className={`num ${leftToBudget < 0 ? 'amt-over' : 'amt-positive'}`} style={{ fontSize: 16, fontWeight: 800 }}>
              {formatMoney(leftToBudget, { decimals: 0 })}
            </span>
          </div>
        </div>

        <div className="spending-plan-bar" style={{ marginTop: 10, height: 8 }}>
          <div style={{ width: `${pctBills}%`, background: 'var(--accent-fixed)', borderRadius: 999 }} title="Recurring Bills" />
          <div style={{ width: `${pctCats}%`, background: 'var(--accent-sol)', borderRadius: 999 }} title="Category Budgets" />
          <div style={{ width: `${pctSavings}%`, background: 'var(--accent-income)', borderRadius: 999 }} title="Unallocated / Savings" />
        </div>

        <div className="plan-cashflow-strip" aria-label="Actual income versus spending">
          <div className="plan-cashflow-cell">
            <span className="kpi-label">Actual Income</span>
            <span className="num amt-positive" style={{ fontSize: 14, fontWeight: 750 }}>
              +{formatMoney(actualIncome, { decimals: 0 })}
            </span>
          </div>
          <div
            className="plan-cashflow-cell"
            title={`Recurring paid ${formatMoney(wf.actual_bills_paid || 0, { decimals: 0 })} + Categories & Not in Plan ${formatMoney(totalSpendingActual, { decimals: 0 })}`}
          >
            <span className="kpi-label">Actual Spend</span>
            <span className="num" style={{ fontSize: 14, fontWeight: 750 }}>
              {formatMoney(totalActualSpend, { decimals: 0 })}
            </span>
          </div>
          <div className="plan-cashflow-cell" style={{ textAlign: 'right', alignItems: 'flex-end' }}>
            <span className="kpi-label">
              {netCashFlow >= 0 ? 'Net Cash Flow' : 'Net Deficit'}
            </span>
            <span
              className={`badge ${netCashFlow >= 0 ? 'badge-income' : 'badge-danger'} num`}
              style={{ fontSize: 12.5, fontWeight: 750, padding: '2px 8px' }}
            >
              {formatMoney(netCashFlow, { signed: true, decimals: 0 })}
            </span>
          </div>
        </div>
      </section>

      {/* 1b. Collapsible Recurring Income Strip */}
      {recurringIncome.length > 0 && (
        <section className="panel">
          <div
            style={{
              padding: '11px 16px',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: 10,
              cursor: 'pointer',
            }}
            onClick={() => setIncomeExpanded((v) => !v)}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
              <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>{incomeExpanded ? '▾' : '▸'}</span>
              <span style={{ fontWeight: 750, fontSize: 14 }}>Recurring Income</span>
              <span className="badge badge-income" style={{ fontSize: 11 }}>
                {receivedIncomeCount}/{recurringIncome.length} received
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span className="num amt-positive" style={{ fontWeight: 750, fontSize: 14 }}>
                +{formatMoney(recurringIncomeHeaderTotal, { decimals: 0 })}
              </span>
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                style={{ padding: '4px 9px', fontSize: 11.5 }}
                onClick={(e) => {
                  e.stopPropagation();
                  onNavigate('recurring');
                }}
              >
                Manage
              </button>
            </div>
          </div>

          {incomeExpanded && (
            <div style={{ borderTop: '1px solid var(--border-hairline)' }}>
              {recurringIncome.map((inc) => (
                <div
                  key={`inc-${inc.tile_key || inc.id}`}
                  className="tx-feed-row"
                  style={{ padding: '9px 16px' }}
                  onClick={() => onNavigate('recurring')}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                    <span style={{ color: inc.is_paid ? 'var(--accent-income)' : 'var(--ink-muted)', fontWeight: 800 }}>
                      {inc.is_paid ? '✓' : '○'}
                    </span>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ fontWeight: 650, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {inc.name}
                      </div>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                        {inc.is_paid ? 'Received' : 'Expected'} · {inc.occurrence_date ? fmtDay(inc.occurrence_date) : (inc.occurrence_label || 'Monthly')}
                        {inc.account_name ? ` · ${inc.account_name}` : ''}
                      </div>
                    </div>
                  </div>
                  <div className="num amt-positive" style={{ fontWeight: 750, fontSize: 13.5 }}>
                    +{formatMoney(inc.is_paid && inc.actual_paid > 0 ? inc.actual_paid : inc.planned_amount)}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* 2. Compact Collapsible Recurring Strip */}
      <section className="panel">
        <div
          style={{
            padding: '11px 16px',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 10,
            cursor: 'pointer',
          }}
          onClick={() => setBillsExpanded((v) => !v)}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0 }}>
            <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>{billsExpanded ? '▾' : '▸'}</span>
            <span style={{ fontWeight: 750, fontSize: 14 }}>Recurring Due</span>
            <span className="badge badge-neutral" style={{ fontSize: 11 }}>
              {paidBillsCount}/{bills.length} paid
            </span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span className="num" style={{ fontWeight: 750, fontSize: 14 }}>
              {formatMoney(wf.effective_bills_total || 0, { decimals: 0 })}
            </span>
            <button
              type="button"
              className="btn btn-subtle btn-sm"
              style={{ padding: '4px 9px', fontSize: 11.5 }}
              onClick={(e) => {
                e.stopPropagation();
                onNavigate('recurring');
              }}
            >
              Manage
            </button>
          </div>
        </div>

        {billsExpanded && (
          <div style={{ borderTop: '1px solid var(--border-hairline)' }}>
            {bills.length === 0 && adhocBills.length === 0 ? (
              <div style={{ padding: '12px 16px', fontSize: 12.5, color: 'var(--ink-muted)' }}>
                No recurring bills scheduled this month.
              </div>
            ) : (
              bills.map((b) => (
                <div
                  key={b.tile_key || b.id}
                  className="tx-feed-row"
                  style={{ padding: '9px 16px' }}
                  onClick={() => onNavigate('recurring')}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                    <span style={{ color: b.is_paid ? 'var(--accent-income)' : 'var(--ink-muted)', fontWeight: 800, fontSize: 12 }}>
                      {b.is_paid ? '✓' : '○'}
                    </span>
                    <span style={{ fontWeight: 600, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {b.name}
                    </span>
                    <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>{b.occurrence_date ? fmtDay(b.occurrence_date) : b.occurrence_label}</span>
                  </div>
                  <span className={`num ${b.is_paid ? 'amt-positive' : ''}`} style={{ fontWeight: 700, fontSize: 13.5 }}>
                    {formatMoney(b.is_paid ? b.actual_paid : b.planned_amount)}
                  </span>
                </div>
              ))
            )}
          </div>
        )}
      </section>

      {/* 3. Compact Category Budgets Section */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '2px 4px', gap: 8 }}>
        <span style={{ fontSize: 13, fontWeight: 750, letterSpacing: '0.01em', color: 'var(--ink-secondary)' }}>
          Spending · <span className="num">{formatMoney(totalSpendingActual, { decimals: 0 })}</span> of <span className="num">{formatMoney(wf.total_category_planned || 0, { decimals: 0 })}</span>
        </span>
        <div style={{ display: 'flex', gap: 6 }}>
          <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowNewGroupSheet(true)}>
            + Group
          </button>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => onNavigate('settings', { subTab: 'categories' })}
          >
            Manage
          </button>
        </div>
      </div>

      {expenseGroups.length === 0 && (
        <section className="panel" style={{ padding: 26, textAlign: 'center' }}>
          <h3 style={{ fontSize: 15.5, fontWeight: 750 }}>No categories in your Spending Plan</h3>
          <p style={{ fontSize: 13, color: 'var(--ink-secondary)', maxWidth: 400, margin: '6px auto 14px' }}>
            Pick which categories belong in your monthly plan, or import a CSV first.
          </p>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => onNavigate('settings', { subTab: 'categories' })}>
              Choose Categories
            </button>
            <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('checkin')}>
              Import CSV
            </button>
          </div>
        </section>
      )}

      {/* Dense, Calm Monarch-Style Group Cards */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {expenseGroups.map((group, gIdx) => {
          const isGroupMode = group.budget_mode === 'group';
          const vis = getGroupVisual(group.name, gIdx);
          const isOver = group.remaining < -0.005;

          return (
            <section key={group.id} className="panel" style={{ padding: '12px 15px' }}>
              {/* Single Compact Group Row */}
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
                <button
                  type="button"
                  onClick={() =>
                    setEditingCat({
                      kind: 'group',
                      id: group.id,
                      name: group.name,
                      icon: group.icon || vis.icon,
                      budget_mode: group.budget_mode || 'subcategory',
                    })
                  }
                  style={{
                    all: 'unset',
                    cursor: 'pointer',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                    minWidth: 0,
                    flex: 1,
                  }}
                  title="Tap to edit group, switch Group/Subcategory budget mode, or add subcategory"
                >
                  <span className="squircle-sm" style={{ background: vis.tint }}>{group.icon || vis.icon}</span>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 750, fontSize: 14.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {group.name}
                    </div>
                    <div className="num" style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                      {formatMoney(group.actual_spent, { decimals: 0 })} of {formatMoney(group.planned_amount, { decimals: 0 })}
                    </div>
                  </div>
                </button>

                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
                  {isGroupMode && (
                    <div className="budget-pill-input">
                      <span>$</span>
                      <input
                        key={`grp-${month}-${group.id}-${group.planned_amount}`}
                        type="number"
                        step="10"
                        defaultValue={group.planned_amount}
                        onBlur={(e) => saveTarget('group', e.target.value, { group_id: group.id })}
                        onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                        className="num"
                        aria-label={`${group.name} budget`}
                      />
                    </div>
                  )}

                  <div style={{ minWidth: 66, textAlign: 'right' }}>
                    <div className={`num ${isOver ? 'amt-over' : 'amt-positive'}`} style={{ fontSize: 14.5, fontWeight: 800 }}>
                      {formatMoney(Math.abs(group.remaining), { decimals: 0 })}
                    </div>
                    <div style={{ fontSize: 10, color: isOver ? 'var(--accent-danger)' : 'var(--ink-muted)', fontWeight: 700, textTransform: 'uppercase' }}>
                      {isOver ? 'over' : 'left'}
                    </div>
                  </div>
                </div>
              </div>

              {/* Thin Group Progress Bar */}
              <div style={{ marginTop: 8 }}>
                <PaceProgressBar
                  spent={group.actual_spent}
                  planned={group.planned_amount}
                  color={isOver ? 'var(--accent-danger)' : vis.color}
                  pacePct={pacePct}
                  height={5}
                />
              </div>

              {/* Ultra-Compact Subcategory Rows */}
              {group.subcategories.length > 0 && (
                <div style={{ marginTop: 10, paddingTop: 6, borderTop: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 2 }}>
                  {group.subcategories.map((sc) => {
                    const scIcon = getCategoryIcon(sc.name, group.name, sc.icon);
                    const scOver = !isGroupMode && sc.remaining < -0.005;

                    return (
                      <div key={sc.id} className="compact-sub-row">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0, flex: 1 }}>
                          <span style={{ fontSize: 14, flexShrink: 0 }}>{scIcon}</span>
                          <div style={{ minWidth: 0, flex: 1 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                              <span
                                style={{ fontWeight: 600, fontSize: 13.5, cursor: 'pointer', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                                onClick={() => onNavigate('transactions', { category_id: sc.id })}
                              >
                                {sc.name}
                              </span>
                              <button
                                type="button"
                                onClick={() =>
                                  setEditingCat({ kind: 'sub', id: sc.id, name: sc.name, icon: scIcon, group_id: group.id })
                                }
                                style={{ border: 'none', background: 'none', color: 'var(--ink-muted)', cursor: 'pointer', padding: '0 2px', fontSize: 11 }}
                                title="Edit category"
                              >
                                ✎
                              </button>
                            </div>
                            {!isGroupMode && (
                              <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 3 }}>
                                <div style={{ flex: 1, maxWidth: 130 }}>
                                  <PaceProgressBar
                                    spent={sc.actual_spent}
                                    planned={sc.planned_amount}
                                    color={scOver ? 'var(--accent-danger)' : vis.color}
                                    pacePct={pacePct}
                                    height={4}
                                  />
                                </div>
                                <span className="num" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                                  {formatMoney(sc.actual_spent, { decimals: 0 })} spent
                                </span>
                              </div>
                            )}
                          </div>
                        </div>

                        {isGroupMode ? (
                          <span className="num" style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink-secondary)' }}>
                            {formatMoney(sc.actual_spent)}
                          </span>
                        ) : (
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                            <div className="budget-pill-input">
                              <span>$</span>
                              <input
                                key={`sc-${month}-${sc.id}-${sc.planned_amount}`}
                                type="number"
                                step="5"
                                defaultValue={sc.planned_amount}
                                onBlur={(e) => saveTarget('category', e.target.value, { category_id: sc.id })}
                                onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                                className="num"
                                aria-label={`${sc.name} budget`}
                              />
                            </div>
                            <span
                              className={`num ${scOver ? 'amt-over' : 'amt-positive'}`}
                              style={{ minWidth: 54, textAlign: 'right', fontSize: 13, fontWeight: 700 }}
                            >
                              {scOver ? `-${formatMoney(Math.abs(sc.remaining), { decimals: 0 })}` : formatMoney(sc.remaining, { decimals: 0 })}
                            </span>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          );
        })}
      </div>

      {/* 4. Compact Other Spending (Not in Plan) */}
      {otherSpend.total_spent > 0 && (
        <section className="panel">
          <div
            style={{ padding: '12px 16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer' }}
            onClick={() => setOtherExpanded((v) => !v)}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 9 }}>
              <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>{otherExpanded ? '▾' : '▸'}</span>
              <div>
                <div style={{ fontWeight: 750, fontSize: 14 }}>Other Spending (Not in Plan)</div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                  {otherSpend.categories.length} hidden {otherSpend.categories.length === 1 ? 'category' : 'categories'}
                </div>
              </div>
            </div>
            <span className="num" style={{ fontSize: 14.5, fontWeight: 800 }}>
              {formatMoney(otherSpend.total_spent)}
            </span>
          </div>

          {otherExpanded && (
            <div style={{ borderTop: '1px solid var(--border-hairline)', padding: '6px 16px 10px' }}>
              {otherSpend.categories.map((oc) => (
                <div key={`other-${oc.id}`} className="compact-sub-row">
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8, minWidth: 0, flex: 1 }}>
                    <span>{getCategoryIcon(oc.name, oc.group_name, oc.icon)}</span>
                    <span
                      style={{ cursor: 'pointer', fontWeight: 600, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                      onClick={() => onNavigate('transactions', { category_id: oc.id })}
                    >
                      {oc.name}
                    </span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                    <span className="num" style={{ fontWeight: 650, fontSize: 13.5 }}>{formatMoney(oc.actual_spent)}</span>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      style={{ padding: '3px 8px', fontSize: 11.5 }}
                      onClick={() => setCategoryPlanVisibility(oc, true)}
                    >
                      + Plan
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* New Group Sheet */}
      {showNewGroupSheet && (
        <SheetModal title="New Category Group" maxWidth={440} onClose={() => setShowNewGroupSheet(false)}>
          <form onSubmit={handleCreateGroup} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div className="field">
              <label>Group Name</label>
              <input
                className="input"
                placeholder="e.g. Dining, Home, Auto"
                value={newGroupName}
                onChange={(e) => setNewGroupName(e.target.value)}
                required
                autoFocus
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setShowNewGroupSheet(false)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Create</button>
            </div>
          </form>
        </SheetModal>
      )}

      {/* Edit Category / Group Sheet */}
      {editingCat && (
        <SheetModal
          title={editingCat.kind === 'group' ? 'Edit Group' : 'Edit Category'}
          maxWidth={480}
          onClose={() => {
            setEditingCat(null);
            setNewSubName('');
          }}
        >
          <form onSubmit={handleSaveCategoryEdit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ width: 76 }}>
                <label>Icon</label>
                <input
                  className="input"
                  style={{ textAlign: 'center', fontSize: 18 }}
                  value={editingCat.icon || ''}
                  onChange={(e) => setEditingCat({ ...editingCat, icon: e.target.value })}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Name</label>
                <input
                  className="input"
                  value={editingCat.name}
                  onChange={(e) => setEditingCat({ ...editingCat, name: e.target.value })}
                  required
                />
              </div>
            </div>

            {editingCat.kind === 'group' ? (
              <>
                <div className="field">
                  <label>Budget Mode</label>
                  <div className="pill-rail">
                    <button
                      type="button"
                      className={`filter-pill ${editingCat.budget_mode === 'subcategory' ? 'active' : ''}`}
                      onClick={() => setEditingCat({ ...editingCat, budget_mode: 'subcategory' })}
                    >
                      By Category
                    </button>
                    <button
                      type="button"
                      className={`filter-pill ${editingCat.budget_mode === 'group' ? 'active' : ''}`}
                      onClick={() => setEditingCat({ ...editingCat, budget_mode: 'group' })}
                    >
                      Single Group Budget
                    </button>
                  </div>
                </div>

                <div className="field" style={{ paddingTop: 4, borderTop: '1px solid var(--border-hairline)' }}>
                  <label>Add Category to {editingCat.name}</label>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="input"
                      style={{ flex: 1 }}
                      placeholder="New category name…"
                      value={newSubName}
                      onChange={(e) => setNewSubName(e.target.value)}
                    />
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={!newSubName.trim()}
                      onClick={() => handleAddSubFromModal(editingCat.id)}
                    >
                      + Add
                    </button>
                  </div>
                </div>
              </>
            ) : (
              <div className="field">
                <label>Parent Group</label>
                <select
                  className="select"
                  value={editingCat.group_id}
                  onChange={(e) => setEditingCat({ ...editingCat, group_id: e.target.value })}
                >
                  {allExpenseGroups.map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
                </select>
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', paddingTop: 6, flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn-danger btn-sm" onClick={handleDeleteCategoryItem}>
                  Delete
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() =>
                    editingCat.kind === 'group'
                      ? setGroupPlanVisibility(editingCat.id, editingCat.name, false)
                      : setCategoryPlanVisibility(editingCat, false)
                  }
                >
                  Hide from Plan
                </button>
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" onClick={() => setEditingCat(null)}>Cancel</button>
                <button type="submit" className="btn btn-primary">Save</button>
              </div>
            </div>
          </form>
        </SheetModal>
      )}
    </div>
  );
}
