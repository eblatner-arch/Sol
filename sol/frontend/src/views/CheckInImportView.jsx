import { useRef, useState } from 'react';
import { api, formatMoney } from '../api';
import CsvAccountSetupModal from '../components/CsvAccountSetupModal';

const COLUMN_FIELDS = [
  { key: 'date_col', label: 'Date Column *' },
  { key: 'merchant_col', label: 'Merchant / Payee' },
  { key: 'original_statement_col', label: 'Original Statement' },
  { key: 'amount_col', label: 'Signed Amount' },
  { key: 'debit_col', label: 'Debit (Outflow)' },
  { key: 'credit_col', label: 'Credit (Inflow)' },
  { key: 'type_col', label: 'Type (Debit/Credit)' },
  { key: 'account_col', label: 'Account Name' },
  { key: 'category_col', label: 'Category' },
  { key: 'notes_col', label: 'Notes / Memo' },
  { key: 'tags_col', label: 'Tags' },
  { key: 'reviewed_col', label: 'Reviewed Flag' },
  { key: 'pending_col', label: 'Pending / Status' },
  { key: 'external_id_col', label: 'Unique Tx ID' },
];

export default function CheckInImportView({
  accounts = [],
  onDataChanged,
  notify,
}) {
  const [sectionTab, setSectionTab] = useState('transactions'); // 'transactions' | 'balances' | 'export'
  const [showQuickAdd, setShowQuickAdd] = useState(false);
  const [csvSetupModal, setCsvSetupModal] = useState(null);
  const [accountMap, setAccountMap] = useState({});
  const [snapDate, setSnapDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [showAllAccounts, setShowAllAccounts] = useState(false);
  const [draftBalances, setDraftBalances] = useState({});
  const [savingCheckin, setSavingCheckin] = useState(false);

  // Quick Add Account helper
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
  // '' = Match by CSV Account column & skip rows whose account doesn't exist in Sol!
  const [targetAccountId, setTargetAccountId] = useState('');
  const [preset, setPreset] = useState('auto');
  const [showColMapper, setShowColMapper] = useState(false);
  const [importOpts, setImportOpts] = useState({
    auto_create_categories: true,
    clear_existing_categories: false,
    include_new_categories_in_budget: false,
    merge_matched_duplicates: true,
    set_sync_cutoff: false,
    skip_dedup: false,
  });
  const [customCols, setCustomCols] = useState({
    date_col: '',
    merchant_col: '',
    original_statement_col: '',
    amount_col: '',
    debit_col: '',
    credit_col: '',
    type_col: '',
    account_col: '',
    category_col: '',
    notes_col: '',
    tags_col: '',
    reviewed_col: '',
    pending_col: '',
    external_id_col: '',
    sign_convention: '',
  });
  const [previewResult, setPreviewResult] = useState(null);
  const [committing, setCommitting] = useState(false);

  // Balance CSV Importer State
  const [balCsvFile, setBalCsvFile] = useState(null);
  const [balAcctId, setBalAcctId] = useState('');
  const [balPreview, setBalPreview] = useState(null);
  const [balImportReport, setBalImportReport] = useState(null);
  const [importingBal, setImportingBal] = useState(false);

  const checkinAccounts = accounts.filter(
    (a) =>
      !a.is_hidden &&
      !a.is_closed &&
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
      await api.createAccount({
        name: quickAcct.name.trim(),
        account_type: quickAcct.account_type,
        tracking_mode: quickAcct.tracking_mode,
        sync_cadence: quickAcct.sync_cadence,
        initial_balance: quickAcct.initial_balance !== '' ? parseFloat(quickAcct.initial_balance) : null,
      });
      const createdName = quickAcct.name.trim();
      setQuickAcct({ name: '', account_type: 'checking', tracking_mode: 'transactions', sync_cadence: 'manual', initial_balance: '' });
      notify(`Created account "${createdName}"`);
      if (onDataChanged) await onDataChanged();
      if (csvFile) {
        runPreview(csvFile, targetAccountId, preset, customCols, importOpts, accountMap);
      }
      if (balCsvFile) {
        runBalancePreview(balCsvFile, balAcctId, accountMap);
      }
    } catch (err) {
      notify(err.message);
    }
  }

  function buildCsvFormData(fileObj, acctId, presetVal, cols, opts, mapOverride = accountMap) {
    const fd = new FormData();
    fd.append('file', fileObj);
    fd.append('account_id', acctId ? String(acctId) : '');
    fd.append('preset', presetVal);
    fd.append('auto_create_categories', String(Boolean(opts.auto_create_categories)));
    fd.append('clear_existing_categories', String(Boolean(opts.clear_existing_categories)));
    fd.append('include_new_categories_in_budget', String(Boolean(opts.include_new_categories_in_budget)));
    fd.append('merge_matched_duplicates', String(Boolean(opts.merge_matched_duplicates)));
    fd.append('set_sync_cutoff', String(Boolean(opts.set_sync_cutoff)));
    fd.append('skip_dedup', String(Boolean(opts.skip_dedup)));
    if (mapOverride && Object.keys(mapOverride).length > 0) {
      fd.append('account_map_json', JSON.stringify(mapOverride));
    }
    Object.entries(cols).forEach(([k, v]) => {
      if (v) fd.append(k, v);
    });
    return fd;
  }

  async function runPreview(
    fileObj = csvFile,
    acctId = targetAccountId,
    presetVal = preset,
    cols = customCols,
    opts = importOpts,
    mapOverride = accountMap
  ) {
    if (!fileObj) return;
    try {
      const fd = buildCsvFormData(fileObj, acctId, presetVal, cols, opts, mapOverride);
      const res = await api.previewCsv(fd);
      setPreviewResult(res);
    } catch (err) {
      setShowColMapper(true);
      notify(err.message);
    }
  }

  async function handleCommitCsv() {
    if (!csvFile) return;
    setCommitting(true);
    try {
      const fd = buildCsvFormData(csvFile, targetAccountId, preset, customCols, importOpts, accountMap);
      const res = await api.commitCsv(fd);
      const skipNote = res.skipped_missing_account_count > 0
        ? ` · Skipped ${res.skipped_missing_account_count} row(s) for unknown accounts`
        : '';
      const catNote = res.categories_created > 0
        ? ` · Created ${res.categories_created} categor${res.categories_created === 1 ? 'y' : 'ies'}`
        : '';
      const mergeNote = res.merged_duplicates > 0
        ? ` · Matched & updated ${res.merged_duplicates} existing tx`
        : '';
      const cutoffCount = Object.keys(res.cutoff_dates_updated || {}).length;
      const cutoffNote = cutoffCount > 0 ? ` · Set Plaid cutoff on ${cutoffCount} account(s)` : '';
      notify(`Imported ${res.inserted} new${mergeNote}${catNote} · ${res.skipped_duplicates} skipped${skipNote}${cutoffNote}`);
      setPreviewResult(null);
      setCsvFile(null);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setCommitting(false);
    }
  }

  async function runBalancePreview(fileObj = balCsvFile, acctId = balAcctId, mapOverride = accountMap) {
    if (!fileObj) {
      setBalPreview(null);
      return;
    }
    const fd = new FormData();
    fd.append('file', fileObj);
    fd.append('account_id', acctId ? String(acctId) : '');
    if (mapOverride && Object.keys(mapOverride).length > 0) {
      fd.append('account_map_json', JSON.stringify(mapOverride));
    }
    try {
      const res = await api.previewBalancesCsv(fd);
      setBalPreview(res);
    } catch (err) {
      setBalPreview(null);
      notify(err.message);
    }
  }

  async function handleImportBalanceCsv(e) {
    e.preventDefault();
    if (!balCsvFile) return;
    setImportingBal(true);
    const fd = new FormData();
    fd.append('file', balCsvFile);
    fd.append('account_id', balAcctId ? String(balAcctId) : '');
    if (accountMap && Object.keys(accountMap).length > 0) {
      fd.append('account_map_json', JSON.stringify(accountMap));
    }
    try {
      const res = await api.importBalancesCsv(fd);
      setBalImportReport(res);
      setBalPreview(null);
      const skipMsg = res.skipped_missing_account_count > 0
        ? ` · Skipped ${res.skipped_missing_account_count} row(s) for accounts not in Sol`
        : '';
      notify(`Imported ${res.upserted} balance snapshot(s)${skipMsg}`);
      setBalCsvFile(null);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setImportingBal(false);
    }
  }

  async function handleCsvAccountsCreated(res) {
    const mergedMap = { ...accountMap, ...(res?.account_map || {}) };
    setAccountMap(mergedMap);
    if (onDataChanged) await onDataChanged();
    if (csvFile) {
      await runPreview(csvFile, targetAccountId, preset, customCols, importOpts, mergedMap);
    }
    if (balCsvFile) {
      await runBalancePreview(balCsvFile, balAcctId, mergedMap);
    }
  }

  const csvHeaders = previewResult?.summary?.headers || [];
  const resolvedMapping = previewResult?.summary?.resolved_mapping || {};
  const txCreatableSkipped = (previewResult?.summary?.skipped_accounts || []).filter((s) => s.can_create);
  const balCreatableSkipped = (balPreview?.skipped_accounts || []).filter((s) => s.can_create);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div className="pill-rail">
          <button type="button" className={`filter-pill ${sectionTab === 'transactions' ? 'active' : ''}`} onClick={() => setSectionTab('transactions')}>
            Transactions CSV
          </button>
          <button type="button" className={`filter-pill ${sectionTab === 'balances' ? 'active' : ''}`} onClick={() => setSectionTab('balances')}>
            Balances &amp; Check-In
          </button>
          <button type="button" className={`filter-pill ${sectionTab === 'export' ? 'active' : ''}`} onClick={() => setSectionTab('export')}>
            Export Bundles
          </button>
        </div>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() =>
              setCsvSetupModal({
                initialCandidates: null,
                existingAccounts: [],
                csvKind: sectionTab === 'balances' ? 'balances' : 'transactions',
                sourceFilename: '',
              })
            }
          >
            Setup Accounts from CSV…
          </button>
          <button
            type="button"
            className={`btn btn-sm ${showQuickAdd ? 'btn-subtle' : ''}`}
            onClick={() => setShowQuickAdd((v) => !v)}
          >
            {showQuickAdd ? 'Close' : '+ New Account'}
          </button>
        </div>
      </div>

      {/* Collapsible Quick Account Creation Card */}
      {showQuickAdd && (
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Add Account</h2>
            <p className="panel-subtitle">
              Match your Monarch / Simplifi account name (e.g. <span className="mono">BOA Checking</span>). Unknown accounts in CSVs are automatically skipped.
            </p>
          </div>
        </div>
        <form onSubmit={handleQuickCreateAccount} className="panel-body">
          <div className="form-grid">
            <div className="field">
              <label>Account Name</label>
              <input
                className="input"
                placeholder="e.g. BOA Checking, Joint Savings"
                value={quickAcct.name}
                onChange={(e) => setQuickAcct({ ...quickAcct, name: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label>Type</label>
              <select
                className="select"
                value={quickAcct.account_type}
                onChange={(e) => setQuickAcct({ ...quickAcct, account_type: e.target.value })}
              >
                <option value="checking">Checking</option>
                <option value="savings">Savings</option>
                <option value="credit">Credit Card</option>
                <option value="investment">Investment</option>
                <option value="loan">Loan / Mortgage</option>
                <option value="asset">Property / Asset</option>
              </select>
            </div>
            <div className="field">
              <label>Initial Balance ($ optional)</label>
              <input
                type="number"
                step="0.01"
                className="input num"
                placeholder="Negative for credit/loans"
                value={quickAcct.initial_balance}
                onChange={(e) => setQuickAcct({ ...quickAcct, initial_balance: e.target.value })}
              />
            </div>
          </div>
          <div style={{ marginTop: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
            <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              Accounts ({accounts.length}): {accounts.length > 0 ? accounts.map((a) => a.name).join(' · ') : 'None yet'}
            </div>
            <button type="submit" className="btn btn-primary btn-sm">Create Account</button>
          </div>
        </form>
      </section>
      )}

      {/* 1. Drag-and-Drop Transaction CSV Importer */}
      {sectionTab === 'transactions' && (
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Transaction CSV Importer</h2>
            <p className="panel-subtitle">
              Auto-maps Monarch, Simplifi, and bank CSVs · matches existing Plaid rows &amp; skips unknown accounts
            </p>
          </div>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => setShowColMapper((v) => !v)}
          >
            {showColMapper ? 'Hide Mapper' : 'Column Mapper'}
          </button>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <div className="form-grid">
            <div className="field">
              <label>Account Matching Mode</label>
              <select
                className="select"
                value={targetAccountId}
                onChange={(e) => {
                  const val = e.target.value;
                  setTargetAccountId(val);
                  if (csvFile) runPreview(csvFile, val, preset, customCols, importOpts);
                }}
              >
                <option value="">Match CSV &ldquo;Account&rdquo; column (skip unknown accounts)</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>Force all rows into: {a.name}</option>
                ))}
              </select>
            </div>

            <div className="field">
              <label>CSV Format Preset</label>
              <select
                className="select"
                value={preset}
                onChange={(e) => {
                  const val = e.target.value;
                  setPreset(val);
                  if (csvFile) runPreview(csvFile, targetAccountId, val, customCols, importOpts);
                }}
              >
                <option value="auto">Auto-Detect Columns (Recommended)</option>
                <option value="monarch">Monarch Money CSV</option>
                <option value="simplifi">Quicken Simplifi CSV</option>
                <option value="chase">Chase Bank / Credit Card</option>
                <option value="bofa">Bank of America CSV</option>
                <option value="amex">American Express (Flips Positive Charges)</option>
                <option value="capital_one">Capital One (Debit / Credit Columns)</option>
                <option value="generic">Generic Bank CSV</option>
              </select>
            </div>

            <div className="field">
              <label>Amount Sign Override</label>
              <select
                className="select"
                value={customCols.sign_convention}
                onChange={(e) => {
                  const next = { ...customCols, sign_convention: e.target.value };
                  setCustomCols(next);
                  if (csvFile) runPreview(csvFile, targetAccountId, preset, next, importOpts);
                }}
              >
                <option value="">Use Preset Default (-$ = Expense)</option>
                <option value="negative_outflow">Negative = Expense (-$42.00)</option>
                <option value="positive_outflow">Positive = Expense (Flip Signs at Ingest)</option>
              </select>
            </div>
          </div>

          {/* Category & Dedup Checkboxes */}
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: '10px 20px',
              padding: '10px 14px',
              background: 'var(--bg-subtle)',
              borderRadius: 'var(--radius-sm)',
              border: '1px solid var(--border-hairline)',
              fontSize: 12.5,
            }}
          >
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.auto_create_categories}
                onChange={(e) => {
                  const next = { ...importOpts, auto_create_categories: e.target.checked };
                  setImportOpts(next);
                  if (csvFile) runPreview(csvFile, targetAccountId, preset, customCols, next);
                }}
              />
              <strong>Pull / create missing Categories from CSV</strong>
            </label>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.clear_existing_categories}
                onChange={(e) => {
                  const next = { ...importOpts, clear_existing_categories: e.target.checked };
                  setImportOpts(next);
                  if (csvFile) runPreview(csvFile, targetAccountId, preset, customCols, next);
                }}
              />
              Delete existing categories first (start fresh from CSV)
            </label>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.include_new_categories_in_budget}
                onChange={(e) => {
                  const next = { ...importOpts, include_new_categories_in_budget: e.target.checked };
                  setImportOpts(next);
                }}
              />
              Add newly created categories to Spending Plan immediately
            </label>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.merge_matched_duplicates}
                onChange={(e) => {
                  const next = { ...importOpts, merge_matched_duplicates: e.target.checked };
                  setImportOpts(next);
                }}
              />
              <strong>Match &amp; enrich existing Plaid/ledger rows</strong> (copies CSV category/merchant/notes instead of duplicating)
            </label>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.set_sync_cutoff}
                onChange={(e) => {
                  const next = { ...importOpts, set_sync_cutoff: e.target.checked };
                  setImportOpts(next);
                }}
              />
              Set Plaid sync cutoff to newest CSV date (stops Plaid re-importing older history)
            </label>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={importOpts.skip_dedup}
                onChange={(e) => {
                  const next = { ...importOpts, skip_dedup: e.target.checked };
                  setImportOpts(next);
                  if (csvFile) runPreview(csvFile, targetAccountId, preset, customCols, next);
                }}
              />
              Force import all rows (ignore duplicate check)
            </label>
          </div>

          {/* Interactive Column Mapper */}
          {showColMapper && (
            <div
              style={{
                padding: 14,
                borderRadius: 'var(--radius-sm)',
                border: '1px solid var(--border-strong)',
                background: 'var(--bg-canvas)',
              }}
            >
              <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 10 }}>
                Custom Column Mapping {csvHeaders.length > 0 ? `(${csvHeaders.length} columns found in CSV)` : '(Drop a CSV to populate headers)'}
              </div>
              <div className="form-grid">
                {COLUMN_FIELDS.map(({ key, label }) => (
                  <div key={key} className="field">
                    <label>{label}</label>
                    <select
                      className="select"
                      value={customCols[key] || ''}
                      onChange={(e) => {
                        const next = { ...customCols, [key]: e.target.value };
                        setCustomCols(next);
                        if (csvFile) runPreview(csvFile, targetAccountId, preset, next, importOpts);
                      }}
                    >
                      <option value="">
                        Auto {resolvedMapping[key] ? `(${resolvedMapping[key]})` : '(None)'}
                      </option>
                      <option value="__ignore__">— Ignore Column —</option>
                      {csvHeaders.map((h) => (
                        <option key={`${key}-${h}`} value={h}>{h}</option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>
            </div>
          )}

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
                runPreview(f, targetAccountId, preset, customCols, importOpts);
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
                  runPreview(f, targetAccountId, preset, customCols, importOpts);
                }
              }}
            />
            <div style={{ fontWeight: 700, fontSize: 14.5 }}>
              {csvFile ? `Selected: ${csvFile.name}` : 'Drop a Monarch, Simplifi, or Bank .CSV file here, or tap to browse'}
            </div>
            <div style={{ fontSize: 12.5, color: 'var(--ink-muted)', marginTop: 4 }}>
              Non-strict parser: handles UTF-8 BOM, bank header preambles, Original Statement, Tags, Pending/Reviewed flags, and skips accounts not in Sol
            </div>
          </div>

          {previewResult && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div
                style={{
                  padding: '14px 16px',
                  background: 'var(--bg-canvas)',
                  border: '1px solid var(--border-hairline)',
                  borderRadius: 'var(--radius-sm)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 10,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                  <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 13 }}>
                    <span className="badge badge-fixed" style={{ textTransform: 'uppercase' }}>
                      Detected: {previewResult.summary.detected_source}
                    </span>
                    <span>CSV Rows: <strong>{previewResult.summary.total_csv_rows}</strong></span>
                    <span className="amt-positive">New Rows: <strong>{previewResult.summary.new_count}</strong></span>
                    {previewResult.summary.fuzzy_match_count > 0 && (
                      <span style={{ color: 'var(--accent-sol)', fontWeight: 700 }}>
                        Matched to Existing (Plaid/Ledger): <strong>{previewResult.summary.fuzzy_match_count}</strong>
                      </span>
                    )}
                    <span>Exact Duplicates Skipped: <strong>{previewResult.summary.exact_duplicate_count ?? previewResult.summary.duplicate_count}</strong></span>
                    {previewResult.summary.skipped_missing_account_count > 0 && (
                      <span style={{ color: 'var(--status-warning)', fontWeight: 600 }}>
                        Skipped (Account Not in Sol): <strong>{previewResult.summary.skipped_missing_account_count}</strong>
                      </span>
                    )}
                    {previewResult.summary.categories_to_create?.length > 0 && (
                      <span style={{ color: 'var(--accent-sol)', fontWeight: 700 }}>
                        +{previewResult.summary.categories_to_create.length} New Categor{previewResult.summary.categories_to_create.length === 1 ? 'y' : 'ies'} from CSV
                      </span>
                    )}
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
                      disabled={
                        committing ||
                        (previewResult.summary.new_count === 0 &&
                          !(importOpts.merge_matched_duplicates && previewResult.summary.fuzzy_match_count > 0))
                      }
                      onClick={handleCommitCsv}
                    >
                      {committing
                        ? 'Importing…'
                        : previewResult.summary.new_count > 0
                          ? `Import ${previewResult.summary.new_count} New${importOpts.merge_matched_duplicates && previewResult.summary.fuzzy_match_count > 0 ? ` + Merge ${previewResult.summary.fuzzy_match_count}` : ''}`
                          : `Merge & Link ${previewResult.summary.fuzzy_match_count} Matched Row(s)`}
                    </button>
                  </div>
                </div>

                {previewResult.summary.skipped_accounts?.length > 0 && (
                  <div
                    style={{
                      fontSize: 12.5,
                      color: 'var(--ink-secondary)',
                      background: 'var(--bg-subtle)',
                      border: '1px solid var(--border-hairline)',
                      padding: '10px 12px',
                      borderRadius: 8,
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      gap: 12,
                      flexWrap: 'wrap',
                    }}
                  >
                    <div style={{ flex: 1, minWidth: 220, lineHeight: 1.5 }}>
                      <strong>
                        {txCreatableSkipped.length > 0
                          ? `Accounts in this CSV not in Sol yet (${txCreatableSkipped.length}): `
                          : 'Skipped rows: '}
                      </strong>
                      {previewResult.summary.skipped_accounts.map((s) => `${s.name} (${s.rows})`).join(' · ')}
                    </div>
                    {txCreatableSkipped.length > 0 && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() =>
                          setCsvSetupModal({
                            initialCandidates: txCreatableSkipped,
                            existingAccounts: previewResult.summary.matched_accounts || [],
                            csvKind: 'transactions',
                            sourceFilename: csvFile?.name || '',
                          })
                        }
                      >
                        Set Up {txCreatableSkipped.length} Account{txCreatableSkipped.length === 1 ? '' : 's'}…
                      </button>
                    )}
                  </div>
                )}

                {previewResult.summary.categories_to_create?.length > 0 && (
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)' }}>
                    <strong>Categories to create from CSV:</strong>{' '}
                    {previewResult.summary.categories_to_create.map((c) => `${c.cat_icon} ${c.cat_name}`).join(', ')}
                  </div>
                )}
              </div>

              {previewResult.sample_rows?.length > 0 && (
                <div className="table-wrap" style={{ maxHeight: 340, overflowY: 'auto', border: '1px solid var(--border-hairline)', borderRadius: 'var(--radius-sm)' }}>
                  <table className="ledger-table">
                    <thead>
                      <tr>
                        <th>Status</th>
                        <th>Date</th>
                        <th>Account</th>
                        <th>Merchant &amp; Statement</th>
                        <th>Category</th>
                        <th>Flags</th>
                        <th className="right">Amount</th>
                      </tr>
                    </thead>
                    <tbody>
                      {previewResult.sample_rows.map((r) => (
                        <tr key={r.external_tx_id} style={{ opacity: r.is_duplicate && r.match_reason !== 'fuzzy_match' ? 0.5 : 1 }}>
                          <td>
                            {r.match_reason === 'fuzzy_match' ? (
                              <span
                                className="badge badge-fixed"
                                title={
                                  r.matched_existing
                                    ? `Matches existing ${r.matched_existing.source} tx (${r.matched_existing.tx_date} · ${r.matched_existing.merchant_clean})`
                                    : 'Matches existing transaction'
                                }
                              >
                                {importOpts.merge_matched_duplicates ? 'Merge' : 'Matched'}
                              </span>
                            ) : r.is_duplicate ? (
                              <span className="badge badge-neutral">Dup</span>
                            ) : (
                              <span className="badge badge-income">New</span>
                            )}
                          </td>
                          <td className="mono" style={{ fontSize: 12 }}>{r.tx_date}</td>
                          <td style={{ fontSize: 12.5, fontWeight: 600 }}>{r.account_name}</td>
                          <td>
                            <div style={{ fontWeight: 600 }}>{r.merchant_clean}</div>
                            {r.merchant_raw && r.merchant_raw !== r.merchant_clean && (
                              <div className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)', maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                                {r.merchant_raw}
                              </div>
                            )}
                          </td>
                          <td style={{ fontSize: 12.5 }}>
                            {r.category_display ? (
                              <span>
                                {r.category_display}{' '}
                                {r.is_new_category && <span className="badge badge-flex">+CSV</span>}
                              </span>
                            ) : (
                              <span style={{ color: 'var(--ink-muted)' }}>Uncategorized</span>
                            )}
                          </td>
                          <td style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                            {r.is_transfer ? <span className="badge badge-neutral">Transfer</span> : null}
                            {r.is_pending ? <span className="badge badge-warning">Pending</span> : null}
                            {r.is_reviewed ? <span className="badge badge-income">✓ Rev</span> : null}
                            {r.tags ? <span className="badge badge-fixed">#{r.tags}</span> : null}
                          </td>
                          <td className={`right num ${r.amount > 0 ? 'amt-positive' : ''}`}>
                            {formatMoney(r.amount, { signed: r.amount > 0 })}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </section>
      )}

      {/* 2. Historical Balance History CSV Importer (Monarch Date,Balance,Account Ready!) */}
      {sectionTab === 'balances' && (
      <>
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Import Historical Balance CSV (Monarch <span className="mono">Date,Balance,Account</span>)</h2>
            <p className="panel-subtitle">
              Select your Monarch Balance CSV (<span className="mono">Date,Balance,Account</span>). Any accounts not in Sol yet can be confirmed and created right from the preview.
            </p>
          </div>
        </div>
        <form onSubmit={handleImportBalanceCsv} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <div style={{ display: 'flex', gap: 12, alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <div className="field" style={{ minWidth: 260 }}>
              <label>Account Matching Mode</label>
              <select
                className="select"
                value={balAcctId}
                onChange={(e) => {
                  const val = e.target.value;
                  setBalAcctId(val);
                  if (balCsvFile) runBalancePreview(balCsvFile, val, accountMap);
                }}
              >
                <option value="">Match CSV &ldquo;Account&rdquo; column (skip unknown accounts)</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>Force all rows into: {a.name}</option>
                ))}
              </select>
            </div>
            <div className="field" style={{ flex: 1, minWidth: 220 }}>
              <label>Balance History CSV File</label>
              <input
                type="file"
                accept=".csv,text/csv"
                className="input"
                onChange={(e) => {
                  const f = e.target.files?.[0] || null;
                  setBalCsvFile(f);
                  setBalImportReport(null);
                  if (f) {
                    runBalancePreview(f, balAcctId, accountMap);
                  } else {
                    setBalPreview(null);
                  }
                }}
              />
            </div>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={!balCsvFile || importingBal || (balPreview && balPreview.ready_count === 0)}
            >
              {importingBal
                ? 'Importing…'
                : balPreview
                  ? `Import ${balPreview.ready_count} Snapshot${balPreview.ready_count === 1 ? '' : 's'}`
                  : 'Import Balance History'}
            </button>
          </div>

          {balPreview && (
            <div
              style={{
                fontSize: 12.5,
                padding: '10px 14px',
                borderRadius: 8,
                background: 'var(--bg-canvas)',
                border: '1px solid var(--border-hairline)',
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
              }}
            >
              <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
                <span>CSV Rows: <strong>{balPreview.total_csv_rows}</strong></span>
                <span className="amt-positive">Ready to Import: <strong>{balPreview.ready_count}</strong></span>
                {balPreview.matched_accounts?.length > 0 && (
                  <span>Matched: <strong>{balPreview.matched_accounts.join(', ')}</strong></span>
                )}
              </div>
              {balPreview.skipped_accounts?.length > 0 && (
                <div
                  style={{
                    background: 'var(--bg-subtle)',
                    border: '1px solid var(--border-hairline)',
                    padding: '9px 12px',
                    borderRadius: 8,
                    display: 'flex',
                    justifyContent: 'space-between',
                    alignItems: 'center',
                    gap: 10,
                    flexWrap: 'wrap',
                  }}
                >
                  <div style={{ flex: 1, minWidth: 220 }}>
                    <strong>
                      {balCreatableSkipped.length > 0
                        ? `Accounts in this Balance CSV not in Sol yet (${balCreatableSkipped.length}): `
                        : 'Skipped rows: '}
                    </strong>
                    {balPreview.skipped_accounts.map((s) => `${s.name} (${s.rows})`).join(' · ')}
                  </div>
                  {balCreatableSkipped.length > 0 && (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() =>
                        setCsvSetupModal({
                          initialCandidates: balCreatableSkipped,
                          existingAccounts: balPreview.matched_accounts || [],
                          csvKind: 'balances',
                          sourceFilename: balCsvFile?.name || '',
                        })
                      }
                    >
                      Set Up {balCreatableSkipped.length} Account{balCreatableSkipped.length === 1 ? '' : 's'}…
                    </button>
                  )}
                </div>
              )}
            </div>
          )}

          {balImportReport && (
            <div style={{ fontSize: 12.5, padding: '10px 14px', borderRadius: 8, background: 'var(--bg-subtle)', border: '1px solid var(--border-hairline)' }}>
              <div>
                <strong>Imported {balImportReport.upserted} snapshot(s)</strong>
                {balImportReport.matched_accounts?.length > 0 && ` for: ${balImportReport.matched_accounts.join(', ')}`}
              </div>
              {balImportReport.skipped_accounts?.length > 0 && (
                <div style={{ color: 'var(--ink-secondary)', marginTop: 4 }}>
                  Skipped {balImportReport.skipped_missing_account_count} row(s) for accounts not in Sol:{' '}
                  {balImportReport.skipped_accounts.map((s) => `${s.name} (${s.rows})`).join(' · ')}
                </div>
              )}
            </div>
          )}
        </form>
      </section>

      {/* 3. 30-Second Monthly Manual Balance Check-In */}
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
                      No manual or balance-only accounts yet. Toggle &ldquo;Include daily synced accounts&rdquo; or create an account above.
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
      </>
      )}

      {/* 4. Zero-Lock-In Export Bundles (1 Combined CSV + Every Account Individual CSV!) */}
      {sectionTab === 'export' && (
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Export Bundles (.zip)</h2>
            <p className="panel-subtitle">
              1 combined CSV plus 1 individual CSV per account for Monarch Money or Quicken Simplifi
            </p>
          </div>
        </div>
        <div className="panel-body" style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <a href="./api/export/monarch.zip" download className="btn btn-primary" style={{ textDecoration: 'none' }}>
            Monarch Money (.zip)
          </a>
          <a href="./api/export/simplifi.zip" download className="btn" style={{ textDecoration: 'none' }}>
            Quicken Simplifi (.zip)
          </a>
          <a href="./api/export/sol.zip" download className="btn btn-subtle" style={{ textDecoration: 'none' }}>
            Sol Full Backup (.zip)
          </a>
        </div>
      </section>
      )}

      {csvSetupModal && (
        <CsvAccountSetupModal
          initialCandidates={csvSetupModal.initialCandidates}
          existingAccounts={csvSetupModal.existingAccounts}
          csvKind={csvSetupModal.csvKind}
          sourceFilename={csvSetupModal.sourceFilename}
          onCreated={handleCsvAccountsCreated}
          onClose={() => setCsvSetupModal(null)}
          notify={notify}
        />
      )}
    </div>
  );
}
