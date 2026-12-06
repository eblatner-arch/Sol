import { useState } from 'react';
import { api, formatMoney } from '../api';
import { getAccountGroupLabel } from '../categoryMeta';
import AccountIcon from './AccountIcon';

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

export default function AccountsPanel({
  accounts = [],
  serverGroupOrder = DEFAULT_ACCOUNT_GROUP_ORDER,
  onNavigate,
  onRefresh,
  notify,
  showEmptyState = false,
}) {
  const [reorderMode, setReorderMode] = useState(false);
  const [optimisticGroupOrder, setOptimisticGroupOrder] = useState(null);
  const [optimisticAccountIds, setOptimisticAccountIds] = useState(null);
  const [savingOrder, setSavingOrder] = useState(false);

  const activeAccounts = accounts.filter((a) => !a.is_hidden && !a.is_closed);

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

  if (groupedEntries.length === 0) {
    if (!showEmptyState) return null;
    return (
      <section className="panel">
        <div className="panel-header">
          <h2 className="panel-title">Accounts</h2>
        </div>
        <div
          className="panel-body"
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 12,
          }}
        >
          <span style={{ color: 'var(--ink-muted)', fontSize: 13.5 }}>
            No active accounts yet
          </span>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => onNavigate('settings', { subTab: 'plaid' })}
          >
            Manage Accounts
          </button>
        </div>
      </section>
    );
  }

  return (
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
  );
}
