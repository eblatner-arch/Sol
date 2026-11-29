import { useState } from 'react';
import { api } from '../api';
import { getCategoryIcon, getGroupVisual } from '../categoryMeta';

export default function CategoriesManagerPanel({
  categoriesTree,
  onDataChanged,
  notify,
}) {
  const groups = categoriesTree?.groups || [];
  const allCats = categoriesTree?.categories || [];

  const [search, setSearch] = useState('');
  const [filterMode, setFilterMode] = useState('all'); // 'all' | 'in_plan' | 'excluded_plan' | 'non_expense'

  const [newGroup, setNewGroup] = useState({
    name: '',
    icon: '📁',
    section: 'expense',
    budget_mode: 'subcategory',
    budget_bucket: 'flex',
    include_in_budget: 1,
  });

  const [newCat, setNewCat] = useState({
    group_id: '',
    name: '',
    icon: '🏷️',
    budget_bucket: 'flex',
    include_in_budget: 1,
  });

  const [editingItem, setEditingItem] = useState(null);

  const expenseCats = allCats.filter((c) => c.budget_bucket === 'flex' || c.budget_bucket === 'fixed');
  const groupMap = Object.fromEntries(groups.map((g) => [g.id, g]));
  const inPlanCount = expenseCats.filter((c) => {
    const g = groupMap[c.group_id];
    return Boolean(c.include_in_budget ?? 1) && Boolean(g ? (g.include_in_budget ?? 1) : 1);
  }).length;
  const excludedPlanCount = Math.max(0, expenseCats.length - inPlanCount);

  async function handleDeleteAll() {
    if (
      !window.confirm(
        `Delete ALL ${allCats.length} categories and ${groups.length} groups?\n\nYour transactions will remain intact (marked Uncategorized) so you can pull categories directly from a Monarch / Simplifi CSV import or build fresh.`
      )
    ) {
      return;
    }
    try {
      const res = await api.deleteAllCategories();
      notify(`Deleted ${res.deleted_categories} categories and ${res.deleted_groups} groups`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSeedDefaults() {
    try {
      const res = await api.seedDefaultCategories(1);
      notify(`Loaded ${res.categories_created} starter categories across ${res.groups_created} groups`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleBulkVisibility(includeInBudget, onlyWithTargets = false) {
    try {
      await api.bulkCategoryBudgetVisibility({
        include_in_budget: includeInBudget,
        only_with_targets: onlyWithTargets,
      });
      notify(
        onlyWithTargets
          ? 'Kept only categories with > $0 planned targets in Spending Plan'
          : includeInBudget
            ? 'Included all expense categories in Spending Plan'
            : 'Cleared all categories from Spending Plan (still active in Reports & Transactions)'
      );
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateGroup(e) {
    e.preventDefault();
    if (!newGroup.name.trim()) return;
    try {
      const bucket =
        newGroup.section === 'income'
          ? 'income'
          : newGroup.section === 'transfer'
            ? 'transfer'
            : newGroup.section === 'ignored'
              ? 'ignored'
              : newGroup.budget_bucket;
      await api.createCategoryGroup({
        name: newGroup.name.trim(),
        icon: newGroup.icon || '📁',
        section: newGroup.section,
        budget_mode: newGroup.budget_mode,
        budget_bucket: bucket,
        include_in_budget: newGroup.section === 'expense' ? Number(newGroup.include_in_budget) : 0,
      });
      setNewGroup({ ...newGroup, name: '' });
      notify('Created category group');
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateCategory(e) {
    e.preventDefault();
    const gid = Number(newCat.group_id || groups[0]?.id || 0);
    if (!gid || !newCat.name.trim()) return;
    try {
      await api.createCategory({
        group_id: gid,
        name: newCat.name.trim(),
        icon: newCat.icon || '🏷️',
        budget_bucket: newCat.budget_bucket,
        include_in_budget:
          newCat.budget_bucket === 'flex' || newCat.budget_bucket === 'fixed'
            ? Number(newCat.include_in_budget)
            : 0,
      });
      setNewCat({ ...newCat, name: '' });
      notify('Created category');
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleGroupInPlan(group) {
    const nextVal = group.include_in_budget ? 0 : 1;
    try {
      await api.updateCategoryGroup(group.id, { include_in_budget: nextVal });
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleCatInPlan(cat) {
    const nextVal = cat.include_in_budget ? 0 : 1;
    try {
      await api.updateCategory(cat.id, { include_in_budget: nextVal });
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function changeCatBucket(cat, nextBucket) {
    try {
      await api.updateCategory(cat.id, { budget_bucket: nextBucket });
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function changeGroupMode(group, mode) {
    if (group.budget_mode === mode) return;
    try {
      await api.updateCategoryGroup(group.id, { budget_mode: mode });
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteGroup(group) {
    if (!window.confirm(`Delete group "${group.name}" and its subcategories? Transactions will become Uncategorized.`)) return;
    try {
      await api.deleteCategoryGroup(group.id);
      notify(`Deleted group "${group.name}"`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteCategory(cat) {
    if (!window.confirm(`Delete category "${cat.name}"? Matching transactions will become Uncategorized.`)) return;
    try {
      await api.deleteCategory(cat.id);
      notify(`Deleted "${cat.name}"`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSaveEdit(e) {
    e.preventDefault();
    if (!editingItem) return;
    try {
      if (editingItem.kind === 'group') {
        await api.updateCategoryGroup(editingItem.id, {
          name: editingItem.name.trim(),
          icon: editingItem.icon || null,
          section: editingItem.section,
        });
      } else {
        await api.updateCategory(editingItem.id, {
          name: editingItem.name.trim(),
          icon: editingItem.icon || null,
          group_id: Number(editingItem.group_id),
          budget_bucket: editingItem.budget_bucket,
        });
      }
      setEditingItem(null);
      notify('Saved category changes');
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  const q = search.trim().toLowerCase();

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Summary & Bulk Actions Header */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Categories &amp; Spending Plan Visibility</h2>
            <p className="panel-subtitle">
              Keep all your granular categories for Transactions, Rules, and Reports — while toggling <strong>In Spending Plan</strong> only on the categories you actively want monthly budget bars for.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-subtle btn-sm" onClick={handleSeedDefaults}>
              ✨ Load Starter Categories
            </button>
            <button
              type="button"
              className="btn btn-danger btn-sm"
              disabled={allCats.length === 0 && groups.length === 0}
              onClick={handleDeleteAll}
            >
              🗑️ Delete All Categories ({allCats.length})
            </button>
          </div>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
            <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 13 }}>
              <span>Groups: <strong>{groups.length}</strong></span>
              <span>Total Categories: <strong>{allCats.length}</strong></span>
              <span className="amt-positive">In Spending Plan: <strong>{inPlanCount}</strong></span>
              <span style={{ color: 'var(--ink-secondary)' }}>Reports/Ledger Only: <strong>{excludedPlanCount}</strong></span>
            </div>

            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(1, false)}>
                ✓ Include All Expenses in Plan
              </button>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(1, true)}>
                Only Budgeted (&gt;$0) in Plan
              </button>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(0, false)}>
                ○ Hide All from Plan
              </button>
            </div>
          </div>

          {/* Search & Filter Bar */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              className="input"
              style={{ flex: 1, minWidth: 220 }}
              placeholder="Search categories or groups…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <div className="segmented">
              <button type="button" className={filterMode === 'all' ? 'active' : ''} onClick={() => setFilterMode('all')}>
                All
              </button>
              <button type="button" className={filterMode === 'in_plan' ? 'active' : ''} onClick={() => setFilterMode('in_plan')}>
                In Plan ({inPlanCount})
              </button>
              <button type="button" className={filterMode === 'excluded_plan' ? 'active' : ''} onClick={() => setFilterMode('excluded_plan')}>
                Reports Only ({excludedPlanCount})
              </button>
              <button type="button" className={filterMode === 'non_expense' ? 'active' : ''} onClick={() => setFilterMode('non_expense')}>
                Income &amp; Transfers
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Create Group + Create Category Forms */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 16 }}>
        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title" style={{ fontSize: 14.5 }}>+ New Category Group</h3>
          </div>
          <form onSubmit={handleCreateGroup} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input"
                style={{ width: 58, textAlign: 'center' }}
                value={newGroup.icon}
                onChange={(e) => setNewGroup({ ...newGroup, icon: e.target.value })}
                placeholder="📁"
              />
              <input
                className="input"
                style={{ flex: 1 }}
                placeholder="Group name (e.g. Fixed Bills, Food & Dining)"
                value={newGroup.name}
                onChange={(e) => setNewGroup({ ...newGroup, name: e.target.value })}
                required
              />
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between' }}>
              <select
                className="select"
                style={{ flex: 1, minWidth: 130 }}
                value={newGroup.section}
                onChange={(e) => setNewGroup({ ...newGroup, section: e.target.value })}
              >
                <option value="expense">Expense Group</option>
                <option value="income">Income Group</option>
                <option value="transfer">Transfer Group</option>
                <option value="ignored">Ignored Group</option>
              </select>
              {newGroup.section === 'expense' && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12.5 }}>
                  <input
                    type="checkbox"
                    checked={Boolean(newGroup.include_in_budget)}
                    onChange={(e) => setNewGroup({ ...newGroup, include_in_budget: e.target.checked ? 1 : 0 })}
                  />
                  In Spending Plan
                </label>
              )}
              <button type="submit" className="btn btn-primary btn-sm">Add Group</button>
            </div>
          </form>
        </section>

        <section className="panel">
          <div className="panel-header">
            <h3 className="panel-title" style={{ fontSize: 14.5 }}>+ New Category</h3>
          </div>
          <form onSubmit={handleCreateCategory} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <input
                className="input"
                style={{ width: 58, textAlign: 'center' }}
                value={newCat.icon}
                onChange={(e) => setNewCat({ ...newCat, icon: e.target.value })}
                placeholder="🏷️"
              />
              <input
                className="input"
                style={{ flex: 1 }}
                placeholder="Category name (e.g. Eyecare, Airfare)"
                value={newCat.name}
                onChange={(e) => setNewCat({ ...newCat, name: e.target.value })}
                required
              />
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between' }}>
              <select
                className="select"
                style={{ flex: 1, minWidth: 140 }}
                value={newCat.group_id || groups[0]?.id || ''}
                onChange={(e) => setNewCat({ ...newCat, group_id: e.target.value })}
                disabled={groups.length === 0}
              >
                {groups.length === 0 ? (
                  <option value="">Create a group first</option>
                ) : (
                  groups.map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))
                )}
              </select>
              <select
                className="select"
                style={{ width: 115 }}
                value={newCat.budget_bucket}
                onChange={(e) => setNewCat({ ...newCat, budget_bucket: e.target.value })}
              >
                <option value="flex">Flex</option>
                <option value="fixed">Fixed</option>
                <option value="income">Income</option>
                <option value="transfer">Transfer</option>
                <option value="ignored">Ignored</option>
              </select>
              {(newCat.budget_bucket === 'flex' || newCat.budget_bucket === 'fixed') && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12.5 }}>
                  <input
                    type="checkbox"
                    checked={Boolean(newCat.include_in_budget)}
                    onChange={(e) => setNewCat({ ...newCat, include_in_budget: e.target.checked ? 1 : 0 })}
                  />
                  In Plan
                </label>
              )}
              <button type="submit" className="btn btn-primary btn-sm" disabled={groups.length === 0}>
                Add Category
              </button>
            </div>
          </form>
        </section>
      </div>

      {/* Empty State */}
      {groups.length === 0 && (
        <section className="panel">
          <div className="panel-body" style={{ textAlign: 'center', padding: '32px 20px' }}>
            <div style={{ fontSize: 28, marginBottom: 8 }}>🗂️</div>
            <div style={{ fontWeight: 700, fontSize: 15.5 }}>Zero Categories — Ready to Pull From Your CSV!</div>
            <p style={{ fontSize: 13, color: 'var(--ink-muted)', maxWidth: 520, margin: '6px auto 16px' }}>
              Go to <strong>Check-In &amp; CSV</strong> and drop your Monarch Money or Quicken Simplifi CSV to automatically build your exact categories, or click <strong>✨ Load Starter Categories</strong> above.
            </p>
          </div>
        </section>
      )}

      {/* Category Groups & Subcategories List */}
      {groups.map((grp) => {
        const grpVis = getGroupVisual(grp.name, grp.icon);
        const grpInPlan = Boolean(grp.include_in_budget ?? 1);
        const filteredSubs = (grp.subcategories || []).filter((sc) => {
          if (q && !sc.name.toLowerCase().includes(q) && !grp.name.toLowerCase().includes(q)) {
            return false;
          }
          const isExpense = sc.budget_bucket === 'flex' || sc.budget_bucket === 'fixed';
          const effectiveInPlan = isExpense && grpInPlan && Boolean(sc.include_in_budget ?? 1);
          if (filterMode === 'in_plan') return effectiveInPlan;
          if (filterMode === 'excluded_plan') return isExpense && !effectiveInPlan;
          if (filterMode === 'non_expense') return !isExpense || grp.section !== 'expense';
          return true;
        });

        if (filteredSubs.length === 0 && (q || filterMode !== 'all')) {
          return null;
        }

        return (
          <section key={grp.id} className="panel">
            <div className="panel-header" style={{ background: 'var(--bg-subtle)' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <span className="cat-squircle" style={{ background: grpVis.bg, color: grpVis.color }}>
                  {grpVis.icon}
                </span>
                <div>
                  <div style={{ fontWeight: 800, fontSize: 15, display: 'flex', alignItems: 'center', gap: 8 }}>
                    {grp.name}
                    <span className="badge badge-neutral" style={{ textTransform: 'uppercase' }}>{grp.section}</span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                    {(grp.subcategories || []).length} categor{(grp.subcategories || []).length === 1 ? 'y' : 'ies'}
                  </div>
                </div>
              </div>

              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                {grp.section === 'expense' && (
                  <>
                    <div className="segmented">
                      <button
                        type="button"
                        className={grp.budget_mode === 'group' ? 'active' : ''}
                        onClick={() => changeGroupMode(grp, 'group')}
                      >
                        Group Cap
                      </button>
                      <button
                        type="button"
                        className={grp.budget_mode === 'subcategory' ? 'active' : ''}
                        onClick={() => changeGroupMode(grp, 'subcategory')}
                      >
                        Subcat Caps
                      </button>
                    </div>
                    <button
                      type="button"
                      className={`btn btn-sm ${grpInPlan ? 'btn-primary' : 'btn-subtle'}`}
                      onClick={() => toggleGroupInPlan(grp)}
                      title="Toggle entire group in Spending Plan"
                    >
                      {grpInPlan ? '✓ Group in Plan' : '○ Group Hidden from Plan'}
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={() =>
                    setEditingItem({
                      kind: 'group',
                      id: grp.id,
                      name: grp.name,
                      icon: grp.icon || grpVis.icon,
                      section: grp.section,
                    })
                  }
                >
                  Edit
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  style={{ color: 'var(--status-danger)' }}
                  onClick={() => handleDeleteGroup(grp)}
                >
                  ✕
                </button>
              </div>
            </div>

            <div className="table-wrap">
              <table className="ledger-table">
                <thead>
                  <tr>
                    <th>Category</th>
                    <th>Type / Bucket</th>
                    <th>Spending Plan</th>
                    <th className="right">Transactions</th>
                    <th className="right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredSubs.length === 0 ? (
                    <tr>
                      <td colSpan={5} style={{ textAlign: 'center', padding: 16, color: 'var(--ink-muted)' }}>
                        No subcategories in this group yet.
                      </td>
                    </tr>
                  ) : (
                    filteredSubs.map((sc) => {
                      const isExpense = sc.budget_bucket === 'flex' || sc.budget_bucket === 'fixed';
                      const effectiveInPlan = isExpense && grpInPlan && Boolean(sc.include_in_budget ?? 1);
                      return (
                        <tr key={sc.id}>
                          <td>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontWeight: 600 }}>
                              <span style={{ fontSize: 16 }}>{getCategoryIcon(sc.name, sc.icon)}</span>
                              <span>{sc.name}</span>
                            </div>
                          </td>
                          <td style={{ width: 150 }}>
                            <select
                              className="select"
                              style={{ padding: '4px 8px', fontSize: 12.5 }}
                              value={sc.budget_bucket}
                              onChange={(e) => changeCatBucket(sc, e.target.value)}
                            >
                              <option value="flex">Flex Expense</option>
                              <option value="fixed">Fixed Expense</option>
                              <option value="income">Income</option>
                              <option value="transfer">Transfer</option>
                              <option value="ignored">Ignored</option>
                            </select>
                          </td>
                          <td style={{ width: 190 }}>
                            {isExpense ? (
                              <button
                                type="button"
                                className={`btn btn-sm ${effectiveInPlan ? 'btn-primary' : 'btn-subtle'}`}
                                onClick={() => toggleCatInPlan(sc)}
                              >
                                {effectiveInPlan ? '✓ In Spending Plan' : '○ Reports Only'}
                              </button>
                            ) : (
                              <span className="badge badge-neutral">{sc.budget_bucket}</span>
                            )}
                          </td>
                          <td className="right num" style={{ color: 'var(--ink-secondary)', width: 110 }}>
                            {sc.tx_count || 0}
                          </td>
                          <td className="right" style={{ width: 140 }}>
                            <div style={{ display: 'inline-flex', gap: 6 }}>
                              <button
                                type="button"
                                className="btn btn-subtle btn-sm"
                                onClick={() =>
                                  setEditingItem({
                                    kind: 'category',
                                    id: sc.id,
                                    name: sc.name,
                                    icon: sc.icon || getCategoryIcon(sc.name, sc.icon),
                                    group_id: sc.group_id,
                                    budget_bucket: sc.budget_bucket,
                                  })
                                }
                              >
                                Edit / Move
                              </button>
                              <button
                                type="button"
                                className="btn btn-subtle btn-sm"
                                style={{ color: 'var(--status-danger)' }}
                                onClick={() => handleDeleteCategory(sc)}
                              >
                                ✕
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>
        );
      })}

      {/* Edit Modal */}
      {editingItem && (
        <div className="modal-backdrop" onClick={() => setEditingItem(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="panel-header">
              <h2 className="panel-title">
                Edit {editingItem.kind === 'group' ? 'Category Group' : 'Category'}
              </h2>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setEditingItem(null)}>✕</button>
            </div>
            <form onSubmit={handleSaveEdit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <div style={{ display: 'flex', gap: 10 }}>
                <div className="field" style={{ width: 80 }}>
                  <label>Icon</label>
                  <input
                    className="input"
                    style={{ textAlign: 'center', fontSize: 18 }}
                    value={editingItem.icon || ''}
                    onChange={(e) => setEditingItem({ ...editingItem, icon: e.target.value })}
                  />
                </div>
                <div className="field" style={{ flex: 1 }}>
                  <label>Name</label>
                  <input
                    className="input"
                    value={editingItem.name}
                    onChange={(e) => setEditingItem({ ...editingItem, name: e.target.value })}
                    required
                  />
                </div>
              </div>

              {editingItem.kind === 'group' ? (
                <div className="field">
                  <label>Group Section</label>
                  <select
                    className="select"
                    value={editingItem.section}
                    onChange={(e) => setEditingItem({ ...editingItem, section: e.target.value })}
                  >
                    <option value="expense">Expense</option>
                    <option value="income">Income</option>
                    <option value="transfer">Transfer</option>
                    <option value="ignored">Ignored</option>
                  </select>
                </div>
              ) : (
                <div className="form-grid">
                  <div className="field">
                    <label>Parent Group</label>
                    <select
                      className="select"
                      value={editingItem.group_id}
                      onChange={(e) => setEditingItem({ ...editingItem, group_id: Number(e.target.value) })}
                    >
                      {groups.map((g) => (
                        <option key={g.id} value={g.id}>{g.name}</option>
                      ))}
                    </select>
                  </div>
                  <div className="field">
                    <label>Bucket</label>
                    <select
                      className="select"
                      value={editingItem.budget_bucket}
                      onChange={(e) => setEditingItem({ ...editingItem, budget_bucket: e.target.value })}
                    >
                      <option value="flex">Flex Expense</option>
                      <option value="fixed">Fixed Expense</option>
                      <option value="income">Income</option>
                      <option value="transfer">Transfer</option>
                      <option value="ignored">Ignored</option>
                    </select>
                  </div>
                </div>
              )}

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 4 }}>
                <button type="button" className="btn btn-subtle" onClick={() => setEditingItem(null)}>Cancel</button>
                <button type="submit" className="btn btn-primary">Save Changes</button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
