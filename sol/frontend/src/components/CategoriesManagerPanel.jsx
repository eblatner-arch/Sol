import { useState } from 'react';
import { api } from '../api';
import { getCategoryIcon, getGroupVisual } from '../categoryMeta';
import SheetModal from './SheetModal';

export default function CategoriesManagerPanel({
  categoriesTree,
  onDataChanged,
  notify,
}) {
  const groups = categoriesTree?.groups || [];
  const allCats = categoriesTree?.categories || [];

  const [search, setSearch] = useState('');
  const [filterMode, setFilterMode] = useState('all'); // 'all' | 'in_plan' | 'excluded_plan' | 'non_expense'
  const [createSheet, setCreateSheet] = useState(null); // null | 'group' | 'category'
  const [editingItem, setEditingItem] = useState(null);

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
        `Delete all ${allCats.length} categories and ${groups.length} groups? Transactions stay intact (marked Uncategorized).`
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
          ? 'Showing only budgeted categories in Spending Plan'
          : includeInBudget
            ? 'All expense categories added to Spending Plan'
            : 'All expense categories set to Reports Only'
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
      await api.createCategoryGroup({
        name: newGroup.name.trim(),
        icon: newGroup.icon || '📁',
        section: newGroup.section,
        budget_mode: newGroup.budget_mode,
        budget_bucket: newGroup.section === 'expense' ? newGroup.budget_bucket : newGroup.section,
        include_in_budget: newGroup.section === 'expense' ? Number(newGroup.include_in_budget) : 0,
      });
      setNewGroup({ ...newGroup, name: '' });
      setCreateSheet(null);
      notify(`Created group "${newGroup.name.trim()}"`);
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
        include_in_budget: newCat.budget_bucket === 'flex' || newCat.budget_bucket === 'fixed' ? Number(newCat.include_in_budget) : 0,
      });
      setNewCat({ ...newCat, name: '' });
      setCreateSheet(null);
      notify(`Added category "${newCat.name.trim()}"`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleGroupPlanVisibility(group) {
    const nextVal = group.include_in_budget ? 0 : 1;
    try {
      await api.updateCategoryGroup(group.id, { include_in_budget: nextVal });
      notify(nextVal ? `"${group.name}" added to Spending Plan` : `"${group.name}" set to Reports Only`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleCatPlanVisibility(cat, parentGroup) {
    const currentlyIncluded = Boolean(cat.include_in_budget ?? 1) && Boolean(parentGroup?.include_in_budget ?? 1);
    const nextVal = currentlyIncluded ? 0 : 1;
    try {
      if (nextVal === 1 && parentGroup && !parentGroup.include_in_budget) {
        await api.updateCategoryGroup(parentGroup.id, { include_in_budget: 1 });
      }
      await api.updateCategory(cat.id, { include_in_budget: nextVal });
      notify(nextVal ? `"${cat.name}" added to Spending Plan` : `"${cat.name}" set to Reports Only`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function toggleCatBucket(cat) {
    if (cat.budget_bucket !== 'flex' && cat.budget_bucket !== 'fixed') return;
    const nextBucket = cat.budget_bucket === 'fixed' ? 'flex' : 'fixed';
    try {
      await api.updateCategory(cat.id, { budget_bucket: nextBucket });
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteGroup(group) {
    if (!window.confirm(`Delete group "${group.name}" and its categories? Transactions become Uncategorized.`)) return;
    try {
      await api.deleteCategoryGroup(group.id);
      notify(`Deleted group "${group.name}"`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteCategory(cat) {
    if (!window.confirm(`Delete category "${cat.name}"? Transactions become Uncategorized.`)) return;
    try {
      await api.deleteCategory(cat.id);
      setEditingItem(null);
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
      notify('Category saved');
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  const q = search.trim().toLowerCase();

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Clean Search + Quick Actions Bar */}
      <div className="search-bar-row">
        <div className="search-pill-wrap">
          <span className="search-pill-icon">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-3.5-3.5" strokeLinecap="round" />
            </svg>
          </span>
          <input
            className="search-pill-input"
            placeholder="Search categories…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <button type="button" className="btn btn-sm" onClick={() => setCreateSheet('group')}>
          + Group
        </button>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={groups.length === 0}
          onClick={() => setCreateSheet('category')}
        >
          + Category
        </button>
      </div>

      {/* Filter & Bulk Visibility Rail */}
      <div className="pill-rail">
        <button type="button" className={`filter-pill ${filterMode === 'all' ? 'active' : ''}`} onClick={() => setFilterMode('all')}>
          All ({allCats.length})
        </button>
        <button type="button" className={`filter-pill ${filterMode === 'in_plan' ? 'active' : ''}`} onClick={() => setFilterMode('in_plan')}>
          In Plan ({inPlanCount})
        </button>
        <button type="button" className={`filter-pill ${filterMode === 'excluded_plan' ? 'active' : ''}`} onClick={() => setFilterMode('excluded_plan')}>
          Reports Only ({excludedPlanCount})
        </button>
        <button type="button" className={`filter-pill ${filterMode === 'non_expense' ? 'active' : ''}`} onClick={() => setFilterMode('non_expense')}>
          Income &amp; Transfers
        </button>
      </div>

      {/* Compact Utility Row */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(1, false)}>
            All in Plan
          </button>
          <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(1, true)}>
            Only Budgeted
          </button>
          <button type="button" className="btn btn-subtle btn-sm" onClick={() => handleBulkVisibility(0, false)}>
            All Reports Only
          </button>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-subtle btn-sm" onClick={handleSeedDefaults}>
            Load Starters
          </button>
          {allCats.length > 0 && (
            <button type="button" className="btn btn-danger btn-sm" onClick={handleDeleteAll}>
              Delete All
            </button>
          )}
        </div>
      </div>

      {groups.length === 0 && (
        <section className="panel" style={{ padding: 30, textAlign: 'center' }}>
          <div style={{ fontSize: 30, marginBottom: 8 }}>🗂️</div>
          <h3 style={{ fontSize: 16, fontWeight: 750 }}>No categories yet</h3>
          <p style={{ fontSize: 13, color: 'var(--ink-secondary)', maxWidth: 420, margin: '6px auto 16px' }}>
            Import a Monarch or Simplifi CSV to pull in your categories automatically, or start with our presets.
          </p>
          <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-primary btn-sm" onClick={handleSeedDefaults}>
              Load Starter Categories
            </button>
            <button type="button" className="btn btn-sm" onClick={() => setCreateSheet('group')}>
              + New Group
            </button>
          </div>
        </section>
      )}

      {/* Clean Group Cards */}
      {groups.map((grp, gIdx) => {
        const grpVis = getGroupVisual(grp.name, gIdx);
        const isExpenseGroup = grp.section === 'expense';
        const filteredSubs = (grp.subcategories || []).filter((sc) => {
          const matchesText = !q || sc.name.toLowerCase().includes(q) || grp.name.toLowerCase().includes(q);
          if (!matchesText) return false;
          const isExp = sc.budget_bucket === 'flex' || sc.budget_bucket === 'fixed';
          const effectiveInPlan = isExp && Boolean(sc.include_in_budget ?? 1) && Boolean(grp.include_in_budget ?? 1);
          if (filterMode === 'in_plan') return effectiveInPlan;
          if (filterMode === 'excluded_plan') return isExp && !effectiveInPlan;
          if (filterMode === 'non_expense') return !isExp;
          return true;
        });

        if (filteredSubs.length === 0 && (q || filterMode !== 'all')) {
          return null;
        }

        return (
          <section key={grp.id} className="panel">
            <div className="panel-header" style={{ padding: '14px 18px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0 }}>
                <span className="squircle-sm" style={{ background: grpVis.tint }}>
                  {grp.icon || grpVis.icon}
                </span>
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontWeight: 750, fontSize: 14.5 }}>{grp.name}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                    {(grp.subcategories || []).length} categor{(grp.subcategories || []).length === 1 ? 'y' : 'ies'}
                  </div>
                </div>
              </div>

              <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                {isExpenseGroup && (
                  <button
                    type="button"
                    className={`filter-pill ${grp.include_in_budget ? 'accent active' : ''}`}
                    style={{ padding: '4.5px 11px', fontSize: 12 }}
                    onClick={() => toggleGroupPlanVisibility(grp)}
                  >
                    {grp.include_in_budget ? 'In Plan' : 'Reports Only'}
                  </button>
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
              </div>
            </div>

            <div>
              {filteredSubs.length === 0 ? (
                <div style={{ padding: '14px 18px', fontSize: 12.5, color: 'var(--ink-muted)' }}>
                  No categories in this group yet.
                </div>
              ) : (
                filteredSubs.map((sc) => {
                  const isExp = sc.budget_bucket === 'flex' || sc.budget_bucket === 'fixed';
                  const inPlan = isExp && Boolean(sc.include_in_budget ?? 1) && Boolean(grp.include_in_budget ?? 1);
                  const scIcon = getCategoryIcon(sc.name, grp.name, sc.icon);
                  return (
                    <div
                      key={sc.id}
                      className="tx-feed-row"
                      style={{ padding: '11px 18px', cursor: 'default' }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flex: 1 }}>
                        <span style={{ fontSize: 16, flexShrink: 0 }}>{scIcon}</span>
                        <div style={{ minWidth: 0 }}>
                          <div style={{ fontWeight: 600, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {sc.name}
                          </div>
                          {isExp ? (
                            <button
                              type="button"
                              onClick={() => toggleCatBucket(sc)}
                              style={{
                                border: 'none',
                                background: 'none',
                                padding: 0,
                                fontSize: 11.5,
                                color: 'var(--ink-muted)',
                                cursor: 'pointer',
                                fontWeight: 600,
                              }}
                              title="Tap to switch Flex / Fixed"
                            >
                              {sc.budget_bucket === 'fixed' ? 'Fixed ↻' : 'Flex ↻'}
                            </button>
                          ) : (
                            <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>{sc.budget_bucket}</span>
                          )}
                        </div>
                      </div>

                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                        {isExp && (
                          <button
                            type="button"
                            className={`filter-pill ${inPlan ? 'accent' : ''}`}
                            style={{ padding: '4px 10px', fontSize: 11.5 }}
                            onClick={() => toggleCatPlanVisibility(sc, grp)}
                          >
                            {inPlan ? '✓ In Plan' : 'Reports Only'}
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-subtle btn-sm"
                          style={{ padding: '4px 9px' }}
                          onClick={() =>
                            setEditingItem({
                              kind: 'cat',
                              id: sc.id,
                              name: sc.name,
                              icon: scIcon,
                              group_id: grp.id,
                              budget_bucket: sc.budget_bucket,
                            })
                          }
                        >
                          ✎
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </section>
        );
      })}

      {/* Create Group Sheet */}
      {createSheet === 'group' && (
        <SheetModal title="New Category Group" maxWidth={460} onClose={() => setCreateSheet(null)}>
          <form onSubmit={handleCreateGroup} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ width: 76 }}>
                <label>Icon</label>
                <input
                  className="input"
                  style={{ textAlign: 'center', fontSize: 18 }}
                  value={newGroup.icon}
                  onChange={(e) => setNewGroup({ ...newGroup, icon: e.target.value })}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Group Name</label>
                <input
                  className="input"
                  placeholder="e.g. Housing, Food & Dining"
                  value={newGroup.name}
                  onChange={(e) => setNewGroup({ ...newGroup, name: e.target.value })}
                  required
                  autoFocus
                />
              </div>
            </div>
            <div className="form-grid">
              <div className="field">
                <label>Section</label>
                <select
                  className="select"
                  value={newGroup.section}
                  onChange={(e) => setNewGroup({ ...newGroup, section: e.target.value })}
                >
                  <option value="expense">Expense</option>
                  <option value="income">Income</option>
                  <option value="transfer">Transfer</option>
                  <option value="ignored">Ignored</option>
                </select>
              </div>
              {newGroup.section === 'expense' && (
                <div className="field">
                  <label>Spending Plan</label>
                  <select
                    className="select"
                    value={newGroup.include_in_budget}
                    onChange={(e) => setNewGroup({ ...newGroup, include_in_budget: Number(e.target.value) })}
                  >
                    <option value={1}>Show in Spending Plan</option>
                    <option value={0}>Reports Only</option>
                  </select>
                </div>
              )}
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 4 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setCreateSheet(null)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Create Group</button>
            </div>
          </form>
        </SheetModal>
      )}

      {/* Create Category Sheet */}
      {createSheet === 'category' && (
        <SheetModal title="New Category" maxWidth={460} onClose={() => setCreateSheet(null)}>
          <form onSubmit={handleCreateCategory} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ width: 76 }}>
                <label>Icon</label>
                <input
                  className="input"
                  style={{ textAlign: 'center', fontSize: 18 }}
                  value={newCat.icon}
                  onChange={(e) => setNewCat({ ...newCat, icon: e.target.value })}
                />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Category Name</label>
                <input
                  className="input"
                  placeholder="e.g. Groceries, Pet Care"
                  value={newCat.name}
                  onChange={(e) => setNewCat({ ...newCat, name: e.target.value })}
                  required
                  autoFocus
                />
              </div>
            </div>
            <div className="form-grid">
              <div className="field">
                <label>Group</label>
                <select
                  className="select"
                  value={newCat.group_id || groups[0]?.id || ''}
                  onChange={(e) => setNewCat({ ...newCat, group_id: e.target.value })}
                >
                  {groups.map((g) => (
                    <option key={g.id} value={g.id}>{g.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Type</label>
                <select
                  className="select"
                  value={newCat.budget_bucket}
                  onChange={(e) => setNewCat({ ...newCat, budget_bucket: e.target.value })}
                >
                  <option value="flex">Flex Expense</option>
                  <option value="fixed">Fixed Expense</option>
                  <option value="income">Income</option>
                  <option value="transfer">Transfer</option>
                  <option value="ignored">Ignored</option>
                </select>
              </div>
            </div>
            {(newCat.budget_bucket === 'flex' || newCat.budget_bucket === 'fixed') && (
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13.5, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={Boolean(newCat.include_in_budget)}
                  onChange={(e) => setNewCat({ ...newCat, include_in_budget: e.target.checked ? 1 : 0 })}
                />
                Include in Spending Plan
              </label>
            )}
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 4 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setCreateSheet(null)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Add Category</button>
            </div>
          </form>
        </SheetModal>
      )}

      {/* Edit Sheet */}
      {editingItem && (
        <SheetModal
          title={editingItem.kind === 'group' ? 'Edit Group' : 'Edit Category'}
          maxWidth={460}
          onClose={() => setEditingItem(null)}
        >
          <form onSubmit={handleSaveEdit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', gap: 10 }}>
              <div className="field" style={{ width: 76 }}>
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
                <label>Section</label>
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
                  <label>Type</label>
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

            <div style={{ display: 'flex', justifyContent: 'space-between', paddingTop: 6 }}>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={() =>
                  editingItem.kind === 'group'
                    ? handleDeleteGroup({ id: editingItem.id, name: editingItem.name })
                    : handleDeleteCategory({ id: editingItem.id, name: editingItem.name })
                }
              >
                Delete
              </button>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" onClick={() => setEditingItem(null)}>Cancel</button>
                <button type="submit" className="btn btn-primary">Save</button>
              </div>
            </div>
          </form>
        </SheetModal>
      )}
    </div>
  );
}
