import { useRef, useState } from 'react';
import { api, formatMoney } from '../api';
import SheetModal from './SheetModal';

function buildDraftRows(candidates = [], defaultCutoffOn = true) {
  return candidates.map((c) => ({
    selected: true,
    csv_name: c.csv_name || c.name,
    name: c.name || c.csv_name || '',
    account_type: c.inferred_account_type || 'checking',
    institution_name: c.inferred_institution_name || '',
    mask: c.inferred_mask || '',
    tracking_mode: c.inferred_tracking_mode || 'transactions',
    owner: c.inferred_owner || 'Joint',
    sync_start_date: defaultCutoffOn ? c.suggested_sync_start_date || '' : '',
    suggested_sync_start_date: c.suggested_sync_start_date || '',
    rows: c.rows || 0,
    min_date: c.min_date || '',
    max_date: c.max_date || '',
    latest_balance: c.latest_balance ?? null,
  }));
}

export default function CsvAccountSetupModal({
  initialCandidates = null,
  existingAccounts = [],
  csvKind: initialCsvKind = 'transactions',
  sourceFilename: initialFilename = '',
  onCreated,
  onClose,
  notify,
}) {
  const fileRef = useRef(null);
  const [dragging, setDragging] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [creating, setCreating] = useState(false);

  const hasInitial = Array.isArray(initialCandidates) && initialCandidates.length > 0;
  const [csvKind, setCsvKind] = useState(initialCsvKind);
  const [sourceFilename, setSourceFilename] = useState(initialFilename);
  const [existingNames, setExistingNames] = useState(existingAccounts);
  const [applyCutoffToAll, setApplyCutoffToAll] = useState(true);
  const [drafts, setDrafts] = useState(() => (hasInitial ? buildDraftRows(initialCandidates, true) : []));
  const [scanned, setScanned] = useState(hasInitial);

  async function handleFileSelected(fileObj) {
    if (!fileObj) return;
    setDetecting(true);
    setSourceFilename(fileObj.name);
    try {
      const fd = new FormData();
      fd.append('file', fileObj);
      const res = await api.detectCsvAccounts(fd);
      setCsvKind(res.csv_kind || 'transactions');
      setExistingNames(res.existing_accounts || []);
      setDrafts(buildDraftRows(res.missing_accounts || [], applyCutoffToAll));
      setScanned(true);
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      setDetecting(false);
    }
  }

  function updateDraft(index, patch) {
    setDrafts((prev) => prev.map((row, idx) => (idx === index ? { ...row, ...patch } : row)));
  }

  function handleToggleCutoffAll(checked) {
    setApplyCutoffToAll(checked);
    setDrafts((prev) =>
      prev.map((row) => ({
        ...row,
        sync_start_date: checked ? row.suggested_sync_start_date || row.sync_start_date : '',
      }))
    );
  }

  function handleSelectAll(selected) {
    setDrafts((prev) => prev.map((row) => ({ ...row, selected })));
  }

  const selectedDrafts = drafts.filter((d) => d.selected && d.name.trim());

  async function handleSubmit(e) {
    e.preventDefault();
    if (selectedDrafts.length === 0) return;
    setCreating(true);
    try {
      const payload = {
        accounts: selectedDrafts.map((d) => ({
          csv_name: d.csv_name,
          name: d.name.trim(),
          account_type: d.account_type,
          institution_name: d.institution_name.trim() || null,
          mask: d.mask.trim() || null,
          tracking_mode: d.tracking_mode,
          sync_cadence: 'manual',
          sync_start_date: d.tracking_mode !== 'balance_only' && d.sync_start_date ? d.sync_start_date : null,
          owner: d.owner.trim() || 'Joint',
        })),
      };
      const res = await api.bulkCreateAccounts(payload);
      const createdCount = res.created?.length || 0;
      const existingCount = res.existing?.length || 0;
      if (notify) {
        const parts = [];
        if (createdCount > 0) parts.push(`Created ${createdCount} account${createdCount === 1 ? '' : 's'}`);
        if (existingCount > 0) parts.push(`${existingCount} already existed`);
        notify(parts.join(' · ') || 'Accounts ready');
      }
      if (onCreated) await onCreated(res);
      if (onClose) onClose();
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      setCreating(false);
    }
  }

  return (
    <SheetModal
      title="Set Up Accounts from CSV"
      maxWidth={760}
      onClose={() => !creating && onClose && onClose()}
    >
      <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {/* Step 1: Pick CSV file (when opened standalone or when user wants to scan another file) */}
        {!scanned ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ fontSize: 13, color: 'var(--ink-secondary)', lineHeight: 1.5 }}>
              Upload a Monarch, Simplifi, or bank CSV (transactions or balance history). Sol will detect every account in the file so you can confirm names, types, banks, and Plaid cutoffs before creating them.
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
                if (f) handleFileSelected(f);
              }}
              onClick={() => fileRef.current?.click()}
            >
              <input
                ref={fileRef}
                type="file"
                accept=".csv,text/csv"
                style={{ display: 'none' }}
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  e.target.value = '';
                  if (f) handleFileSelected(f);
                }}
              />
              <div style={{ fontWeight: 700, fontSize: 14.5 }}>
                {detecting ? 'Scanning CSV for accounts…' : 'Drop a Monarch / Simplifi / Bank .CSV here, or tap to browse'}
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 4 }}>
                Works with both Transactions CSVs and Balance History CSVs
              </div>
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <button type="button" className="btn btn-subtle" onClick={onClose}>
                Cancel
              </button>
            </div>
          </div>
        ) : drafts.length === 0 ? (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14, padding: '8px 0' }}>
            <div
              style={{
                padding: 16,
                borderRadius: 'var(--radius-sm)',
                background: 'var(--bg-subtle)',
                border: '1px solid var(--border-hairline)',
                fontSize: 13,
                color: 'var(--ink-secondary)',
                lineHeight: 1.5,
              }}
            >
              <div style={{ fontWeight: 700, color: 'var(--ink-primary)', marginBottom: 4 }}>
                All accounts in {sourceFilename || 'this CSV'} already exist in Sol
              </div>
              {existingNames.length > 0 && (
                <div>Matched: {existingNames.join(' · ')}</div>
              )}
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() => {
                  setScanned(false);
                  setDrafts([]);
                }}
              >
                Scan Another CSV
              </button>
              <button type="button" className="btn btn-primary btn-sm" onClick={onClose}>
                Done
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSubmit} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ fontSize: 13, color: 'var(--ink-secondary)', lineHeight: 1.5 }}>
              Found <strong>{drafts.length}</strong> account{drafts.length === 1 ? '' : 's'}
              {sourceFilename ? <> in <span className="mono">{sourceFilename}</span></> : ''} that aren’t in Sol yet.
              Review the details below and uncheck any closed or unwanted accounts.
              {existingNames.length > 0 && (
                <span style={{ color: 'var(--ink-muted)' }}>
                  {' '}({existingNames.length} already in Sol: {existingNames.join(', ')})
                </span>
              )}
            </div>

            {/* Bulk Controls */}
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                flexWrap: 'wrap',
                gap: 10,
                padding: '9px 12px',
                borderRadius: 'var(--radius-sm)',
                background: 'var(--bg-subtle)',
                border: '1px solid var(--border-hairline)',
                fontSize: 12.5,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <strong>{selectedDrafts.length} of {drafts.length} selected</strong>
                <button type="button" className="btn btn-subtle btn-sm" style={{ padding: '3px 8px', fontSize: 11.5 }} onClick={() => handleSelectAll(true)}>
                  Select All
                </button>
                <button type="button" className="btn btn-subtle btn-sm" style={{ padding: '3px 8px', fontSize: 11.5 }} onClick={() => handleSelectAll(false)}>
                  None
                </button>
              </div>

              {drafts.some((d) => d.suggested_sync_start_date) && (
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={applyCutoffToAll}
                    onChange={(e) => handleToggleCutoffAll(e.target.checked)}
                  />
                  Set <strong>Ignore Plaid Before</strong> to newest CSV date
                </label>
              )}
            </div>

            {/* Detected Account Cards */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, maxHeight: '52vh', overflowY: 'auto', paddingRight: 2 }}>
              {drafts.map((d, idx) => {
                const isRenamed = d.name.trim() && d.name.trim().toLowerCase() !== d.csv_name.trim().toLowerCase();
                const dateRange =
                  d.min_date && d.max_date
                    ? d.min_date === d.max_date
                      ? d.max_date
                      : `${d.min_date} → ${d.max_date}`
                    : '';
                return (
                  <div
                    key={d.csv_name}
                    style={{
                      padding: '12px 14px',
                      borderRadius: 'var(--radius-sm)',
                      border: `1px solid ${d.selected ? 'var(--border-strong)' : 'var(--border-hairline)'}`,
                      background: d.selected ? 'var(--bg-paper)' : 'var(--bg-canvas)',
                      opacity: d.selected ? 1 : 0.6,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 10,
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, cursor: 'pointer', fontWeight: 700, fontSize: 13.5 }}>
                        <input
                          type="checkbox"
                          checked={d.selected}
                          onChange={(e) => updateDraft(idx, { selected: e.target.checked })}
                        />
                        <span>{d.csv_name}</span>
                        {isRenamed && (
                          <span className="badge badge-neutral" style={{ fontSize: 10.5, padding: '1px 6px' }}>
                            Mapped
                          </span>
                        )}
                      </label>

                      <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        <span>
                          {d.rows} {csvKind === 'balances' ? 'snapshot' : 'row'}{d.rows === 1 ? '' : 's'}
                        </span>
                        {dateRange && <span className="mono">{dateRange}</span>}
                        {d.latest_balance !== null && (
                          <span className="num" style={{ fontWeight: 700, color: 'var(--ink-secondary)' }}>
                            Latest {formatMoney(d.latest_balance)}
                          </span>
                        )}
                      </div>
                    </div>

                    {d.selected && (
                      <div className="form-grid">
                        <div className="field">
                          <label>Account Name</label>
                          <input
                            className="input"
                            style={{ padding: '6px 9px', fontSize: 13 }}
                            value={d.name}
                            onChange={(e) => updateDraft(idx, { name: e.target.value })}
                            required
                          />
                        </div>

                        <div className="field">
                          <label>Account Type</label>
                          <select
                            className="select"
                            style={{ padding: '6px 9px', fontSize: 13 }}
                            value={d.account_type}
                            onChange={(e) => updateDraft(idx, { account_type: e.target.value })}
                          >
                            <option value="checking">Checking</option>
                            <option value="savings">Savings</option>
                            <option value="credit">Credit Card</option>
                            <option value="investment">Investment / Retirement</option>
                            <option value="loan">Loan / Mortgage</option>
                            <option value="asset">Real Estate / Asset</option>
                          </select>
                        </div>

                        <div className="field">
                          <label>Bank / Provider</label>
                          <input
                            className="input"
                            style={{ padding: '6px 9px', fontSize: 13 }}
                            placeholder="e.g. Chase, Vanguard"
                            value={d.institution_name}
                            onChange={(e) => updateDraft(idx, { institution_name: e.target.value })}
                          />
                        </div>

                        <div className="field">
                          <label>Last 4 Digits</label>
                          <input
                            className="input mono"
                            style={{ padding: '6px 9px', fontSize: 13 }}
                            maxLength={4}
                            placeholder="Optional"
                            title="Helps Plaid auto-match this account later"
                            value={d.mask}
                            onChange={(e) => updateDraft(idx, { mask: e.target.value })}
                          />
                        </div>

                        <div className="field">
                          <label>Tracking</label>
                          <select
                            className="select"
                            style={{ padding: '6px 9px', fontSize: 13 }}
                            value={d.tracking_mode}
                            onChange={(e) => updateDraft(idx, { tracking_mode: e.target.value })}
                          >
                            <option value="transactions">Transactions + Balance</option>
                            <option value="balance_only">Balance Only</option>
                          </select>
                        </div>

                        {d.tracking_mode !== 'balance_only' && (
                          <div className="field">
                            <label>Ignore Plaid Before</label>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                              <input
                                type="date"
                                className="input mono"
                                style={{ flex: 1, padding: '6px 8px', fontSize: 12.5, minWidth: 0 }}
                                value={d.sync_start_date}
                                onChange={(e) => updateDraft(idx, { sync_start_date: e.target.value })}
                              />
                              {d.sync_start_date && (
                                <button
                                  type="button"
                                  className="btn btn-subtle btn-sm"
                                  style={{ padding: '5px 7px' }}
                                  title="Clear cutoff"
                                  onClick={() => updateDraft(idx, { sync_start_date: '' })}
                                >
                                  ✕
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', lineHeight: 1.45 }}>
              Tip: Keeping the default CSV name ensures future Monarch or Balance CSV imports match automatically. You can always rename accounts or attach Plaid later in <strong>Settings → Accounts &amp; Sync</strong>.
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, paddingTop: 4 }}>
              {!hasInitial ? (
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  disabled={creating}
                  onClick={() => {
                    setScanned(false);
                    setDrafts([]);
                  }}
                >
                  ← Pick Different CSV
                </button>
              ) : (
                <span />
              )}
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" disabled={creating} onClick={onClose}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary" disabled={creating || selectedDrafts.length === 0}>
                  {creating
                    ? 'Creating…'
                    : `Create ${selectedDrafts.length} Account${selectedDrafts.length === 1 ? '' : 's'}`}
                </button>
              </div>
            </div>
          </form>
        )}
      </div>
    </SheetModal>
  );
}
