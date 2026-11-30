import { useMemo, useState } from 'react';
import SheetModal from './SheetModal';

/**
 * Clean, searchable, grouped Category Picker used in both Transaction Inspector
 * and Edit Recurring. Automatically includes Simplifi-style `Transfer - <Account>`
 * entries for every open account without cluttering Settings -> Categories.
 */
export default function CategoryPicker({
  categoriesTree,
  accounts = [],
  excludeAccountId = null,
  categoryId = '',
  transferAccountId = '',
  placeholder = 'Uncategorized',
  onChange,
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [sectionFilter, setSectionFilter] = useState('all'); // 'all' | 'expense' | 'transfer' | 'income'

  const groups = useMemo(() => categoriesTree?.groups || [], [categoriesTree]);
  const allCats = useMemo(() => categoriesTree?.categories || [], [categoriesTree]);

  const openAccounts = useMemo(
    () =>
      (accounts || [])
        .filter((a) => !a.is_closed && String(a.id) !== String(excludeAccountId || ''))
        .sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''))),
    [accounts, excludeAccountId]
  );

  const selectedLabel = useMemo(() => {
    if (transferAccountId) {
      const acct = (accounts || []).find((a) => String(a.id) === String(transferAccountId));
      return `⇄ Transfer - ${acct ? acct.name : 'Account'}`;
    }
    if (categoryId) {
      const cat = allCats.find((c) => String(c.id) === String(categoryId));
      if (cat) {
        return cat.group_name ? `${cat.group_name} › ${cat.name}` : cat.name;
      }
    }
    return placeholder;
  }, [transferAccountId, categoryId, accounts, allCats, placeholder]);

  const query = search.trim().toLowerCase();

  const matchingAccounts = useMemo(() => {
    if (sectionFilter !== 'all' && sectionFilter !== 'transfer') return [];
    return openAccounts.filter((a) => {
      if (!query) return true;
      const hay = `transfer - ${a.name || ''} ${a.institution_name || ''}`.toLowerCase();
      return hay.includes(query);
    });
  }, [openAccounts, query, sectionFilter]);

  const matchingGroups = useMemo(() => {
    return groups
      .filter((g) => {
        if (sectionFilter === 'all') return true;
        return (g.section || 'expense') === sectionFilter;
      })
      .map((g) => {
        const subs = (g.subcategories || []).filter((c) => {
          if (!query) return true;
          const hay = `${g.name || ''} ${c.name || ''}`.toLowerCase();
          return hay.includes(query);
        });
        return { ...g, subcategories: subs };
      })
      .filter((g) => g.subcategories.length > 0);
  }, [groups, query, sectionFilter]);

  function selectNone() {
    onChange({ category_id: '', transfer_account_id: '', is_transfer: false });
    setOpen(false);
    setSearch('');
  }

  function selectTransferAccount(acct) {
    onChange({
      category_id: '',
      transfer_account_id: String(acct.id),
      is_transfer: true,
    });
    setOpen(false);
    setSearch('');
  }

  function selectCategory(cat) {
    const isTransferBucket = String(cat.budget_bucket || '').toLowerCase() === 'transfer';
    onChange({
      category_id: String(cat.id),
      transfer_account_id: '',
      is_transfer: isTransferBucket,
    });
    setOpen(false);
    setSearch('');
  }

  return (
    <>
      <button
        type="button"
        className="select"
        onClick={() => {
          setSectionFilter('all');
          setSearch('');
          setOpen(true);
        }}
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          textAlign: 'left',
          cursor: 'pointer',
          color: transferAccountId || categoryId ? 'var(--ink-primary)' : 'var(--ink-muted)',
        }}
      >
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {selectedLabel}
        </span>
        <span aria-hidden="true" style={{ fontSize: 11, color: 'var(--ink-muted)', flexShrink: 0 }}>
          ▾
        </span>
      </button>

      {open && (
        <SheetModal
          title="Select Category"
          maxWidth={440}
          zIndex={80}
          onClose={() => setOpen(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <input
              type="search"
              className="input"
              placeholder="Search categories or Transfer - Account…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />

            <div className="pill-rail">
              {[
                ['all', 'All'],
                ['expense', 'Expenses'],
                ['transfer', 'Transfers'],
                ['income', 'Income'],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  className={`filter-pill ${sectionFilter === key ? 'active' : ''}`}
                  onClick={() => setSectionFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, maxHeight: '52vh', overflowY: 'auto', paddingRight: 2 }}>
              {/* None / Clear option */}
              {!query && sectionFilter === 'all' && (
                <button
                  type="button"
                  onClick={selectNone}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '9px 12px',
                    borderRadius: 10,
                    border: '1px solid var(--border-hairline)',
                    background: !categoryId && !transferAccountId ? 'var(--bg-subtle)' : 'var(--bg-canvas)',
                    color: 'var(--ink-secondary)',
                    fontSize: 13.5,
                    fontWeight: 600,
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <span>{placeholder}</span>
                  {!categoryId && !transferAccountId && <span style={{ color: 'var(--accent-sol)' }}>✓</span>}
                </button>
              )}

              {/* Simplifi-style Linked Transfer - <Account> options */}
              {matchingAccounts.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--ink-muted)', padding: '2px 4px' }}>
                    ⇄ Transfer to / from Account
                  </div>
                  {matchingAccounts.map((acct) => {
                    const active = String(transferAccountId) === String(acct.id);
                    return (
                      <button
                        key={`xfer-${acct.id}`}
                        type="button"
                        onClick={() => selectTransferAccount(acct)}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          padding: '9px 12px',
                          borderRadius: 10,
                          border: active ? '1px solid var(--accent-sol)' : '1px solid var(--border-hairline)',
                          background: active ? 'var(--accent-sol-soft)' : 'var(--bg-canvas)',
                          color: 'var(--ink-primary)',
                          fontSize: 13.5,
                          fontWeight: active ? 700 : 500,
                          cursor: 'pointer',
                          textAlign: 'left',
                        }}
                      >
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          ⇄ Transfer - {acct.name}
                          {acct.mask ? ` ··${acct.mask}` : ''}
                        </span>
                        {active && <span style={{ color: 'var(--accent-sol)', flexShrink: 0 }}>✓</span>}
                      </button>
                    );
                  })}
                </div>
              )}

              {/* Regular Category Groups */}
              {matchingGroups.map((g) => (
                <div key={g.id} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--ink-muted)', padding: '2px 4px' }}>
                    {g.name}
                  </div>
                  {g.subcategories.map((cat) => {
                    const active = !transferAccountId && String(categoryId) === String(cat.id);
                    return (
                      <button
                        key={cat.id}
                        type="button"
                        onClick={() => selectCategory(cat)}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          padding: '9px 12px',
                          borderRadius: 10,
                          border: active ? '1px solid var(--accent-sol)' : '1px solid var(--border-hairline)',
                          background: active ? 'var(--accent-sol-soft)' : 'var(--bg-canvas)',
                          color: 'var(--ink-primary)',
                          fontSize: 13.5,
                          fontWeight: active ? 700 : 500,
                          cursor: 'pointer',
                          textAlign: 'left',
                        }}
                      >
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {cat.name}
                        </span>
                        {active && <span style={{ color: 'var(--accent-sol)', flexShrink: 0 }}>✓</span>}
                      </button>
                    );
                  })}
                </div>
              ))}

              {matchingAccounts.length === 0 && matchingGroups.length === 0 && (
                <div style={{ textAlign: 'center', padding: 20, fontSize: 13, color: 'var(--ink-muted)' }}>
                  No matching categories or accounts.
                </div>
              )}
            </div>
          </div>
        </SheetModal>
      )}
    </>
  );
}
