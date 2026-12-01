import { useMemo, useState } from 'react';
import { getAccountGroupLabel } from '../categoryMeta';
import AccountIcon from './AccountIcon';
import SheetModal from './SheetModal';

const GROUP_ORDER = [
  'Cash & Banking',
  'Credit Cards',
  'Investments & Retirement',
  'Real Estate & Assets',
  'Loans & Mortgages',
  'Other Accounts',
];

function typeFilterKey(acct) {
  const grp = getAccountGroupLabel(acct.account_type, acct.display_group);
  if (grp === 'Cash & Banking') return 'cash';
  if (grp === 'Credit Cards') return 'credit';
  if (grp === 'Investments & Retirement') return 'investments';
  if (grp === 'Real Estate & Assets') return 'real_estate';
  if (grp === 'Loans & Mortgages') return 'loans';
  return 'other';
}

/**
 * Searchable, grouped Account Picker matching CategoryPicker's design & iOS keyboard behavior.
 */
export default function AccountPicker({
  accounts = [],
  value = '',
  onChange,
  placeholder = 'Select Account',
  allowClear = true,
  includeClosed = false,
  excludeAccountId = null,
  compact = false,
  title = 'Select Account',
}) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState('all'); // 'all' | 'cash' | 'credit' | 'investments' | 'loans'

  const filteredPool = useMemo(
    () =>
      (accounts || []).filter((a) => {
        if (!includeClosed && a.is_closed) return false;
        if (excludeAccountId && String(a.id) === String(excludeAccountId)) return false;
        return true;
      }),
    [accounts, includeClosed, excludeAccountId]
  );

  const selectedAccount = useMemo(
    () => (accounts || []).find((a) => String(a.id) === String(value || '')),
    [accounts, value]
  );

  const selectedLabel = useMemo(() => {
    if (!selectedAccount) return placeholder;
    return `${selectedAccount.name}${selectedAccount.mask ? ` ··${selectedAccount.mask}` : ''}`;
  }, [selectedAccount, placeholder]);

  const query = search.trim().toLowerCase();

  const groupedAccounts = useMemo(() => {
    const byGroup = {};
    for (const acct of filteredPool) {
      if (typeFilter !== 'all' && typeFilterKey(acct) !== typeFilter) continue;
      if (query) {
        const hay = `${acct.name || ''} ${acct.mask || ''} ${acct.institution_name || ''} ${acct.account_type || ''}`.toLowerCase();
        if (!hay.includes(query)) continue;
      }
      const grp = getAccountGroupLabel(acct.account_type, acct.display_group);
      if (!byGroup[grp]) byGroup[grp] = [];
      byGroup[grp].push(acct);
    }
    return GROUP_ORDER.filter((g) => (byGroup[g] || []).length > 0).map((g) => ({
      name: g,
      items: byGroup[g].sort((a, b) => String(a.name || '').localeCompare(String(b.name || ''))),
    }));
  }, [filteredPool, typeFilter, query]);

  function pick(val) {
    onChange(val);
    setOpen(false);
    setSearch('');
  }

  return (
    <>
      <button
        type="button"
        className="select"
        onClick={() => {
          setTypeFilter('all');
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
          color: selectedAccount ? 'var(--ink-primary)' : 'var(--ink-muted)',
          ...(compact ? { padding: '6px 10px', fontSize: 13, minWidth: 130 } : {}),
        }}
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, minWidth: 0, overflow: 'hidden' }}>
          {selectedAccount && <AccountIcon account={selectedAccount} size={compact ? 18 : 20} />}
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {selectedLabel}
          </span>
        </span>
        <span aria-hidden="true" style={{ fontSize: 11, color: 'var(--ink-muted)', flexShrink: 0 }}>
          ▾
        </span>
      </button>

      {open && (
        <SheetModal
          title={title}
          maxWidth={440}
          zIndex={82}
          onClose={() => setOpen(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ position: 'sticky', top: 0, zIndex: 2, background: 'var(--bg-paper)', paddingBottom: 4, display: 'flex', flexDirection: 'column', gap: 10 }}>
              <input
                type="search"
                className="input"
                placeholder="Search accounts or last 4 digits…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />

              <div className="pill-rail">
                {[
                  ['all', 'All'],
                  ['cash', 'Cash'],
                  ['credit', 'Credit'],
                  ['investments', 'Invest'],
                  ['real_estate', 'Real Estate'],
                  ['loans', 'Loans'],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`filter-pill ${typeFilter === key ? 'active' : ''}`}
                    onClick={() => setTypeFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingBottom: 8 }}>
              {allowClear && !query && typeFilter === 'all' && (
                <button
                  type="button"
                  onClick={() => pick('')}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '9px 12px',
                    borderRadius: 10,
                    border: '1px solid var(--border-hairline)',
                    background: !value ? 'var(--bg-subtle)' : 'var(--bg-canvas)',
                    color: 'var(--ink-secondary)',
                    fontSize: 13.5,
                    fontWeight: 600,
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <span>{placeholder}</span>
                  {!value && <span style={{ color: 'var(--accent-sol)' }}>✓</span>}
                </button>
              )}

              {groupedAccounts.map((g) => (
                <div key={g.name} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--ink-muted)', padding: '2px 4px' }}>
                    {g.name}
                  </div>
                  {g.items.map((acct) => {
                    const active = String(value) === String(acct.id);
                    return (
                      <button
                        key={acct.id}
                        type="button"
                        onClick={() => pick(String(acct.id))}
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
                        <AccountIcon account={acct} size={28} />
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {acct.name}
                            {acct.mask ? ` ··${acct.mask}` : ''}
                            {acct.is_closed ? ' (Closed)' : ''}
                          </div>
                          {acct.institution_name && (
                            <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', fontWeight: 400 }}>
                              {acct.institution_name}
                            </div>
                          )}
                        </div>
                        {active && <span style={{ color: 'var(--accent-sol)', flexShrink: 0 }}>✓</span>}
                      </button>
                    );
                  })}
                </div>
              ))}

              {groupedAccounts.length === 0 && (
                <div style={{ textAlign: 'center', padding: 20, fontSize: 13, color: 'var(--ink-muted)' }}>
                  No matching accounts.
                </div>
              )}
            </div>
          </div>
        </SheetModal>
      )}
    </>
  );
}
