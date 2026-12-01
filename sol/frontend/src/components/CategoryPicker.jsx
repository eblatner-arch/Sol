import { useEffect, useMemo, useState } from 'react';
import { api } from '../api';
import SheetModal from './SheetModal';

/**
 * Standalone searchable, dynamic Category & Transfer Picker Sheet.
 * Used directly by Swipe -> Cat (bypassing the transaction screen) and by <CategoryPicker>.
 * Fetches smart suggestions (past merchant history, matching transfer peers/masks,
 * recurring/rule matches, and frequent categories) so users rarely have to search.
 */
export function CategoryPickerSheet({
  title = 'Select Category',
  subtitle = null,
  categoriesTree,
  accounts = [],
  excludeAccountId = null,
  categoryId = '',
  groupId = '',
  transferAccountId = '',
  placeholder = 'Uncategorized',
  txContext = null,
  allowTransferAccounts = true,
  allowGroupSelect = false,
  showSuggestions = true,
  zIndex = 80,
  onSelect,
  onClose,
}) {
  const [search, setSearch] = useState('');
  const [sectionFilter, setSectionFilter] = useState('all'); // 'all' | 'expense' | 'transfer' | 'income'
  const [suggestions, setSuggestions] = useState([]);

  const groups = useMemo(() => categoriesTree?.groups || [], [categoriesTree]);
  const allCats = useMemo(() => categoriesTree?.categories || [], [categoriesTree]);

  const openAccounts = useMemo(
    () =>
      allowTransferAccounts
        ? (accounts || [])
            .filter((a) => !a.is_closed && String(a.id) !== String(excludeAccountId || ''))
            .sort((a, b) => String(a.name || '').localeCompare(String(b.name || '')))
        : [],
    [accounts, excludeAccountId, allowTransferAccounts]
  );

  useEffect(() => {
    if (!showSuggestions) {
      setSuggestions([]);
      return;
    }
    let active = true;
    const params = { limit: 5 };
    if (txContext?.id) params.tx_id = txContext.id;
    if (txContext?.merchant_raw || txContext?.merchant_clean || txContext?.name) {
      params.merchant = txContext.merchant_raw || txContext.merchant_clean || txContext.name;
    }
    if (txContext?.amount !== undefined && txContext?.amount !== null && txContext?.amount !== '') {
      params.amount = txContext.amount;
    }
    if (txContext?.account_id || excludeAccountId) {
      params.account_id = txContext?.account_id || excludeAccountId;
    }
    if (txContext?.tx_date) params.tx_date = txContext.tx_date;

    api
      .getCategorySuggestions(params)
      .then((res) => {
        if (active && Array.isArray(res?.suggestions)) {
          setSuggestions(
            allowTransferAccounts
              ? res.suggestions
              : res.suggestions.filter((s) => s.type !== 'transfer_account')
          );
        }
      })
      .catch(() => {
        if (active) setSuggestions([]);
      });
    return () => {
      active = false;
    };
  }, [
    showSuggestions,
    allowTransferAccounts,
    txContext?.id,
    txContext?.merchant_raw,
    txContext?.merchant_clean,
    txContext?.name,
    txContext?.amount,
    txContext?.account_id,
    txContext?.tx_date,
    excludeAccountId,
  ]);

  const query = search.trim().toLowerCase();

  const matchingAccounts = useMemo(() => {
    if (sectionFilter !== 'all' && sectionFilter !== 'transfer') return [];
    return openAccounts.filter((a) => {
      if (!query) return true;
      const hay = `transfer - ${a.name || ''} ${a.mask || ''} ${a.institution_name || ''}`.toLowerCase();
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
    onSelect({ category_id: '', group_id: '', transfer_account_id: '', is_transfer: false });
    onClose();
  }

  function selectGroup(grp) {
    onSelect({
      category_id: '',
      group_id: String(grp.id),
      transfer_account_id: '',
      is_transfer: false,
    });
    onClose();
  }

  function selectTransferAccount(acctId) {
    onSelect({
      category_id: '',
      group_id: '',
      transfer_account_id: String(acctId),
      is_transfer: true,
    });
    onClose();
  }

  function selectCategory(cat) {
    const isTransferBucket = String(cat.budget_bucket || '').toLowerCase() === 'transfer';
    onSelect({
      category_id: String(cat.id),
      group_id: '',
      transfer_account_id: '',
      is_transfer: isTransferBucket,
    });
    onClose();
  }

  const transfersFirst = sectionFilter === 'transfer' || query.includes('transfer') || query.includes('xfer');

  const transfersBlock = matchingAccounts.length > 0 && (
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
            onClick={() => selectTransferAccount(acct.id)}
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
  );

  const groupsBlock = matchingGroups.map((g) => {
    const grpActive = !categoryId && !transferAccountId && String(groupId) === String(g.id);
    return (
      <div key={g.id} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
        <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--ink-muted)', padding: '2px 4px' }}>
          {g.name}
        </div>
        {allowGroupSelect && (
          <button
            type="button"
            onClick={() => selectGroup(g)}
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 8,
              padding: '9px 12px',
              borderRadius: 10,
              border: grpActive ? '1px solid var(--accent-sol)' : '1px solid var(--border-hairline)',
              background: grpActive ? 'var(--accent-sol-soft)' : 'var(--bg-subtle)',
              color: 'var(--ink-primary)',
              fontSize: 13.5,
              fontWeight: grpActive ? 700 : 600,
              cursor: 'pointer',
              textAlign: 'left',
            }}
          >
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              All {g.name}
            </span>
            {grpActive && <span style={{ color: 'var(--accent-sol)', flexShrink: 0 }}>✓</span>}
          </button>
        )}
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
    );
  });

  const sectionOptions = [
    ['all', 'All'],
    ['expense', 'Expenses'],
    ...(allowTransferAccounts ? [['transfer', 'Transfers']] : []),
    ['income', 'Income'],
  ];

  return (
    <SheetModal
      title={title}
      subtitle={subtitle}
      maxWidth={440}
      zIndex={zIndex}
      onClose={onClose}
    >
      <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ position: 'sticky', top: 0, zIndex: 2, background: 'var(--bg-paper)', paddingBottom: 4, display: 'flex', flexDirection: 'column', gap: 10 }}>
          <input
            type="search"
            className="input"
            placeholder={allowTransferAccounts ? 'Search categories or Transfer - Account…' : 'Search categories…'}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />

          <div className="pill-rail">
            {sectionOptions.map(([key, label]) => (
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
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingBottom: 8 }}>
          {/* Dynamic Suggested Section */}
          {!query && sectionFilter === 'all' && suggestions.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.06em', color: 'var(--accent-sol)', padding: '2px 4px' }}>
                ✨ Suggested
              </div>
              {suggestions.map((sug) => {
                const isXfer = sug.type === 'transfer_account';
                const active = isXfer
                  ? String(transferAccountId) === String(sug.transfer_account_id)
                  : !transferAccountId && String(categoryId) === String(sug.category_id);
                return (
                  <button
                    key={isXfer ? `sug-x-${sug.transfer_account_id}` : `sug-c-${sug.category_id}`}
                    type="button"
                    onClick={() => {
                      if (isXfer) {
                        selectTransferAccount(sug.transfer_account_id);
                      } else {
                        const fullCat = allCats.find((c) => String(c.id) === String(sug.category_id)) || {
                          id: sug.category_id,
                          budget_bucket: sug.budget_bucket,
                        };
                        selectCategory(fullCat);
                      }
                    }}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 8,
                      padding: '9px 12px',
                      borderRadius: 10,
                      border: active ? '1px solid var(--accent-sol)' : '1px solid color-mix(in srgb, var(--accent-sol) 35%, var(--border-hairline))',
                      background: active ? 'var(--accent-sol-soft)' : 'var(--bg-subtle)',
                      color: 'var(--ink-primary)',
                      fontSize: 13.5,
                      fontWeight: active ? 700 : 600,
                      cursor: 'pointer',
                      textAlign: 'left',
                    }}
                  >
                    <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }}>
                      {isXfer ? `⇄ ${sug.label}` : sug.label}
                      {!isXfer && sug.group_name ? (
                        <span style={{ fontSize: 11.5, fontWeight: 400, color: 'var(--ink-muted)', marginLeft: 6 }}>
                          {sug.group_name}
                        </span>
                      ) : null}
                    </span>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                      <span
                        style={{
                          fontSize: 10.5,
                          fontWeight: 600,
                          color: 'var(--ink-secondary)',
                          background: 'var(--bg-canvas)',
                          border: '1px solid var(--border-hairline)',
                          borderRadius: 999,
                          padding: '2px 7px',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {sug.reason}
                      </span>
                      {active && <span style={{ color: 'var(--accent-sol)' }}>✓</span>}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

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
                background: !categoryId && !groupId && !transferAccountId ? 'var(--bg-subtle)' : 'var(--bg-canvas)',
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

          {transfersFirst ? (
            <>
              {transfersBlock}
              {groupsBlock}
            </>
          ) : (
            <>
              {groupsBlock}
              {transfersBlock}
            </>
          )}

          {matchingAccounts.length === 0 && matchingGroups.length === 0 && (
            <div style={{ textAlign: 'center', padding: 20, fontSize: 13, color: 'var(--ink-muted)' }}>
              No matching categories or accounts.
            </div>
          )}
        </div>
      </div>
    </SheetModal>
  );
}

/**
 * Clean, searchable, grouped Category Picker trigger + modal used in Transaction Inspector
 * and Edit Recurring.
 */
export default function CategoryPicker({
  categoriesTree,
  accounts = [],
  excludeAccountId = null,
  categoryId = '',
  groupId = '',
  transferAccountId = '',
  placeholder = 'Uncategorized',
  txContext = null,
  allowTransferAccounts = true,
  allowGroupSelect = false,
  showSuggestions = true,
  compact = false,
  onChange,
}) {
  const [open, setOpen] = useState(false);

  const allGroups = useMemo(() => categoriesTree?.groups || [], [categoriesTree]);
  const allCats = useMemo(() => categoriesTree?.categories || [], [categoriesTree]);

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
    if (groupId) {
      const grp = allGroups.find((g) => String(g.id) === String(groupId));
      if (grp) {
        return `All ${grp.name}`;
      }
    }
    return placeholder;
  }, [transferAccountId, categoryId, groupId, accounts, allCats, allGroups, placeholder]);

  return (
    <>
      <button
        type="button"
        className="select"
        onClick={() => setOpen(true)}
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          textAlign: 'left',
          cursor: 'pointer',
          color: transferAccountId || categoryId || groupId ? 'var(--ink-primary)' : 'var(--ink-muted)',
          ...(compact ? { padding: '6px 10px', fontSize: 13, minWidth: 130 } : {}),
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
        <CategoryPickerSheet
          title="Select Category"
          categoriesTree={categoriesTree}
          accounts={accounts}
          excludeAccountId={excludeAccountId}
          categoryId={categoryId}
          groupId={groupId}
          transferAccountId={transferAccountId}
          placeholder={placeholder}
          txContext={txContext}
          allowTransferAccounts={allowTransferAccounts}
          allowGroupSelect={allowGroupSelect}
          showSuggestions={showSuggestions}
          zIndex={82}
          onSelect={onChange}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}
