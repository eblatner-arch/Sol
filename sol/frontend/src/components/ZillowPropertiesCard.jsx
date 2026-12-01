import { useEffect, useState } from 'react';
import { api, formatMoney } from '../api';
import { useConfirm } from './ConfirmDialog';

function formatSpecs(meta) {
  if (!meta) return '';
  const parts = [];
  if (meta.property_type) parts.push(meta.property_type);
  if (meta.bedrooms != null) parts.push(`${meta.bedrooms} bd`);
  if (meta.bathrooms != null) parts.push(`${meta.bathrooms} ba`);
  if (meta.living_area != null) parts.push(`${Number(meta.living_area).toLocaleString()} sq ft`);
  if (meta.year_built) parts.push(`Built ${meta.year_built}`);
  return parts.join(' · ');
}

export default function ZillowPropertiesCard({ accounts = [], onDataChanged, notify }) {
  const confirm = useConfirm();
  const [zSettings, setZSettings] = useState({ configured: false, host: 'zillow-scraper-api2.p.rapidapi.com' });
  const [showKeyForm, setShowKeyForm] = useState(false);
  const [showAddForm, setShowAddForm] = useState(false);
  const [refreshingId, setRefreshingId] = useState(null);
  const [submitting, setSubmitting] = useState(false);

  const [keyForm, setKeyForm] = useState({
    rapidapi_key: '',
    rapidapi_zillow_host: 'zillow-scraper-api2.p.rapidapi.com',
  });

  const [propForm, setPropForm] = useState({
    zillow_zpid: '',
    name: '',
    sync_cadence: 'weekly',
    sync_day: 1,
    initial_balance: '',
  });

  useEffect(() => {
    let active = true;
    api
      .getZillowSettings()
      .then((res) => {
        if (!active) return;
        setZSettings(res);
        setKeyForm((prev) => ({ ...prev, rapidapi_zillow_host: res.host || prev.rapidapi_zillow_host }));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const zillowAccounts = accounts.filter((a) => Boolean(a.zillow_zpid) && !a.is_closed);

  async function handleSaveKey(e) {
    e.preventDefault();
    try {
      const res = await api.saveZillowSettings({
        rapidapi_key: keyForm.rapidapi_key.trim() || undefined,
        rapidapi_zillow_host: keyForm.rapidapi_zillow_host.trim() || undefined,
      });
      setZSettings(res);
      setKeyForm((prev) => ({ ...prev, rapidapi_key: '' }));
      setShowKeyForm(false);
      if (notify) notify('Saved encrypted RapidAPI Zillow key');
    } catch (err) {
      if (notify) notify(err.message);
    }
  }

  async function handleAddProperty(e) {
    e.preventDefault();
    if (!propForm.zillow_zpid.trim()) return;
    setSubmitting(true);
    try {
      const res = await api.createZillowProperty({
        zillow_zpid: propForm.zillow_zpid.trim(),
        name: propForm.name.trim() || undefined,
        sync_cadence: propForm.sync_cadence,
        sync_day: Number(propForm.sync_day) || 1,
        initial_balance: propForm.initial_balance !== '' ? Number(propForm.initial_balance) : undefined,
        fetch_now: true,
      });
      setPropForm({ zillow_zpid: '', name: '', sync_cadence: 'weekly', sync_day: 1, initial_balance: '' });
      setShowAddForm(false);
      if (res.sync?.zestimate != null) {
        if (notify) notify(`Added "${res.name}" · Zestimate ${formatMoney(res.sync.zestimate, { decimals: 0 })}`);
      } else if (res.sync_error) {
        if (notify) notify(`Added "${res.name}" (Zestimate fetch failed: ${res.sync_error})`);
      } else {
        if (notify) notify(`Added "${res.name}" · Add your RapidAPI key to auto-refresh Zestimate`);
      }
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      setSubmitting(false);
    }
  }

  async function handleRefresh(acct) {
    setRefreshingId(acct.id);
    try {
      const res = await api.refreshZillowAccount(acct.id);
      if (notify) notify(`${acct.name}: updated Zestimate to ${formatMoney(res.zestimate, { decimals: 0 })}`);
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      if (onDataChanged) await onDataChanged();
      setRefreshingId(null);
    }
  }

  async function handleScheduleChange(acct, cadence, day) {
    try {
      await api.updateAccount(acct.id, {
        sync_cadence: cadence,
        sync_day: Number(day) || 1,
      });
      if (notify) notify(`Updated Zillow refresh schedule for ${acct.name}`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      if (notify) notify(err.message);
    }
  }

  async function handleDeleteProperty(acct) {
    const ok = await confirm({
      title: `Remove "${acct.name}"?`,
      message: 'This deletes the property asset account and its balance history from Net Worth.',
      confirmLabel: 'Delete Property',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteAccount(acct.id);
      if (notify) notify(`Removed ${acct.name}`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      if (notify) notify(err.message);
    }
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h2 className="panel-title">Zillow Properties</h2>
            <span className={`badge ${zSettings.configured ? 'badge-income' : 'badge-neutral'}`}>
              {zSettings.configured ? 'API Key Saved' : 'API Key Needed'}
            </span>
          </div>
          <p className="panel-subtitle">
            Tracks home Zestimates as asset accounts (automatically offsets your mortgage in Net Worth) · ~4 API calls/month per property.
          </p>
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => setShowKeyForm((v) => !v)}
          >
            {showKeyForm ? 'Hide Key' : 'API Key'}
          </button>
          <button
            type="button"
            className={`btn btn-sm ${showAddForm ? 'btn-subtle' : 'btn-primary'}`}
            onClick={() => setShowAddForm((v) => !v)}
          >
            {showAddForm ? 'Close' : '+ Add Property'}
          </button>
        </div>
      </div>

      {/* Collapsible RapidAPI Key Form */}
      {showKeyForm && (
        <form
          onSubmit={handleSaveKey}
          style={{ padding: 16, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 12 }}
        >
          <div style={{ fontSize: 12, color: 'var(--ink-muted)', lineHeight: 1.5 }}>
            Uses RapidAPI <span className="mono">zillow-scraper-api2</span>. Your key is stored encrypted in Sol (or set <span className="mono">rapidapi_key</span> in the Home Assistant add-on Configuration tab).
          </div>
          <div className="form-grid-2">
            <div className="field">
              <label>RapidAPI Key {zSettings.configured ? '(saved — leave blank to keep)' : ''}</label>
              <input
                className="input"
                type="password"
                value={keyForm.rapidapi_key}
                onChange={(e) => setKeyForm({ ...keyForm, rapidapi_key: e.target.value })}
                placeholder={zSettings.configured ? '••••••••••••' : 'Paste your RapidAPI key'}
              />
            </div>
            <div className="field">
              <label>RapidAPI Host</label>
              <input
                className="input mono"
                value={keyForm.rapidapi_zillow_host}
                onChange={(e) => setKeyForm({ ...keyForm, rapidapi_zillow_host: e.target.value })}
              />
            </div>
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowKeyForm(false)}>Cancel</button>
            <button type="submit" className="btn btn-primary btn-sm">Save API Key</button>
          </div>
        </form>
      )}

      {/* Collapsible Add Property Form */}
      {showAddForm && (
        <form
          onSubmit={handleAddProperty}
          style={{ padding: 16, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 12 }}
        >
          <div className="form-grid-2">
            <div className="field">
              <label>Zillow ZPID or Property URL *</label>
              <input
                className="input"
                placeholder="e.g. 39075378 or https://www.zillow.com/homedetails/39075378_zpid/"
                value={propForm.zillow_zpid}
                onChange={(e) => setPropForm({ ...propForm, zillow_zpid: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label>Nickname (Optional — auto-fills street address)</label>
              <input
                className="input"
                placeholder="e.g. Primary Home"
                value={propForm.name}
                onChange={(e) => setPropForm({ ...propForm, name: e.target.value })}
              />
            </div>
          </div>

          <div className="form-grid">
            <div className="field">
              <label>Auto-Refresh</label>
              <select
                className="select"
                value={propForm.sync_cadence}
                onChange={(e) => setPropForm({ ...propForm, sync_cadence: e.target.value })}
              >
                <option value="weekly">Weekly (~4 calls/mo)</option>
                <option value="monthly">Monthly (1 call/mo)</option>
                <option value="manual">Manual only</option>
              </select>
            </div>
            {propForm.sync_cadence === 'monthly' && (
              <div className="field">
                <label>Day of Month</label>
                <input
                  className="input num"
                  type="number"
                  min={1}
                  max={28}
                  value={propForm.sync_day}
                  onChange={(e) => {
                    const raw = e.target.value;
                    setPropForm({ ...propForm, sync_day: raw === '' ? '' : Number(raw) });
                  }}
                />
              </div>
            )}
            <div className="field">
              <label>Manual Value Fallback ($)</label>
              <input
                className="input num"
                type="number"
                step="1"
                placeholder="Optional if no key yet"
                value={propForm.initial_balance}
                onChange={(e) => setPropForm({ ...propForm, initial_balance: e.target.value })}
              />
            </div>
          </div>

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
            <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowAddForm(false)}>Cancel</button>
            <button type="submit" className="btn btn-primary btn-sm" disabled={submitting}>
              {submitting ? 'Fetching Zestimate…' : 'Add Property'}
            </button>
          </div>
        </form>
      )}

      {/* Property List */}
      <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        {zillowAccounts.length === 0 ? (
          <div style={{ fontSize: 13, color: 'var(--ink-muted)', padding: '6px 0' }}>
            No Zillow properties linked yet. Tap <strong>+ Add Property</strong> and enter a ZPID (or paste any Zillow URL) to pull your Zestimate into Net Worth automatically.
          </div>
        ) : (
          zillowAccounts.map((acct) => {
            const meta = acct.property_meta || {};
            const specs = formatSpecs(meta);
            const currentVal = acct.current_balance != null ? Number(acct.current_balance) : null;
            const lastSold = meta.last_sold_price != null ? Number(meta.last_sold_price) : null;
            const gain = currentVal != null && lastSold != null && lastSold > 0 ? currentVal - lastSold : null;
            const gainPct = gain != null && lastSold ? (gain / lastSold) * 100 : null;

            return (
              <div
                key={acct.id}
                style={{
                  padding: 14,
                  borderRadius: 'var(--radius-sm)',
                  border: '1px solid var(--border-hairline)',
                  background: 'var(--bg-subtle)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12, flexWrap: 'wrap' }}>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span style={{ fontWeight: 750, fontSize: 15 }}>{acct.name}</span>
                      <span className="badge badge-neutral mono" style={{ fontSize: 11 }}>
                        ZPID {acct.zillow_zpid}
                      </span>
                      {acct.zillow_url && (
                        <a
                          href={acct.zillow_url}
                          target="_blank"
                          rel="noreferrer"
                          style={{ fontSize: 12, color: 'var(--accent-sol)', fontWeight: 600, textDecoration: 'none' }}
                        >
                          Zillow ↗
                        </a>
                      )}
                    </div>
                    {meta.address && meta.address !== acct.name && (
                      <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 2 }}>{meta.address}</div>
                    )}
                    {specs && (
                      <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>{specs}</div>
                    )}
                  </div>

                  <div style={{ textAlign: 'right' }}>
                    <div className="num" style={{ fontSize: 19, fontWeight: 800 }}>
                      {currentVal != null ? formatMoney(currentVal, { decimals: 0 }) : '—'}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                      {acct.latest_balance_date ? `Updated ${acct.latest_balance_date}` : 'Not fetched yet'}
                    </div>
                  </div>
                </div>

                {/* Secondary stats: Rent Zestimate & Gain since Last Sale */}
                {(meta.rent_zestimate != null || gain != null) && (
                  <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12, color: 'var(--ink-secondary)' }}>
                    {meta.rent_zestimate != null && (
                      <span>
                        Rent Zestimate: <strong className="num">{formatMoney(meta.rent_zestimate, { decimals: 0 })}/mo</strong>
                      </span>
                    )}
                    {lastSold != null && gain != null && (
                      <span>
                        Last Sold: <strong className="num">{formatMoney(lastSold, { decimals: 0 })}</strong>{' '}
                        <span
                          className="num"
                          style={{
                            fontWeight: 700,
                            color: gain >= 0 ? 'var(--accent-income)' : 'var(--accent-danger)',
                          }}
                        >
                          ({gain >= 0 ? '+' : ''}{formatMoney(gain, { decimals: 0 })} / {gain >= 0 ? '+' : ''}{gainPct.toFixed(1)}%)
                        </span>
                      </span>
                    )}
                  </div>
                )}

                {meta.last_zestimate_error && (
                  <div style={{ fontSize: 12, color: 'var(--accent-danger)' }}>
                    Last error: {meta.last_zestimate_error}
                  </div>
                )}

                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', paddingTop: 6, borderTop: '1px solid var(--border-hairline)' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <select
                      className="select"
                      style={{ height: 32, fontSize: 12, width: 'auto' }}
                      value={acct.sync_cadence === 'manual' ? 'manual' : acct.sync_cadence === 'monthly' ? 'monthly' : 'weekly'}
                      onChange={(e) => handleScheduleChange(acct, e.target.value, acct.sync_day || 1)}
                    >
                      <option value="weekly">Auto-refresh Weekly</option>
                      <option value="monthly">Auto-refresh Monthly</option>
                      <option value="manual">Manual only</option>
                    </select>
                    {acct.sync_cadence === 'monthly' && (
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--ink-muted)' }}>
                        Day
                        <input
                          className="input num"
                          type="number"
                          min={1}
                          max={28}
                          style={{ width: 54, height: 32, fontSize: 12, padding: '0 8px' }}
                          defaultValue={acct.sync_day || 1}
                          onBlur={(e) => handleScheduleChange(acct, 'monthly', Number(e.target.value) || 1)}
                        />
                      </label>
                    )}
                  </div>

                  <div style={{ display: 'flex', gap: 8 }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={refreshingId === acct.id}
                      onClick={() => handleRefresh(acct)}
                    >
                      {refreshingId === acct.id ? 'Refreshing…' : 'Refresh Zestimate'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      style={{ color: 'var(--accent-danger)' }}
                      onClick={() => handleDeleteProperty(acct)}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
