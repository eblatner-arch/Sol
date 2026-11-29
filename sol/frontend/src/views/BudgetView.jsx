import { useState } from 'react';
import { api, formatMoney } from '../api';
import { getCategoryIcon, getGroupVisual, getMonthPacePercent } from '../categoryMeta';
import { PaceProgressBar } from '../components/Charts';

export default function BudgetView({
  month,
  budget,
  categoriesTree,
  accounts,
  onRefresh,
  notify,
  onNavigate,
}) {
  const [billsExpanded, setBillsExpanded] = useState(true);
  const [showAddBill, setShowAddBill] = useState(false);
  const [editingBill, setEditingBill] = useState(null);
  const [billForm, setBillForm] = useState({
    name: '',
    expected_amount: '',
    due_day: '1',
    category_id: '',
    account_id: '',
    match_merchant_regex: '',
    is_subscription: 0,
  });

  const [newGroupName, setNewGroupName] = useState('');
  const [addingSubToGroup, setAddingSubToGroup] = useState(null);
  const [newSubName, setNewSubName] = useState('');
  const [editingCat, setEditingCat] = useState(null);
  const [otherExpanded, setOtherExpanded] = useState(false);

  if (!budget) return null;

  const wf = budget.waterfall || {};
  const bills = budget.bills_section?.items || [];
  const adhocBills = budget.bills_section?.adhoc_bill_transactions || [];
  const expenseGroups = budget.expense_groups || [];
  const otherSpend = {
    total_spent: budget.other_unplanned_spending?.total_spent || 0,
    categories: budget.other_unplanned_spending?.categories || [],
  };
  const pacePct = getMonthPacePercent(month);

  const allExpenseCats = (categoriesTree?.groups || [])
    .filter((g) => g.section === 'expense')
    .flatMap((g) => g.subcategories.map((sc) => ({ ...sc, groupName: g.name })));

  const incBasis = Math.max(1, wf.income_basis || 1);
  const pctBills = Math.min(100, ((wf.effective_bills_total || 0) / incBasis) * 100);
  const pctFixed = Math.min(100 - pctBills, ((wf.fixed_categories_planned || 0) / incBasis) * 100);
  const pctFlex = Math.min(100 - pctBills - pctFixed, ((wf.flex_pool_planned || 0) / incBasis) * 100);
  const pctSavings = Math.max(0, 100 - pctBills - pctFixed - pctFlex);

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

  async function toggleGroupMode(group, desiredMode) {
    if (group.budget_mode === desiredMode) return;
    try {
      await api.updateCategoryGroup(group.id, { budget_mode: desiredMode });
      notify(`"${group.name}" switched to ${desiredMode === 'group' ? 'Group Budget' : 'Subcategory Budgets'}`);
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleGroupBucket(group) {
    const nextBucket = group.budget_bucket === 'fixed' ? 'flex' : 'fixed';
    try {
      await api.updateCategoryGroup(group.id, { budget_bucket: nextBucket });
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleSubcategoryBucket(sub) {
    const nextBucket = sub.budget_bucket === 'fixed' ? 'flex' : 'fixed';
    try {
      await api.updateCategory(sub.id, { budget_bucket: nextBucket });
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateBill(e) {
    e.preventDefault();
    if (!billForm.name.trim() || !billForm.expected_amount) return;
    try {
      const res = await api.createBill({
        name: billForm.name.trim(),
        expected_amount: parseFloat(billForm.expected_amount),
        due_day: parseInt(billForm.due_day || '1', 10),
        category_id: billForm.category_id ? parseInt(billForm.category_id, 10) : null,
        account_id: billForm.account_id ? parseInt(billForm.account_id, 10) : null,
        match_merchant_regex: billForm.match_merchant_regex.trim() || null,
        is_subscription: Number(billForm.is_subscription),
        apply_retroactive: true,
      });
      setBillForm({
        name: '',
        expected_amount: '',
        due_day: '1',
        category_id: '',
        account_id: '',
        match_merchant_regex: '',
        is_subscription: 0,
      });
      setShowAddBill(false);
      notify(
        res.retroactive_updated > 0
          ? `Added bill & auto-linked ${res.retroactive_updated} matching transaction(s)`
          : 'Added recurring bill / subscription'
      );
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSaveBillEdit(e) {
    e.preventDefault();
    if (!editingBill) return;
    try {
      await api.updateBill(editingBill.id, {
        name: editingBill.name.trim(),
        expected_amount: parseFloat(editingBill.expected_amount),
        due_day: parseInt(editingBill.due_day || '1', 10),
        category_id: editingBill.category_id ? parseInt(editingBill.category_id, 10) : null,
        clear_category: editingBill.category_id === '',
        account_id: editingBill.account_id ? parseInt(editingBill.account_id, 10) : null,
        clear_account: editingBill.account_id === '',
        match_merchant_regex: editingBill.match_merchant_regex || '',
        is_subscription: Number(editingBill.is_subscription),
      });
      setEditingBill(null);
      notify('Updated recurring bill / subscription');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteBill(bill) {
    if (!window.confirm(`Remove "${bill.name}" from Top Bills & Subscriptions?`)) return;
    try {
      await api.deleteBill(bill.id);
      setEditingBill(null);
      notify(`Removed "${bill.name}"`);
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function setGroupPlanVisibility(groupId, groupName, visible) {
    try {
      await api.updateCategoryGroup(groupId, { include_in_budget: visible ? 1 : 0 });
      notify(visible ? `"${groupName}" added to Spending Plan` : `"${groupName}" hidden from Spending Plan (still in reports)`);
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
      notify(visible ? `"${cat.name}" added to Spending Plan` : `"${cat.name}" hidden from Spending Plan (still in reports)`);
      setEditingCat(null);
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
        budget_mode: 'group',
        budget_bucket: 'flex',
      });
      setNewGroupName('');
      notify('Created category group');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateSubcategory(e, groupId) {
    e.preventDefault();
    if (!newSubName.trim()) return;
    try {
      await api.createCategory({
        group_id: groupId,
        name: newSubName.trim(),
        budget_bucket: 'flex',
      });
      setNewSubName('');
      setAddingSubToGroup(null);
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
        });
      } else {
        await api.updateCategory(editingCat.id, {
          name: editingCat.name.trim(),
          icon: editingCat.icon || null,
          group_id: Number(editingCat.group_id),
        });
      }
      setEditingCat(null);
      notify('Updated category');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteCategoryItem() {
    if (!editingCat) return;
    if (!window.confirm(`Delete "${editingCat.name}"?`)) return;
    try {
      if (editingCat.kind === 'group') await api.deleteCategoryGroup(editingCat.id);
      else await api.deleteCategory(editingCat.id);
      setEditingCat(null);
      notify('Deleted');
      await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  const paidCount = bills.filter((b) => b.is_paid).length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* 1. Multi-Segment Spending Plan Hero Card */}
      <section className="panel" aria-label="Monthly spending plan waterfall">
        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 14 }}>
            <div>
              <div className="kpi-label">Available After Top Bills &amp; Subscriptions</div>
              <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, marginTop: 4 }}>
                <span className={`num ${wf.available_after_bills >= 0 ? 'amt-positive' : 'amt-over'}`} style={{ fontSize: 30, fontWeight: 800, letterSpacing: '-0.03em' }}>
                  {formatMoney(wf.available_after_bills, { decimals: 0 })}
                </span>
                <span style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>
                  left from <span className="num">{formatMoney(wf.income_basis, { decimals: 0 })}</span> income
                </span>
              </div>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: 8, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', padding: '6px 12px', borderRadius: 12 }}>
              <span style={{ fontSize: 12.5, fontWeight: 600, color: 'var(--ink-secondary)' }}>Planned Income: $</span>
              <input
                id="input-planned-income"
                key={`inc-${month}-${wf.income_basis}`}
                type="number"
                step="50"
                defaultValue={wf.income_basis}
                onBlur={(e) => saveTarget('income', e.target.value, { bucket_name: 'income' })}
                onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                className="inline-input num amt-positive"
                style={{ width: 96, textAlign: 'right', fontWeight: 700, fontSize: 15 }}
              />
            </div>
          </div>

          <div className="spending-plan-bar">
            <div style={{ width: `${pctBills}%`, background: 'var(--accent-fixed)', borderRadius: 999 }} title="Top Bills & Subs" />
            <div style={{ width: `${pctFixed}%`, background: '#10b981', borderRadius: 999 }} title="Fixed Categories" />
            <div style={{ width: `${pctFlex}%`, background: 'var(--accent-flex)', borderRadius: 999 }} title="Flex Categories" />
            <div style={{ width: `${pctSavings}%`, background: 'var(--accent-income)', opacity: 0.45, borderRadius: 999 }} title="Left to Save" />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10, fontSize: 12.5 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-fixed)' }} />
              <span style={{ color: 'var(--ink-secondary)' }}>
                Top Bills: <strong className="num" style={{ color: 'var(--ink-primary)' }}>{formatMoney(wf.effective_bills_total, { decimals: 0 })}</strong>
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ width: 10, height: 10, borderRadius: 99, background: '#10b981' }} />
              <span style={{ color: 'var(--ink-secondary)' }}>
                Fixed Cats: <strong className="num" style={{ color: 'var(--ink-primary)' }}>{formatMoney(wf.fixed_categories_planned, { decimals: 0 })}</strong>
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-flex)' }} />
              <span style={{ color: 'var(--ink-secondary)' }}>
                Flex Cats: <strong className="num" style={{ color: 'var(--ink-primary)' }}>{formatMoney(wf.flex_pool_planned, { decimals: 0 })}</strong>
              </span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-income)' }} />
              <span style={{ color: 'var(--ink-secondary)' }}>
                Unallocated / Save: <strong className="num amt-positive">{formatMoney(wf.left_to_budget, { decimals: 0 })}</strong>
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* 2. TOP SECTION: Fixed Bills & Subscriptions (Tap any Bill to Edit!) */}
      <section className="panel">
        <div className="panel-header">
          <div
            style={{ display: 'flex', alignItems: 'center', gap: 12, cursor: 'pointer' }}
            onClick={() => setBillsExpanded((v) => !v)}
          >
            <span className="squircle-icon" style={{ background: 'var(--accent-fixed-soft)' }}>📅</span>
            <div>
              <h2 className="panel-title">
                Top Bills &amp; Subscriptions ({paidCount}/{bills.length} paid) {billsExpanded ? '▾' : '▸'}
              </h2>
              <p className="panel-subtitle">
                Subtracted from income above · Excluded from category bars below, yet counted in <strong>Reports</strong>
              </p>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <span className="num" style={{ fontWeight: 700, fontSize: 14 }}>
              {formatMoney(wf.actual_bills_paid)} / {formatMoney(wf.planned_bills_total)}
            </span>
            <button
              id="btn-toggle-add-bill"
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => setShowAddBill((v) => !v)}
            >
              {showAddBill ? 'Close' : '+ Bill / Sub'}
            </button>
          </div>
        </div>

        {showAddBill && (
          <form
            onSubmit={handleCreateBill}
            style={{ padding: 18, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)' }}
          >
            <div className="form-grid">
              <div className="field">
                <label>Bill / Sub Name</label>
                <input
                  className="input"
                  placeholder="e.g. Netflix, Mortgage, Electric"
                  value={billForm.name}
                  onChange={(e) => setBillForm({ ...billForm, name: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Expected Monthly ($)</label>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  placeholder="15.99"
                  value={billForm.expected_amount}
                  onChange={(e) => setBillForm({ ...billForm, expected_amount: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Due Day (1–31)</label>
                <input
                  type="number"
                  min="1"
                  max="31"
                  className="input num"
                  value={billForm.due_day}
                  onChange={(e) => setBillForm({ ...billForm, due_day: e.target.value })}
                />
              </div>
              <div className="field">
                <label>Type</label>
                <select
                  className="select"
                  value={billForm.is_subscription}
                  onChange={(e) => setBillForm({ ...billForm, is_subscription: Number(e.target.value) })}
                >
                  <option value={0}>Fixed Bill</option>
                  <option value={1}>Subscription</option>
                </select>
              </div>
              <div className="field">
                <label>Report Category</label>
                <select
                  className="select"
                  value={billForm.category_id}
                  onChange={(e) => setBillForm({ ...billForm, category_id: e.target.value })}
                >
                  <option value="">Select subcategory…</option>
                  {allExpenseCats.map((c) => (
                    <option key={c.id} value={c.id}>{c.groupName} › {c.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Account (Optional)</label>
                <select
                  className="select"
                  value={billForm.account_id}
                  onChange={(e) => setBillForm({ ...billForm, account_id: e.target.value })}
                >
                  <option value="">Any account</option>
                  {(accounts || []).map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Auto-Match Regex</label>
                <input
                  className="input mono"
                  placeholder="e.g. NETFLIX"
                  value={billForm.match_merchant_regex}
                  onChange={(e) => setBillForm({ ...billForm, match_merchant_regex: e.target.value })}
                />
              </div>
            </div>
            <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setShowAddBill(false)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Save Bill / Sub</button>
            </div>
          </form>
        )}

        {billsExpanded && (
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Bill / Subscription</th>
                  <th>Report Category</th>
                  <th className="right">Planned ($)</th>
                  <th className="right">Actual Paid</th>
                  <th className="right">Edit</th>
                </tr>
              </thead>
              <tbody>
                {bills.length === 0 && adhocBills.length === 0 && (
                  <tr>
                    <td colSpan={6} style={{ textAlign: 'center', color: 'var(--ink-muted)', padding: 24 }}>
                      No recurring bills or subscriptions configured yet.
                    </td>
                  </tr>
                )}
                {bills.map((b) => (
                  <tr key={b.id}>
                    <td>
                      {b.is_paid ? (
                        <span className="badge badge-income">✓ Paid {b.paid_date?.slice(5)}</span>
                      ) : (
                        <span className="badge badge-neutral">Due {b.due_day}th</span>
                      )}
                    </td>
                    <td>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span className="squircle-sm" style={{ background: 'var(--bg-subtle)' }}>
                          {getCategoryIcon(b.category_name || b.name, b.category_group_name || '', b.category_icon)}
                        </span>
                        <div>
                          <span style={{ fontWeight: 700 }}>{b.name}</span>{' '}
                          <span className={`badge ${b.is_subscription ? 'badge-flex' : 'badge-fixed'}`}>
                            {b.is_subscription ? 'Sub' : 'Bill'}
                          </span>
                        </div>
                      </div>
                    </td>
                    <td>
                      {b.category_name ? (
                        <span className="badge badge-neutral">
                          {b.category_group_name} › {b.category_name}
                        </span>
                      ) : (
                        <span style={{ color: 'var(--ink-muted)' }}>—</span>
                      )}
                    </td>
                    <td className="right" style={{ width: 120 }}>
                      <input
                        key={`bill-${month}-${b.id}-${b.planned_amount}`}
                        type="number"
                        step="0.01"
                        defaultValue={b.planned_amount}
                        onBlur={(e) => saveTarget('bill', e.target.value, { bill_id: b.id })}
                        onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                        className="inline-input num"
                        style={{ textAlign: 'right', fontWeight: 700 }}
                      />
                    </td>
                    <td className="right num" style={{ fontWeight: b.is_paid ? 700 : 400 }}>
                      {b.is_paid ? formatMoney(b.actual_paid) : '—'}
                    </td>
                    <td className="right">
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm"
                        onClick={() =>
                          setEditingBill({
                            id: b.id,
                            name: b.name,
                            expected_amount: b.expected_amount,
                            due_day: b.due_day || 1,
                            category_id: b.category_id || '',
                            account_id: b.account_id || '',
                            match_merchant_regex: b.match_merchant_regex || '',
                            is_subscription: b.is_subscription ? 1 : 0,
                          })
                        }
                      >
                        Edit
                      </button>
                    </td>
                  </tr>
                ))}
                {adhocBills.map((tx) => (
                  <tr key={`adhoc-${tx.id}`}>
                    <td><span className="badge badge-income">✓ Flagged Tx</span></td>
                    <td style={{ fontWeight: 700 }}>{tx.merchant_clean || tx.merchant_raw}</td>
                    <td>
                      <span className="badge badge-neutral">
                        {tx.category_name ? `${tx.category_group_name} › ${tx.category_name}` : 'Uncategorized'}
                      </span>
                    </td>
                    <td className="right num">{formatMoney(Math.abs(tx.amount))}</td>
                    <td className="right num">{formatMoney(Math.abs(tx.amount))}</td>
                    <td className="right">
                      <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('transactions', { bucket: 'bills' })}>
                        View
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 3. LOWER SECTION: Category Group Cards */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12, padding: '2px 4px' }}>
        <div>
          <h2 style={{ fontSize: 16, fontWeight: 800 }}>Category &amp; Group Budgets (Non-Bill Spending)</h2>
          <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
            Toggle <strong>Group</strong> vs <strong>Subcats</strong> · Click ✎ to rename, move, or hide a category from the plan
          </p>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <form onSubmit={handleCreateGroup} style={{ display: 'flex', gap: 6 }}>
            <input
              className="input"
              style={{ padding: '6px 10px', fontSize: 12.5, width: 160 }}
              placeholder="New group…"
              value={newGroupName}
              onChange={(e) => setNewGroupName(e.target.value)}
            />
            <button type="submit" className="btn btn-sm">+ Add</button>
          </form>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => onNavigate('settings', { subTab: 'categories' })}
          >
            🗂️ Manage Categories
          </button>
        </div>
      </div>

      {expenseGroups.length === 0 && (
        <section className="panel" style={{ padding: 24, textAlign: 'center' }}>
          <div style={{ fontSize: 30 }}>🗂️</div>
          <h3 style={{ fontSize: 16, fontWeight: 800, marginTop: 6 }}>No categories in your Spending Plan yet</h3>
          <p style={{ fontSize: 13, color: 'var(--ink-secondary)', maxWidth: 460, margin: '6px auto 14px' }}>
            Import a Monarch, Simplifi, or bank CSV to pull in your categories, then choose which ones belong in the
            plan. Everything else still shows up in transactions and reports.
          </p>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => onNavigate('settings', { subTab: 'categories' })}>
              Choose Plan Categories
            </button>
            <button type="button" className="btn btn-subtle btn-sm" onClick={() => onNavigate('checkin')}>
              Import CSV
            </button>
          </div>
        </section>
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {expenseGroups.map((group, gIdx) => {
          const isGroupMode = group.budget_mode === 'group';
          const vis = getGroupVisual(group.name, gIdx);
          const isOver = group.planned_amount > 0 && group.actual_spent > group.planned_amount;

          return (
            <section key={group.id} className="budget-group-block">
              <div className="budget-group-top">
                <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
                  <span className="squircle-icon" style={{ background: vis.tint }}>{group.icon || vis.icon}</span>
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <h3 style={{ fontSize: 16, fontWeight: 800 }}>{group.name}</h3>
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm"
                        style={{ padding: '2px 6px', fontSize: 11 }}
                        onClick={() =>
                          setEditingCat({ kind: 'group', id: group.id, name: group.name, icon: group.icon || vis.icon })
                        }
                        title="Rename or edit group icon"
                      >
                        ✎
                      </button>
                    </div>
                    <div className="num" style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                      {formatMoney(group.actual_spent)} spent of {formatMoney(group.planned_amount)}
                    </div>
                  </div>

                  <div className="segmented">
                    <button
                      type="button"
                      className={isGroupMode ? 'active' : ''}
                      onClick={() => toggleGroupMode(group, 'group')}
                    >
                      Group
                    </button>
                    <button
                      type="button"
                      className={!isGroupMode ? 'active' : ''}
                      onClick={() => toggleGroupMode(group, 'subcategory')}
                    >
                      Subcats
                    </button>
                  </div>

                  {isGroupMode && (
                    <button
                      type="button"
                      className={`badge ${group.budget_bucket === 'fixed' ? 'badge-fixed' : 'badge-flex'}`}
                      style={{ border: 'none', cursor: 'pointer' }}
                      onClick={() => toggleGroupBucket(group)}
                    >
                      {group.budget_bucket === 'fixed' ? 'Fixed ↻' : 'Flex ↻'}
                    </button>
                  )}

                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    onClick={() => setAddingSubToGroup(addingSubToGroup === group.id ? null : group.id)}
                  >
                    + Subcat
                  </button>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: 18 }}>
                  {isGroupMode && (
                    <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                      <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>Budget $</span>
                      <input
                        key={`grp-${month}-${group.id}-${group.planned_amount}`}
                        type="number"
                        step="10"
                        defaultValue={group.planned_amount}
                        onBlur={(e) => saveTarget('group', e.target.value, { group_id: group.id })}
                        onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                        className="inline-input num"
                        style={{ width: 84, textAlign: 'right', fontWeight: 700 }}
                      />
                    </div>
                  )}

                  <div style={{ minWidth: 96, textAlign: 'right' }}>
                    <div className={`num ${isOver ? 'amt-over' : 'amt-positive'}`} style={{ fontSize: 16, fontWeight: 800 }}>
                      {formatMoney(group.remaining, { decimals: 0 })}
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--ink-muted)', fontWeight: 600 }}>
                      {isOver ? 'OVER' : 'LEFT'}
                    </div>
                  </div>
                </div>
              </div>

              <div style={{ marginTop: 12 }}>
                <PaceProgressBar
                  spent={group.actual_spent}
                  planned={group.planned_amount}
                  color={vis.color}
                  pacePct={pacePct}
                />
              </div>

              {addingSubToGroup === group.id && (
                <form
                  onSubmit={(e) => handleCreateSubcategory(e, group.id)}
                  style={{ marginTop: 12, display: 'flex', gap: 8, alignItems: 'center' }}
                >
                  <input
                    className="input"
                    style={{ padding: '5px 10px', fontSize: 12.5 }}
                    placeholder={`New subcategory in ${group.name}…`}
                    value={newSubName}
                    onChange={(e) => setNewSubName(e.target.value)}
                    autoFocus
                  />
                  <button type="submit" className="btn btn-primary btn-sm">Add</button>
                  <button type="button" className="btn btn-subtle btn-sm" onClick={() => setAddingSubToGroup(null)}>
                    Cancel
                  </button>
                </form>
              )}

              {group.subcategories.length > 0 && (
                <div className="budget-sub-list">
                  {group.subcategories.map((sc) => {
                    const scIcon = getCategoryIcon(sc.name, group.name, sc.icon);
                    const scOver = !isGroupMode && sc.planned_amount > 0 && sc.actual_spent > sc.planned_amount;

                    if (isGroupMode) {
                      return (
                        <div
                          key={sc.id}
                          style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13 }}
                        >
                          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                            <span>{scIcon}</span>
                            <span
                              style={{ cursor: 'pointer', fontWeight: 600 }}
                              onClick={() => onNavigate('transactions', { category_id: sc.id })}
                            >
                              {sc.name}
                            </span>
                            <button
                              type="button"
                              className="btn btn-subtle btn-sm"
                              style={{ padding: '1px 5px', fontSize: 10.5 }}
                              onClick={() =>
                                setEditingCat({ kind: 'sub', id: sc.id, name: sc.name, icon: scIcon, group_id: group.id })
                              }
                            >
                              ✎
                            </button>
                          </div>
                          <span className="num" style={{ color: 'var(--ink-secondary)', fontWeight: 600 }}>
                            {formatMoney(sc.actual_spent)}
                          </span>
                        </div>
                      );
                    }

                    return (
                      <div key={sc.id} className="budget-sub-row">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                          <span>{scIcon}</span>
                          <span
                            style={{ fontWeight: 600, cursor: 'pointer' }}
                            onClick={() => onNavigate('transactions', { category_id: sc.id })}
                          >
                            {sc.name}
                          </span>
                          <button
                            type="button"
                            className="btn btn-subtle btn-sm"
                            style={{ padding: '1px 5px', fontSize: 10.5 }}
                            onClick={() =>
                              setEditingCat({ kind: 'sub', id: sc.id, name: sc.name, icon: scIcon, group_id: group.id })
                            }
                          >
                            ✎
                          </button>
                        </div>

                        <button
                          type="button"
                          className={`badge ${sc.budget_bucket === 'fixed' ? 'badge-fixed' : 'badge-flex'}`}
                          style={{ border: 'none', cursor: 'pointer' }}
                          onClick={() => toggleSubcategoryBucket(sc)}
                        >
                          {sc.budget_bucket === 'fixed' ? 'Fixed ↻' : 'Flex ↻'}
                        </button>

                        <PaceProgressBar
                          spent={sc.actual_spent}
                          planned={sc.planned_amount}
                          color={vis.color}
                          pacePct={pacePct}
                        />

                        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end', gap: 3 }}>
                          <span className="mono" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>$</span>
                          <input
                            key={`sc-${month}-${sc.id}-${sc.planned_amount}`}
                            type="number"
                            step="5"
                            defaultValue={sc.planned_amount}
                            onBlur={(e) => saveTarget('category', e.target.value, { category_id: sc.id })}
                            onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
                            className="inline-input num"
                            style={{ width: 76, textAlign: 'right', fontWeight: 700 }}
                          />
                        </div>

                        <div className={`num ${scOver ? 'amt-over' : ''}`} style={{ textAlign: 'right', fontWeight: 600 }}>
                          {formatMoney(sc.actual_spent)}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          );
        })}
      </div>

      {otherSpend.total_spent > 0 && (
        <section className="budget-group-block">
          <button
            type="button"
            onClick={() => setOtherExpanded((v) => !v)}
            style={{
              all: 'unset',
              cursor: 'pointer',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              width: '100%',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              <span className="squircle-icon" style={{ background: 'var(--surface-sunken, #f1f3f5)' }}>📦</span>
              <div>
                <h3 style={{ fontSize: 16, fontWeight: 800 }}>Other Spending (Not in Plan)</h3>
                <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
                  {otherSpend.categories.length} hidden {otherSpend.categories.length === 1 ? 'category' : 'categories'} with
                  spending this month
                </div>
              </div>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <span className="num" style={{ fontSize: 16, fontWeight: 800 }}>{formatMoney(otherSpend.total_spent)}</span>
              <span style={{ color: 'var(--ink-muted)' }}>{otherExpanded ? '▾' : '▸'}</span>
            </div>
          </button>

          {otherExpanded && (
            <div className="budget-sub-list">
              {otherSpend.categories.map((oc) => (
                <div
                  key={`other-${oc.id}`}
                  style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, fontSize: 13 }}
                >
                  <div style={{ display: 'inline-flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
                    <span>{getCategoryIcon(oc.name, oc.group_name, oc.icon)}</span>
                    <span
                      style={{ cursor: 'pointer', fontWeight: 600 }}
                      onClick={() => onNavigate('transactions', { category_id: oc.id })}
                    >
                      {oc.name}
                    </span>
                    <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>{oc.group_name}</span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                    <span className="num" style={{ fontWeight: 600 }}>{formatMoney(oc.actual_spent)}</span>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      style={{ padding: '2px 8px', fontSize: 11.5 }}
                      onClick={() => setCategoryPlanVisibility(oc, true)}
                    >
                      + Add to Plan
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {/* Edit Recurring Bill Modal */}
      {editingBill && (
        <div className="modal-backdrop" onClick={() => setEditingBill(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="panel-header">
              <h2 className="panel-title">Edit Recurring Bill / Subscription</h2>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setEditingBill(null)}>✕</button>
            </div>
            <form onSubmit={handleSaveBillEdit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="form-grid">
                <div className="field">
                  <label>Name</label>
                  <input
                    className="input"
                    value={editingBill.name}
                    onChange={(e) => setEditingBill({ ...editingBill, name: e.target.value })}
                    required
                  />
                </div>
                <div className="field">
                  <label>Expected Monthly ($)</label>
                  <input
                    type="number"
                    step="0.01"
                    className="input num"
                    value={editingBill.expected_amount}
                    onChange={(e) => setEditingBill({ ...editingBill, expected_amount: e.target.value })}
                    required
                  />
                </div>
                <div className="field">
                  <label>Due Day</label>
                  <input
                    type="number"
                    min="1"
                    max="31"
                    className="input num"
                    value={editingBill.due_day}
                    onChange={(e) => setEditingBill({ ...editingBill, due_day: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Type</label>
                  <select
                    className="select"
                    value={editingBill.is_subscription}
                    onChange={(e) => setEditingBill({ ...editingBill, is_subscription: Number(e.target.value) })}
                  >
                    <option value={0}>Fixed Bill</option>
                    <option value={1}>Subscription</option>
                  </select>
                </div>
                <div className="field">
                  <label>Report Category</label>
                  <select
                    className="select"
                    value={editingBill.category_id}
                    onChange={(e) => setEditingBill({ ...editingBill, category_id: e.target.value })}
                  >
                    <option value="">None</option>
                    {allExpenseCats.map((c) => (
                      <option key={c.id} value={c.id}>{c.groupName} › {c.name}</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>Auto-Match Regex</label>
                  <input
                    className="input mono"
                    value={editingBill.match_merchant_regex}
                    onChange={(e) => setEditingBill({ ...editingBill, match_merchant_regex: e.target.value })}
                  />
                </div>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingTop: 6 }}>
                <button type="button" className="btn btn-danger btn-sm" onClick={() => handleDeleteBill(editingBill)}>
                  Delete Bill
                </button>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button type="button" className="btn btn-subtle" onClick={() => setEditingBill(null)}>Cancel</button>
                  <button type="submit" className="btn btn-primary">Save Bill</button>
                </div>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Edit Category / Group Modal */}
      {editingCat && (
        <div className="modal-backdrop" onClick={() => setEditingCat(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="panel-header">
              <h2 className="panel-title">Edit {editingCat.kind === 'group' ? 'Category Group' : 'Subcategory'}</h2>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setEditingCat(null)}>✕</button>
            </div>
            <form onSubmit={handleSaveCategoryEdit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div className="form-grid">
                <div className="field">
                  <label>Icon / Emoji</label>
                  <input
                    className="input"
                    value={editingCat.icon || ''}
                    onChange={(e) => setEditingCat({ ...editingCat, icon: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Name</label>
                  <input
                    className="input"
                    value={editingCat.name}
                    onChange={(e) => setEditingCat({ ...editingCat, name: e.target.value })}
                    required
                  />
                </div>
                {editingCat.kind === 'sub' && (
                  <div className="field">
                    <label>Parent Group</label>
                    <select
                      className="select"
                      value={editingCat.group_id}
                      onChange={(e) => setEditingCat({ ...editingCat, group_id: e.target.value })}
                    >
                      {expenseGroups.map((g) => (
                        <option key={g.id} value={g.id}>{g.name}</option>
                      ))}
                    </select>
                  </div>
                )}
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', paddingTop: 6 }}>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button type="button" className="btn btn-danger btn-sm" onClick={handleDeleteCategoryItem}>
                    Delete
                  </button>
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    title="Keep it for transactions & reports, but remove it from the Spending Plan"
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
          </div>
        </div>
      )}
    </div>
  );
}
