import { useRef, useState } from 'react';
import { api, formatMoney } from '../api';

export default function CheckInImportView({
  accounts = [],
  onDataChanged,
  notify,
}) {
  const [snapDate, setSnapDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [showAllAccounts, setShowAllAccounts] = useState(false);
  const [draftBalances, setDraftBalances] = useState({});
  const [savingCheckin, setSavingCheckin] = useState(false);

  // Quick Add Account if empty
  const [quickAcct, setQuickAcct] = useState({
    name: '',
    account_type: 'checking',
    tracking_mode: 'transactions',
    sync_cadence: 'manual',
    initial_balance: '',
  });

  // CSV Transaction Importer State
  const fileInputRef = useRef(null);
  const [dragging, setDragging] = useState(false);
  const [csvFile, setCsvFile] = useState(null);
  const [selectedAccountId, setTargetAccountId] = useState('');
  const targetAccountId = selectedAccountId || (accounts[0] ? String(accounts[0].id) : '');
  const [preset, setPreset] = useState('auto');
  const [customCols, setCustomCols] = useState({
    date_col: '',
    merchant_col: '',
    amount_col: '',
    debit_col: '',
    credit_col: '',
    category_col: '',
    notes_col: '',
    sign_convention: '',
  });
  const [previewResult, setPreviewResult] = useState(null);
  const [committing, setCommitting] = useState(false);

  // Balance CSV Importer State
  const [balCsvFile, setBalCsvFile] = useState(null);
  const [balAcctId, setBalAcctId] = useState('');

  const checkinAccounts = accounts.filter(
    (a) =>
      !a.is_hidden &&
      (showAllAccounts || a.sync_cadence === 'manual' || a.sync_cadence === 'monthly' || a.tracking_mode === 'balance_only')
  );

  function getBalanceInputValue(acct) {
    if (draftBalances[acct.id] !== undefined) return draftBalances[acct.id];
    if (acct.current_balance !== null && acct.current_balance !== undefined) return String(acct.current_balance);
    return '';
  }

  async function handleSaveCheckin(e) {
    e.preventDefault();
    const entries = [];
    checkinAccounts.forEach((a) => {
      const raw = getBalanceInputValue(a);
      if (raw !== undefined && raw !== '') {
        const val = parseFloat(raw);
        if (!Number.isNaN(val)) {
          entries.push({ account_id: a.id, current_balance: val });
        }
      }
    });
    if (entries.length === 0) {
      notify('Enter at least one balance to save.');
      return;
    }
    setSavingCheckin(true);
    try {
      const res = await api.submitBalanceCheckin({ balance_date: snapDate, entries });
      notify(`Saved ${res.saved} balance snapshot(s) for ${res.balance_date}`);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setSavingCheckin(false);
    }
  }

  async function handleQuickCreateAccount(e) {
    e.preventDefault();
    if (!quickAcct.name.trim()) return;
    try {
      const res = await api.createAccount({
        name: quickAcct.name.trim(),
        account_type: quickAcct.account_type,
        tracking_mode: quickAcct.tracking_mode,
        sync_cadence: quickAcct.sync_cadence,
        initial_balance: quickAcct.initial_balance !== '' ? parseFloat(quickAcct.initial_balance) : null,
      });
      setQuickAcct({ name: '', account_type: 'checking', tracking_mode: 'transactions', sync_cadence: 'manual', initial_balance: '' });
      setTargetAccountId(String(res.id));
      notify('Account created');
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  function buildCsvFormData(fileObj, acctId, presetVal, cols) {
    const fd = new FormData();
    fd.append('file', fileObj);
    fd.append('account_id', String(acctId));
    fd.append('preset', presetVal);
    Object.entries(cols).forEach(([k, v]) => {
      if (v) fd.append(k, v);
    });
    return fd;
  }

  async function runPreview(fileObj = csvFile, acctId = targetAccountId, presetVal = preset, cols = customCols) {
    if (!fileObj || !acctId) return;
    try {
      const fd = buildCsvFormData(fileObj, acctId, presetVal, cols);
      const res = await api.previewCsv(fd);
      setPreviewResult(res);
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCommitCsv() {
    if (!csvFile || !targetAccountId) return;
    setCommitting(true);
    try {
      const fd = buildCsvFormData(csvFile, targetAccountId, preset, customCols);
      const res = await api.commitCsv(fd);
      notify(`Imported ${res.inserted} new transaction(s) · Skipped ${res.skipped_duplicates} duplicate(s)`);
      setPreviewResult(null);
      setCsvFile(null);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setCommitting(false);
    }
  }

  async function handleImportBalanceCsv(e) {
    e.preventDefault();
    if (!balCsvFile) return;
    const fd = new FormData();
    fd.append('file', balCsvFile);
    if (balAcctId) fd.append('account_id', balAcctId);
    try {
      const res = await api.importBalancesCsv(fd);
      notify(`Imported ${res.upserted} historical balance snapshot(s)`);
      setBalCsvFile(null);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
      {/* Quick Account Creation if user has 0 accounts */}
      {accounts.length === 0 && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Step 1 — Create Your First Account</h2>
              <p className="panel-subtitle">Add an account before uploading a CSV or logging a monthly balance check-in.</p>
            </div>
          </div>
          <form onSubmit={handleQuickCreateAccount} className="panel-body">
            <div className="form-grid">
              <div className="field">
                <label>Account Name</label>
                <input
                  className="input"
                  placeholder="e.g. Chase Checking, Amex Gold, Fidelity 401k"
                  value={quickAcct.name}
                  onChange={(e) => setQuickAcct({ ...quickAcct, name: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Account Type</label>
                <select
                  className="select"
                  value={quickAcct.account_type}
                  onChange={(e) => setQuickAcct({ ...quickAcct, account_type: e.target.value })}
                >
                  <option value="checking">Checking</option>
                  <option value="savings">Savings</option>
                  <option value="credit">Credit Card (Liability)</option>
                  <option value="investment">Investment / Retirement</option>
                  <option value="loan">Loan / Mortgage (Liability)</option>
                  <option value="asset">Property / Other Asset</option>
                </select>
              </div>
              <div className="field">
                <label>Initial Balance ($)</label>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  placeholder="Use negative for credit/loans"
                  value={quickAcct.initial_balance}
                  onChange={(e) => setQuickAcct({ ...quickAcct, initial_balance: e.target.value })}
                />
              </div>
            </div>
            <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end' }}>
              <button type="submit" className="btn btn-primary">+ Create Account</button>
            </div>
          </form>
        </section>
      )}

      {/* 1. 30-Second Monthly Balance Check-In */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">30-Second Monthly Balance Check-In</h2>
            <p className="panel-subtitle">
              Zero-2FA workflow for 401(k)s, mortgages, and manual banks. Enter positive values for assets and <strong>negative</strong> values for credit/loans owed.
            </p>
          </div>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12.5 }}>
              <input
                type="checkbox"
                checked={showAllAccounts}
                onChange={(e) => setShowAllAccounts(e.target.checked)}
              />
              Include daily synced accounts
            </label>
            <input
              type="date"
              className="input mono"
              style={{ padding: '5px 8px', fontSize: 12.5 }}
              value={snapDate}
              onChange={(e) => setSnapDate(e.target.value)}
            />
          </div>
        </div>

        <form onSubmit={handleSaveCheckin}>
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>Account</th>
                  <th>Type &amp; Cadence</th>
                  <th className="right">Previous Snapshot</th>
                  <th className="right">New Balance ($)</th>
                </tr>
              </thead>
              <tbody>
                {checkinAccounts.length === 0 ? (
                  <tr>
                    <td colSpan={4} style={{ textAlign: 'center', padding: 24, color: 'var(--ink-muted)' }}>
                      No manual or balance-only accounts yet. Toggle &ldquo;Include daily synced accounts&rdquo; or add an account in Settings.
                    </td>
                  </tr>
                ) : (
                  checkinAccounts.map((acct) => {
                    const isDebt = acct.account_type === 'credit' || acct.account_type === 'loan';
                    return (
                      <tr key={acct.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{acct.name}</div>
                          <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                            {acct.institution_name || 'Manual'} · {acct.owner || 'Joint'}
                          </div>
                        </td>
                        <td>
                          <span className={`badge ${isDebt ? 'badge-danger' : 'badge-income'}`}>
                            {acct.account_type}
                          </span>{' '}
                          <span className="badge badge-neutral">{acct.tracking_mode}</span>
                        </td>
                        <td className="right num" style={{ color: 'var(--ink-secondary)' }}>
                          {acct.current_balance !== null && acct.current_balance !== undefined ? (
                            <>
                              {formatMoney(acct.current_balance)}
                              <div style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{acct.latest_balance_date}</div>
                            </>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td className="right" style={{ width: 190 }}>
                          <input
                            type="number"
                            step="0.01"
                            className="input num"
                            style={{ width: 165, textAlign: 'right' }}
                            placeholder={isDebt ? '-1250.00' : '25000.00'}
                            value={getBalanceInputValue(acct)}
                            onChange={(e) => setDraftBalances({ ...draftBalances, [acct.id]: e.target.value })}
                          />
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
          {checkinAccounts.length > 0 && (
            <div style={{ padding: '12px 18px', borderTop: '1px solid var(--border-hairline)', display: 'flex', justifyContent: 'flex-end' }}>
              <button type="submit" className="btn btn-primary" disabled={savingCheckin}>
                {savingCheckin ? 'Saving…' : `Save Balance Snapshot (${snapDate})`}
              </button>
            </div>
          )}
        </form>
      </section>

      {/* 2. Drag-and-Drop Transaction CSV Importer with Presets & Dedup Preview */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Transaction CSV Importer (With Deterministic Dedup)</h2>
            <p className="panel-subtitle">
              Re-importing overlapping CSV date ranges automatically skips duplicates while preserving genuine same-day identical purchases.
            </p>
          </div>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div className="form-grid">
            <div className="field">
              <label>Target Account</label>
              <select
                className="select"
                value={targetAccountId}
                onChange={(e) => {
                  setTargetAccountId(e.target.value);
                  if (csvFile) runPreview(csvFile, e.target.value, preset, customCols);
                }}
              >
                <option value="">Select account…</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>{a.name}</option>
                ))}
              </select>
            </div>

            <div className="field">
              <label>Bank / App CSV Preset</label>
              <select
                className="select"
                value={preset}
                onChange={(e) => {
                  setPreset(e.target.value);
                  if (csvFile) runPreview(csvFile, targetAccountId, e.target.value, customCols);
                }}
              >
                <option value="auto">Auto-Detect Columns</option>
                <option value="monarch">Monarch Money CSV</option>
                <option value="simplifi">Quicken Simplifi CSV</option>
                <option value="chase">Chase Bank / Credit Card</option>
                <option value="amex">American Express (Flips Positive Charges)</option>
                <option value="capital_one">Capital One (Debit / Credit Columns)</option>
                <option value="generic">Generic Bank CSV</option>
              </select>
            </div>

            <div className="field">
              <label>Sign Convention Override</label>
              <select
                className="select"
                value={customCols.sign_convention}
                onChange={(e) => {
                  const next = { ...customCols, sign_convention: e.target.value };
                  setCustomCols(next);
                  if (csvFile) runPreview(csvFile, targetAccountId, preset, next);
                }}
              >
                <option value="">Use Preset Default</option>
                <option value="negative_outflow">Negative = Expense (-$42.00)</option>
                <option value="positive_outflow">Positive = Expense (Flip Signs at Ingest)</option>
              </select>
            </div>
          </div>

          <div
            className={`dropzone ${dragging ? 'dragging' : ''}`}
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              const f = e.dataTransfer.files?.[0];
              if (f) {
                setCsvFile(f);
                runPreview(f, targetAccountId, preset, customCols);
              }
            }}
            onClick={() => fileInputRef.current?.click()}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,text/csv"
              style={{ display: 'none' }}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) {
                  setCsvFile(f);
                  runPreview(f, targetAccountId, preset, customCols);
                }
              }}
            />
            <div style={{ fontWeight: 600, fontSize: 14.5 }}>
              {csvFile ? `Selected: ${csvFile.name}` : 'Drop a .CSV file here, or click to browse'}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 4 }}>
              Supports Monarch, Simplifi, Chase, Amex, Capital One, Bank of America, and custom CSVs
            </div>
          </div>

          {previewResult && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div
                style={{
                  padding: '12px 16px',
                  background: 'var(--bg-canvas)',
                  border: '1px solid var(--border-hairline)',
                  borderRadius: 'var(--radius-sm)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  flexWrap: 'wrap',
                  gap: 12,
                }}
              >
                <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 13 }}>
                  <span>Parsed: <strong>{previewResult.summary.total_parsed}</strong></span>
                  <span className="amt-positive">New to Insert: <strong>{previewResult.summary.new_count}</strong></span>
                  <span style={{ color: 'var(--ink-secondary)' }}>
                    Duplicates Skipped: <strong>{previewResult.summary.duplicate_count}</strong>
                  </span>
                  <span className="mono" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                    Cols: {previewResult.summary.resolved_mapping.date_col} / {previewResult.summary.resolved_mapping.merchant_col} / {previewResult.summary.resolved_mapping.amount_col || 'Debit+Credit'}
                  </span>
                </div>

                <div style={{ display: 'flex', gap: 8 }}>
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    onClick={() => {
                      setPreviewResult(null);
                      setCsvFile(null);
                    }}
                  >
                    Clear
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={committing || previewResult.summary.new_count === 0}
                    onClick={handleCommitCsv}
                  >
                    {committing ? 'Importing…' : `Commit ${previewResult.summary.new_count} New Row(s)`}
                  </button>
                </div>
              </div>

              <div className="table-wrap" style={{ maxHeight: 320, overflowY: 'auto', border: '1px solid var(--border-hairline)', borderRadius: 'var(--radius-sm)' }}>
                <table className="ledger-table">
                  <thead>
                    <tr>
                      <th>Status</th>
                      <th>Date</th>
                      <th>Merchant (Rule-Cleaned)</th>
                      <th>Flags</th>
                      <th className="right">Normalized Amount</th>
                    </tr>
                  </thead>
                  <tbody>
                    {previewResult.sample_rows.map((r) => (
                      <tr key={r.external_tx_id} style={{ opacity: r.is_duplicate ? 0.5 : 1 }}>
                        <td>
                          {r.is_duplicate ? (
                            <span className="badge badge-neutral">Duplicate (Skip)</span>
                          ) : (
                            <span className="badge badge-income">New</span>
                          )}
                        </td>
                        <td className="mono" style={{ fontSize: 12 }}>{r.tx_date}</td>
                        <td>
                          <div style={{ fontWeight: 600 }}>{r.merchant_clean}</div>
                          {r.merchant_raw !== r.merchant_clean && (
                            <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>{r.merchant_raw}</div>
                          )}
                        </td>
                        <td>
                          {r.is_bill ? <span className="badge badge-fixed">Auto-Bill</span> : null}
                          {r.is_transfer ? <span className="badge badge-neutral">Transfer</span> : null}
                        </td>
                        <td className={`right num ${r.amount > 0 ? 'amt-positive' : ''}`}>
                          {formatMoney(r.amount, { signed: r.amount > 0 })}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* 3. Historical Balance History CSV Importer */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Import Historical Balance Snapshots (Net Worth Seed)</h2>
            <p className="panel-subtitle">
              Upload a CSV with <span className="mono">Date, Balance</span> (and optional <span className="mono">Account</span> column) to backfill multi-year Net Worth charts.
            </p>
          </div>
        </div>
        <form onSubmit={handleImportBalanceCsv} className="panel-body" style={{ display: 'flex', gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div className="field" style={{ minWidth: 220 }}>
            <label>Default Account (if CSV has no Account column)</label>
            <select
              className="select"
              value={balAcctId}
              onChange={(e) => setBalAcctId(e.target.value)}
            >
              <option value="">Match by CSV Account column</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </select>
          </div>
          <div className="field" style={{ flex: 1, minWidth: 220 }}>
            <label>Balance CSV File</label>
            <input
              type="file"
              accept=".csv,text/csv"
              className="input"
              onChange={(e) => setBalCsvFile(e.target.files?.[0] || null)}
            />
          </div>
          <button type="submit" className="btn" disabled={!balCsvFile}>
            Import Balance History
          </button>
        </form>
      </section>
    </div>
  );
}
