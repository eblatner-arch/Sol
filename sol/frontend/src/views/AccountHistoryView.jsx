import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, formatMoney } from '../api';
import { BALANCE_SERIES_COLORS } from '../categoryMeta';
import AccountIcon from '../components/AccountIcon';
import { BalanceHistoryChart } from '../components/Charts';
import { useConfirm } from '../components/ConfirmDialog';

function isZillowOrProperty(acct) {
  return Boolean((acct?.zillow_zpid || '').trim()) || acct?.account_type === 'asset';
}

function getSourceLabel(source) {
  switch ((source || '').toLowerCase()) {
    case 'zillow':
      return 'Zillow';
    case 'manual':
      return 'Manual';
    case 'csv':
      return 'CSV';
    case 'closed':
      return 'Closed';
    default:
      return 'Plaid';
  }
}

export default function AccountHistoryView({
  accounts = [],
  initialFilter = {},
  onDataChanged,
  onNavigate,
  notify,
}) {
  const confirm = useConfirm();

  const openAccounts = useMemo(
    () => accounts.filter((a) => !a.is_hidden && !a.is_closed),
    [accounts]
  );
  const investmentAccounts = useMemo(
    () => openAccounts.filter((a) => a.account_type === 'investment'),
    [openAccounts]
  );
  const propertyAccounts = useMemo(
    () => openAccounts.filter((a) => isZillowOrProperty(a)),
    [openAccounts]
  );

  // Determine initial selection from initialFilter ({ account_id } or { group })
  const [selection, setSelection] = useState(() => {
    if (initialFilter?.account_id) {
      return { type: 'account', accountId: Number(initialFilter.account_id) };
    }
    if (initialFilter?.group) {
      return { type: 'group', group: String(initialFilter.group) };
    }
    if (investmentAccounts.length > 0) {
      return { type: 'group', group: 'investments' };
    }
    if (propertyAccounts.length > 0) {
      return { type: 'group', group: 'zillow' };
    }
    return { type: 'group', group: 'investments' };
  });

  const [history, setHistory] = useState(
    () =>
      api.getCachedBalanceHistory(
        selection.type === 'account' ? { account_id: selection.accountId } : { group: selection.group }
      ) || null
  );
  const [scrubPoint, setScrubPoint] = useState(null);
  const [showLogForm, setShowLogForm] = useState(false);
  const [logForm, setLogForm] = useState(() => ({
    account_id: '',
    balance_date: new Date().toISOString().slice(0, 10),
    current_balance: '',
  }));
  const [savingLog, setSavingLog] = useState(false);
  const [refreshingZillowId, setRefreshingZillowId] = useState(null);
  const [enablingDaily, setEnablingDaily] = useState(false);
  const [showAllSnapshots, setShowAllSnapshots] = useState(false);
  const [snapshotsExpanded, setSnapshotsExpanded] = useState(null);
  const [returnPeriod, setReturnPeriod] = useState('total'); // 'total' | '1D' | '1M' | 'YTD' | '1Y'
  const [tickerReturns, setTickerReturns] = useState({});
  const [returnsError, setReturnsError] = useState(false);

  const reqRef = useRef(0);

  const loadHistory = useCallback(() => {
    const reqId = ++reqRef.current;
    const params =
      selection.type === 'account'
        ? { account_id: selection.accountId }
        : { group: selection.group };

    return api
      .getBalanceHistory(params)
      .then((res) => {
        if (reqId !== reqRef.current) return;
        setHistory(res);
        setScrubPoint(null);
      })
      .catch((err) => {
        if (reqId === reqRef.current) notify(err.message);
      });
  }, [selection, notify]);

  const [liveTick, setLiveTick] = useState(0);

  useEffect(() => {
    function onLive() {
      setLiveTick((t) => t + 1);
    }
    window.addEventListener('sol:data-changed', onLive);
    return () => window.removeEventListener('sol:data-changed', onLive);
  }, []);

  useEffect(() => {
    const reqId = ++reqRef.current;
    const params =
      selection.type === 'account'
        ? { account_id: selection.accountId }
        : { group: selection.group };

    api
      .getBalanceHistory(params)
      .then((res) => {
        if (reqId !== reqRef.current) return;
        setHistory(res);
        setScrubPoint(null);
      })
      .catch((err) => {
        if (reqId === reqRef.current) notify(err.message);
      });
  }, [selection, notify, liveTick]);

  const activeAccount = useMemo(() => {
    if (selection.type !== 'account') return null;
    return (
      history?.accounts?.[0] ||
      accounts.find((a) => Number(a.id) === Number(selection.accountId)) ||
      null
    );
  }, [selection, history, accounts]);

  // Identify which family tab is active ('investments' | 'zillow' | 'other')
  const activeFamily = useMemo(() => {
    if (selection.type === 'group') {
      if (selection.group === 'zillow' || selection.group === 'properties' || selection.group === 'real_estate') {
        return 'zillow';
      }
      return 'investments';
    }
    if (activeAccount) {
      if (activeAccount.account_type === 'investment') return 'investments';
      if (isZillowOrProperty(activeAccount)) return 'zillow';
    }
    return 'other';
  }, [selection, activeAccount]);

  const displayedAccounts = useMemo(() => history?.accounts || [], [history]);
  const points = useMemo(() => history?.points || [], [history]);
  const snapshots = useMemo(() => history?.snapshots || [], [history]);
  const holdings = useMemo(() => history?.holdings || [], [history]);
  const summary = history?.summary || {};

  const holdingsTotal = useMemo(
    () => holdings.reduce((acc, h) => acc + Number(h.institution_value || 0), 0),
    [holdings]
  );

  const holdingsCostStats = useMemo(() => {
    let valWithBasis = 0;
    let totalBasis = 0;
    for (const h of holdings) {
      const cb = Number(h.cost_basis);
      if (Number.isFinite(cb) && cb > 0) {
        totalBasis += cb;
        valWithBasis += Number(h.institution_value || 0);
      }
    }
    if (totalBasis <= 0) return null;
    const gain = valWithBasis - totalBasis;
    const pct = (gain / totalBasis) * 100;
    return { gain, pct };
  }, [holdings]);

  const publicTickers = useMemo(() => {
    const out = [];
    const seen = new Set();
    for (const h of holdings) {
      const sym = (h.ticker_symbol || '').trim().toUpperCase();
      if (!sym || seen.has(sym)) continue;
      const isCash = (h.security_type || '').toLowerCase() === 'cash' || /^[A-Z]{3}XX$/.test(sym);
      if (isCash || !/^[A-Z0-9.-]{1,6}$/.test(sym)) continue;
      seen.add(sym);
      out.push(sym);
    }
    return out;
  }, [holdings]);

  useEffect(() => {
    if (returnPeriod === 'total' || publicTickers.length === 0) return undefined;
    const missing = publicTickers.filter((sym) => !(sym in tickerReturns));
    if (missing.length === 0) return undefined;

    let active = true;
    api
      .getTickerReturns(missing)
      .then((res) => {
        if (!active) return;
        setReturnsError(false);
        setTickerReturns((prev) => ({ ...prev, ...(res?.returns || {}) }));
      })
      .catch(() => {
        if (active) setReturnsError(true);
      });
    return () => {
      active = false;
    };
  }, [returnPeriod, publicTickers, tickerReturns]);

  const isCombined = selection.type === 'group' && displayedAccounts.length > 1;
  const isSingleZillow =
    selection.type === 'account' && Boolean((activeAccount?.zillow_zpid || '').trim());
  const isZillowFamily = activeFamily === 'zillow';
  const showSnapshots = snapshotsExpanded !== null ? snapshotsExpanded : isZillowFamily;

  // Detect any Plaid investment accounts currently on 'monthly' cadence
  const monthlyPlaidInvestments = useMemo(
    () =>
      displayedAccounts.filter(
        (a) =>
          !a.is_closed &&
          a.account_type === 'investment' &&
          a.institution_provider === 'plaid' &&
          (a.sync_cadence || 'monthly') === 'monthly'
      ),
    [displayedAccounts]
  );

  // Compute per-snapshot delta vs previous snapshot of the same account
  const snapshotsWithDelta = useMemo(() => {
    const asc = [...snapshots].reverse();
    const prevByAcct = new Map();
    const withDelta = asc.map((s) => {
      const prev = prevByAcct.get(s.account_id);
      const delta = prev !== undefined ? Number(s.current_balance) - prev : null;
      prevByAcct.set(s.account_id, Number(s.current_balance));
      return { ...s, delta };
    });
    return withDelta.reverse();
  }, [snapshots]);

  const visibleSnapshots = showAllSnapshots
    ? snapshotsWithDelta
    : snapshotsWithDelta.slice(0, 20);

  // Latest or scrubbed point for breakdown values
  const breakdownPoint = scrubPoint || (points.length > 0 ? points[points.length - 1] : null);
  const breakdownTotal = useMemo(() => {
    if (!breakdownPoint) return 0;
    return Number(breakdownPoint.total || 0);
  }, [breakdownPoint]);

  async function handleEnableDailySync() {
    if (monthlyPlaidInvestments.length === 0) return;
    setEnablingDaily(true);
    try {
      await Promise.all(
        monthlyPlaidInvestments.map((a) => api.updateAccount(a.id, { sync_cadence: 'daily' }))
      );
      notify(
        `Switched ${monthlyPlaidInvestments.length} investment account${monthlyPlaidInvestments.length > 1 ? 's' : ''} to daily sync`
      );
      await loadHistory();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setEnablingDaily(false);
    }
  }

  async function handleRefreshZillow(acct) {
    if (!acct?.id) return;
    setRefreshingZillowId(acct.id);
    try {
      const res = await api.refreshZillowAccount(acct.id);
      notify(`Updated Zestimate for ${acct.name}: ${formatMoney(res.zestimate, { decimals: 0 })}`);
      await loadHistory();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setRefreshingZillowId(null);
    }
  }

  function openLogSnapshotForm() {
    const defaultAcct =
      selection.type === 'account'
        ? activeAccount
        : displayedAccounts[0] || openAccounts[0] || null;
    setLogForm({
      account_id: defaultAcct ? String(defaultAcct.id) : '',
      balance_date: new Date().toISOString().slice(0, 10),
      current_balance:
        defaultAcct?.current_balance !== null && defaultAcct?.current_balance !== undefined
          ? String(defaultAcct.current_balance)
          : '',
    });
    setShowLogForm(true);
  }

  async function handleSubmitBalanceLog(e) {
    e.preventDefault();
    const acctId = Number(logForm.account_id);
    const val = Number(logForm.current_balance);
    if (!acctId || Number.isNaN(val)) {
      notify('Enter a valid account and balance amount.');
      return;
    }
    setSavingLog(true);
    try {
      await api.submitBalanceCheckin({
        balance_date: logForm.balance_date || undefined,
        entries: [{ account_id: acctId, current_balance: val }],
      });
      notify('Balance snapshot saved');
      setShowLogForm(false);
      await loadHistory();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setSavingLog(false);
    }
  }

  async function handleDeleteSnapshot(snap) {
    const ok = await confirm({
      title: 'Delete Balance Snapshot?',
      message: `Remove ${formatMoney(snap.current_balance)} on ${snap.balance_date} for "${snap.account_name}"?`,
      confirmLabel: 'Delete Snapshot',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteBalanceSnapshot(snap.id);
      notify('Snapshot removed');
      await loadHistory();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  const chartTitle = useMemo(() => {
    if (selection.type === 'account' && activeAccount) {
      return activeAccount.name;
    }
    if (isZillowFamily) {
      return propertyAccounts.length > 1 ? 'All Properties (Combined)' : propertyAccounts[0]?.name || 'Property Value';
    }
    return investmentAccounts.length > 1 ? 'All Investments (Combined)' : investmentAccounts[0]?.name || 'Investments';
  }, [selection, activeAccount, isZillowFamily, propertyAccounts, investmentAccounts]);

  const chartSubtitle = useMemo(() => {
    if (selection.type === 'account' && activeAccount) {
      const parts = [
        activeAccount.zillow_zpid ? 'Zillow Zestimate' : activeAccount.institution_name || 'Manual',
        activeAccount.mask ? `··${activeAccount.mask}` : null,
        activeAccount.sync_cadence ? `${activeAccount.sync_cadence} sync` : null,
      ].filter(Boolean);
      return parts.join(' · ');
    }
    return `${displayedAccounts.length} account${displayedAccounts.length === 1 ? '' : 's'} combined · Hover or drag across chart to inspect daily values`;
  }, [selection, activeAccount, displayedAccounts]);

  const propMeta = activeAccount?.property_meta || {};
  const hasPropSpecs =
    isSingleZillow &&
    (propMeta.address ||
      propMeta.bedrooms ||
      propMeta.bathrooms ||
      propMeta.living_area ||
      propMeta.rent_zestimate ||
      propMeta.last_sold_price);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Family Switcher + Account Selector Rail */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {investmentAccounts.length > 0 && propertyAccounts.length > 0 && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <div className="segmented" role="tablist" aria-label="Asset group">
              <button
                type="button"
                role="tab"
                aria-selected={activeFamily === 'investments'}
                className={activeFamily === 'investments' ? 'active' : ''}
                onClick={() => {
                  setSnapshotsExpanded(null);
                  setSelection({ type: 'group', group: 'investments' });
                }}
              >
                Investments ({investmentAccounts.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeFamily === 'zillow'}
                className={activeFamily === 'zillow' ? 'active' : ''}
                onClick={() => {
                  setSnapshotsExpanded(null);
                  if (propertyAccounts.length === 1) {
                    setSelection({ type: 'account', accountId: propertyAccounts[0].id });
                  } else {
                    setSelection({ type: 'group', group: 'zillow' });
                  }
                }}
              >
                Properties &amp; Zillow ({propertyAccounts.length})
              </button>
            </div>
          </div>
        )}

        {/* Account pills within active family */}
        {activeFamily === 'investments' && investmentAccounts.length > 0 && (
          <div className="pill-rail" role="tablist" aria-label="Investment accounts">
            {investmentAccounts.length > 1 && (
              <button
                type="button"
                role="tab"
                aria-selected={selection.type === 'group' && selection.group === 'investments'}
                className={`filter-pill ${selection.type === 'group' && selection.group === 'investments' ? 'active' : ''}`}
                onClick={() => setSelection({ type: 'group', group: 'investments' })}
              >
                All Investments ({investmentAccounts.length})
              </button>
            )}
            {investmentAccounts.map((acct) => (
              <button
                key={acct.id}
                type="button"
                role="tab"
                aria-selected={selection.type === 'account' && Number(selection.accountId) === Number(acct.id)}
                className={`filter-pill ${selection.type === 'account' && Number(selection.accountId) === Number(acct.id) ? 'active' : ''}`}
                onClick={() => setSelection({ type: 'account', accountId: acct.id })}
              >
                {acct.name}
              </button>
            ))}
          </div>
        )}

        {activeFamily === 'zillow' && propertyAccounts.length > 0 && (
          <div className="pill-rail" role="tablist" aria-label="Properties">
            {propertyAccounts.length > 1 && (
              <button
                type="button"
                role="tab"
                aria-selected={selection.type === 'group' && selection.group === 'zillow'}
                className={`filter-pill ${selection.type === 'group' && selection.group === 'zillow' ? 'active' : ''}`}
                onClick={() => setSelection({ type: 'group', group: 'zillow' })}
              >
                All Properties ({propertyAccounts.length})
              </button>
            )}
            {propertyAccounts.map((acct) => (
              <button
                key={acct.id}
                type="button"
                role="tab"
                aria-selected={selection.type === 'account' && Number(selection.accountId) === Number(acct.id)}
                className={`filter-pill ${selection.type === 'account' && Number(selection.accountId) === Number(acct.id) ? 'active' : ''}`}
                onClick={() => setSelection({ type: 'account', accountId: acct.id })}
              >
                {acct.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Main Balance History Chart Panel */}
      <section className="panel">
        <div className="panel-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: 12, minWidth: 0 }}>
            {selection.type === 'account' && activeAccount && (
              <AccountIcon account={activeAccount} size={38} />
            )}
            <div style={{ minWidth: 0 }}>
              <h2 className="panel-title">{chartTitle}</h2>
              <p className="panel-subtitle">{chartSubtitle}</p>
            </div>
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {isSingleZillow && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                disabled={refreshingZillowId === activeAccount.id}
                onClick={() => handleRefreshZillow(activeAccount)}
              >
                {refreshingZillowId === activeAccount.id ? 'Refreshing…' : 'Refresh Zestimate'}
              </button>
            )}
            <button
              type="button"
              className={`btn btn-sm ${showLogForm ? 'btn-subtle' : 'btn-primary'}`}
              onClick={() => (showLogForm ? setShowLogForm(false) : openLogSnapshotForm())}
            >
              {showLogForm ? 'Close' : '+ Log Balance'}
            </button>
          </div>
        </div>

        {showLogForm && (
          <form
            onSubmit={handleSubmitBalanceLog}
            style={{
              padding: 16,
              background: 'var(--bg-canvas)',
              borderBottom: '1px solid var(--border-hairline)',
            }}
          >
            <div className="form-grid">
              {displayedAccounts.length > 1 && (
                <div className="field">
                  <label htmlFor="log-bal-acct">Account</label>
                  <select
                    id="log-bal-acct"
                    className="select"
                    value={logForm.account_id}
                    onChange={(e) => setLogForm({ ...logForm, account_id: e.target.value })}
                    required
                  >
                    {displayedAccounts.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.name}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <div className="field">
                <label htmlFor="log-bal-date">Snapshot Date</label>
                <input
                  id="log-bal-date"
                  type="date"
                  className="input mono"
                  value={logForm.balance_date}
                  onChange={(e) => setLogForm({ ...logForm, balance_date: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor="log-bal-amt">Balance Value ($)</label>
                <input
                  id="log-bal-amt"
                  type="number"
                  step="0.01"
                  className="input num"
                  placeholder="294829.00"
                  value={logForm.current_balance}
                  onChange={(e) => setLogForm({ ...logForm, current_balance: e.target.value })}
                  required
                />
              </div>
            </div>
            <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowLogForm(false)}>
                Cancel
              </button>
              <button type="submit" className="btn btn-primary btn-sm" disabled={savingLog}>
                {savingLog ? 'Saving…' : 'Save Snapshot'}
              </button>
            </div>
          </form>
        )}

        <div className="panel-body">
          {!history ? (
            <div style={{ padding: '42px 16px', textAlign: 'center', color: 'var(--ink-muted)', fontSize: 13 }}>
              Loading balance history…
            </div>
          ) : (
            <BalanceHistoryChart
              points={points}
              accounts={displayedAccounts}
              accentColor={isZillowFamily ? 'var(--accent-income)' : 'var(--accent-sol)'}
              wholeDollars={isZillowFamily}
              emptyMessage={
                isZillowFamily
                  ? 'No Zestimate history yet. Tap Refresh Zestimate or + Log Balance to start tracking value.'
                  : 'No balance history yet. Balances record automatically on sync, or tap + Log Balance to add historical points.'
              }
              onActiveDateChange={setScrubPoint}
            />
          )}

          {/* Summary Stat Strip */}
          {points.length > 0 && (
            <div className="balance-stat-strip">
              <div className="balance-stat-cell">
                <span className="balance-stat-label">All-Time High</span>
                <span className="balance-stat-val num">
                  {formatMoney(summary.high_value || 0, { decimals: 0 })}
                </span>
                {summary.high_date && (
                  <span className="balance-stat-sub mono">{summary.high_date}</span>
                )}
              </div>
              <div className="balance-stat-cell">
                <span className="balance-stat-label">All-Time Low</span>
                <span className="balance-stat-val num">
                  {formatMoney(summary.low_value || 0, { decimals: 0 })}
                </span>
                {summary.low_date && (
                  <span className="balance-stat-sub mono">{summary.low_date}</span>
                )}
              </div>
              <div className="balance-stat-cell">
                <span className="balance-stat-label">Data Points</span>
                <span className="balance-stat-val num">{points.length}</span>
                <span className="balance-stat-sub">
                  {summary.snapshot_count || 0} snapshot{summary.snapshot_count === 1 ? '' : 's'}
                </span>
              </div>
              <div className="balance-stat-cell">
                <span className="balance-stat-label">Last Updated</span>
                <span className="balance-stat-val mono" style={{ fontSize: 13.5 }}>
                  {summary.latest_date || '—'}
                </span>
                <span className="balance-stat-sub">
                  {selection.type === 'account' && activeAccount
                    ? activeAccount.zillow_zpid
                      ? 'Zillow'
                      : activeAccount.sync_cadence || 'manual'
                    : `${displayedAccounts.length} accounts`}
                </span>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Helpful Daily Sync Callout for Monthly Plaid Investments */}
      {monthlyPlaidInvestments.length > 0 && (
        <section className="panel" style={{ borderColor: 'var(--border-strong)' }}>
          <div className="panel-body" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            <div style={{ minWidth: 0, flex: '1 1 240px' }}>
              <div style={{ fontWeight: 700, fontSize: 13.5 }}>
                Want daily balance points on this graph?
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 2, lineHeight: 1.45 }}>
                {monthlyPlaidInvestments.map((a) => a.name).join(', ')}{' '}
                {monthlyPlaidInvestments.length === 1 ? 'is' : 'are'} currently set to <strong>Monthly</strong> sync. Switching to <strong>Daily</strong> records a balance point every day at $0 extra via Plaid.
              </div>
            </div>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={enablingDaily}
              onClick={handleEnableDailySync}
            >
              {enablingDaily ? 'Updating…' : 'Enable Daily Sync'}
            </button>
          </div>
        </section>
      )}

      {/* Combined Accounts Breakdown */}
      {isCombined && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Accounts Included</h2>
              <p className="panel-subtitle">
                {scrubPoint ? `Balances on ${scrubPoint.date}` : 'Tap any account to view its individual line graph'}
              </p>
            </div>
          </div>
          <div>
            {displayedAccounts.map((acct, idx) => {
              const color = BALANCE_SERIES_COLORS[idx % BALANCE_SERIES_COLORS.length];
              const rawVal =
                breakdownPoint?.by_account?.[String(acct.id)] ?? acct.current_balance ?? 0;
              const val = Number(rawVal || 0);
              const sharePct =
                breakdownTotal > 0 ? Math.max(0, Math.min(100, (val / breakdownTotal) * 100)) : 0;

              return (
                <div
                  key={acct.id}
                  role="button"
                  tabIndex={0}
                  className="tx-feed-row"
                  onClick={() => setSelection({ type: 'account', accountId: acct.id })}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      setSelection({ type: 'account', accountId: acct.id });
                    }
                  }}
                >
                  <AccountIcon account={acct} size={34} />
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
                      <span style={{ width: 8, height: 8, borderRadius: 99, background: color, flexShrink: 0 }} />
                      <span style={{ fontWeight: 700, fontSize: 13.5, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {acct.name}
                      </span>
                      {acct.mask && (
                        <span className="mono" style={{ color: 'var(--ink-muted)', fontSize: 12 }}>
                          ··{acct.mask}
                        </span>
                      )}
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>
                      {acct.zillow_zpid ? 'Zillow' : acct.institution_name || 'Manual'} · {acct.sync_cadence} · {sharePct.toFixed(1)}% share
                    </div>
                  </div>
                  <div style={{ textAlign: 'right', flexShrink: 0 }}>
                    <div className="num amt-positive" style={{ fontWeight: 700, fontSize: 14 }}>
                      {formatMoney(val, { decimals: 0 })}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Zillow Property Metadata Card */}
      {hasPropSpecs && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Property Details</h2>
              {propMeta.address && <p className="panel-subtitle">{propMeta.address}</p>}
            </div>
            {activeAccount.zillow_url && (
              <a
                href={activeAccount.zillow_url}
                target="_blank"
                rel="noreferrer"
                className="btn btn-subtle btn-sm"
                style={{ textDecoration: 'none' }}
              >
                Open on Zillow ↗
              </a>
            )}
          </div>
          <div className="panel-body">
            <div className="balance-stat-strip" style={{ marginTop: 0, paddingTop: 0, borderTop: 'none' }}>
              {propMeta.rent_zestimate ? (
                <div className="balance-stat-cell">
                  <span className="balance-stat-label">Rent Zestimate</span>
                  <span className="balance-stat-val num">
                    {formatMoney(propMeta.rent_zestimate, { decimals: 0 })}/mo
                  </span>
                </div>
              ) : null}
              {propMeta.last_sold_price ? (
                <div className="balance-stat-cell">
                  <span className="balance-stat-label">Last Sold</span>
                  <span className="balance-stat-val num">
                    {formatMoney(propMeta.last_sold_price, { decimals: 0 })}
                  </span>
                </div>
              ) : null}
              {(propMeta.bedrooms || propMeta.bathrooms) ? (
                <div className="balance-stat-cell">
                  <span className="balance-stat-label">Layout</span>
                  <span className="balance-stat-val">
                    {propMeta.bedrooms || '—'} bd · {propMeta.bathrooms || '—'} ba
                  </span>
                </div>
              ) : null}
              {propMeta.living_area ? (
                <div className="balance-stat-cell">
                  <span className="balance-stat-label">Living Area</span>
                  <span className="balance-stat-val num">
                    {Number(propMeta.living_area).toLocaleString()} sqft
                  </span>
                </div>
              ) : null}
            </div>
          </div>
        </section>
      )}

      {/* Investment Holdings Breakdown (from /investments/holdings/get) */}
      {!isZillowFamily && holdings.length > 0 && (
        <section className="panel">
          <div className="panel-header" style={{ flexWrap: 'wrap', gap: 10 }}>
            <div>
              <h2 className="panel-title">Holdings</h2>
              <p className="panel-subtitle">
                {holdings.length} position{holdings.length === 1 ? '' : 's'} · Synced via Plaid Investments
              </p>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              {publicTickers.length > 0 && (
                <div className="segmented" role="tablist" aria-label="Holding return period">
                  {[
                    { id: 'total', label: 'Total' },
                    { id: '1D', label: '1D' },
                    { id: '1M', label: '1M' },
                    { id: 'YTD', label: 'YTD' },
                    { id: '1Y', label: '1Y' },
                  ].map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      role="tab"
                      aria-selected={returnPeriod === opt.id}
                      className={returnPeriod === opt.id ? 'active' : ''}
                      onClick={() => setReturnPeriod(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              )}
              <div style={{ textAlign: 'right' }}>
                <div className="num amt-positive" style={{ fontWeight: 800, fontSize: 15 }}>
                  {formatMoney(holdingsTotal)}
                </div>
                {returnPeriod === 'total' && holdingsCostStats && (
                  <div
                    className={`num ${holdingsCostStats.gain >= 0 ? 'amt-positive' : 'amt-over'}`}
                    style={{ fontSize: 11.5 }}
                  >
                    {formatMoney(holdingsCostStats.gain, { signed: true, decimals: 0 })} (
                    {holdingsCostStats.pct >= 0 ? '+' : ''}
                    {holdingsCostStats.pct.toFixed(1)}%)
                  </div>
                )}
              </div>
            </div>
          </div>
          <div>
            {holdings.map((h) => {
              const qtyLabel = `${Number(h.quantity || 0).toLocaleString(undefined, { maximumFractionDigits: 4 })} sh`;
              const priceLabel =
                h.institution_price !== null && h.institution_price !== undefined
                  ? `@ ${formatMoney(h.institution_price)}`
                  : null;
              const subParts = [
                qtyLabel,
                priceLabel,
                `${Number(h.portfolio_pct || 0).toFixed(1)}%`,
                isCombined ? h.account_name : null,
              ].filter(Boolean);
              const hasGain = h.gain_loss !== null && h.gain_loss !== undefined;
              const ticker = (h.ticker_symbol || '').trim().toUpperCase();
              const isEligibleTicker =
                Boolean(ticker) &&
                (h.security_type || '').toLowerCase() !== 'cash' &&
                !/^[A-Z]{3}XX$/.test(ticker) &&
                /^[A-Z0-9.-]{1,6}$/.test(ticker);
              const tickerData = isEligibleTicker ? tickerReturns[ticker] : undefined;
              const periodPct =
                returnPeriod !== 'total' && tickerData ? tickerData[returnPeriod] : null;
              const isPendingQuote =
                returnPeriod !== 'total' && isEligibleTicker && tickerData === undefined && !returnsError;

              return (
                <div key={`${h.account_id}-${h.security_id}`} className="tx-feed-row" style={{ cursor: 'default' }}>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                      {h.ticker_symbol && (
                        <span className="badge badge-neutral mono" style={{ fontSize: 10.5, padding: '1px 7px', fontWeight: 700 }}>
                          {h.ticker_symbol}
                        </span>
                      )}
                      <span style={{ fontWeight: 700, fontSize: 13.5 }}>
                        {h.security_name}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>
                      {subParts.join(' · ')}
                    </div>
                  </div>
                  <div style={{ textAlign: 'right', flexShrink: 0 }}>
                    <div className="num" style={{ fontWeight: 700, fontSize: 14 }}>
                      {formatMoney(h.institution_value)}
                    </div>
                    {returnPeriod === 'total' ? (
                      hasGain && (
                        <div
                          className={`num ${h.gain_loss >= 0 ? 'amt-positive' : 'amt-over'}`}
                          style={{ fontSize: 11.5 }}
                        >
                          {formatMoney(h.gain_loss, { signed: true, decimals: 0 })}
                          {h.gain_loss_pct !== null && h.gain_loss_pct !== undefined
                            ? ` (${h.gain_loss_pct >= 0 ? '+' : ''}${Number(h.gain_loss_pct).toFixed(1)}%)`
                            : ''}
                        </div>
                      )
                    ) : isPendingQuote ? (
                      <div className="num" style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                        …
                      </div>
                    ) : (
                      periodPct !== null &&
                      periodPct !== undefined && (
                        <div
                          className={`num ${periodPct >= 0 ? 'amt-positive' : 'amt-over'}`}
                          style={{ fontSize: 11.5 }}
                        >
                          {periodPct >= 0 ? '+' : ''}
                          {Number(periodPct).toFixed(1)}% {returnPeriod}
                        </div>
                      )
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Recorded Balance Snapshots Log */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Balance Snapshots</h2>
            <p className="panel-subtitle">
              {snapshotsWithDelta.length} recorded value{snapshotsWithDelta.length === 1 ? '' : 's'} powering this graph
            </p>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {selection.type === 'account' && activeAccount && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() => onNavigate('transactions', { account_id: activeAccount.id })}
              >
                Transactions
              </button>
            )}
            <button
              type="button"
              className="btn btn-subtle btn-sm"
              aria-expanded={showSnapshots}
              onClick={() => setSnapshotsExpanded(!showSnapshots)}
            >
              {showSnapshots
                ? 'Hide Snapshots'
                : `Show Snapshots (${snapshotsWithDelta.length})`}
            </button>
          </div>
        </div>

        {showSnapshots && (
          visibleSnapshots.length === 0 ? (
            <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
              No balance snapshots recorded yet.
            </div>
          ) : (
            <div>
              {visibleSnapshots.map((snap) => (
                <div key={snap.id} className="tx-feed-row" style={{ cursor: 'default' }}>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span className="mono" style={{ fontWeight: 700, fontSize: 13 }}>
                        {snap.balance_date}
                      </span>
                      <span className="pill">{getSourceLabel(snap.source)}</span>
                    </div>
                    {isCombined && (
                      <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>
                        {snap.account_name}
                      </div>
                    )}
                  </div>

                  <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
                    <div style={{ textAlign: 'right' }}>
                      <div className="num" style={{ fontWeight: 700, fontSize: 14 }}>
                        {formatMoney(snap.current_balance, {
                          decimals: Math.abs(snap.current_balance - Math.round(snap.current_balance)) < 0.005 ? 0 : 2,
                        })}
                      </div>
                      {snap.delta !== null && snap.delta !== 0 && (
                        <div
                          className={`num ${snap.delta > 0 ? 'amt-positive' : 'amt-over'}`}
                          style={{ fontSize: 11.5 }}
                        >
                          {formatMoney(snap.delta, { signed: true, decimals: 0 })}
                        </div>
                      )}
                    </div>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      style={{ padding: '4px 8px', fontSize: 11.5, color: 'var(--ink-muted)' }}
                      title="Delete this snapshot"
                      aria-label={`Delete snapshot from ${snap.balance_date}`}
                      onClick={() => handleDeleteSnapshot(snap)}
                    >
                      ✕
                    </button>
                  </div>
                </div>
              ))}

              {snapshotsWithDelta.length > 20 && (
                <div style={{ padding: '12px 16px', textAlign: 'center', borderTop: '1px solid var(--border-hairline)' }}>
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    onClick={() => setShowAllSnapshots((v) => !v)}
                  >
                    {showAllSnapshots
                      ? 'Show Recent 20'
                      : `Show All ${snapshotsWithDelta.length} Snapshots`}
                  </button>
                </div>
              )}
            </div>
          )
        )}
      </section>
    </div>
  );
}
