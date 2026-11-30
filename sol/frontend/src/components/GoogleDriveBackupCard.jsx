import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { useConfirm } from './ConfirmDialog';
import SheetModal from './SheetModal';

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function formatTimestamp(ts) {
  if (!ts) return 'Never';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return 'Never';
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

function formatScheduleTime(hour, minute) {
  const h = Number(hour ?? 3);
  const m = String(Number(minute ?? 17)).padStart(2, '0');
  const ampm = h >= 12 ? 'PM' : 'AM';
  const h12 = h % 12 || 12;
  return `${h12}:${m} ${ampm}`;
}

export default function GoogleDriveBackupCard({ onDataChanged, notify }) {
  const confirm = useConfirm();
  const [status, setStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [showConfig, setShowConfig] = useState(false);
  const [backingUp, setBackingUp] = useState(false);
  const [connecting, setConnecting] = useState(false);

  const [form, setForm] = useState({
    google_client_id: '',
    google_client_secret: '',
    drive_folder: 'Sol Budget (Home Assistant)',
    drive_backup_enabled: true,
    drive_retention_days: 7,
    drive_emergency_enabled: true,
    drive_emergency_folder: 'Finances — In Case of Emergency',
  });

  // Restore from Drive modal state
  const [showRestoreModal, setShowRestoreModal] = useState(false);
  const [loadingSnapshots, setLoadingSnapshots] = useState(false);
  const [snapshots, setSnapshots] = useState([]);
  const [restoringId, setRestoringId] = useState(null);

  const fetchStatus = useCallback(async (syncForm = false) => {
    try {
      const res = await api.getGoogleDriveStatus();
      setStatus(res);
      if (syncForm) {
        setForm((prev) => ({
          ...prev,
          drive_folder: res.folder || 'Sol Budget (Home Assistant)',
          drive_backup_enabled: res.enabled !== false,
          drive_retention_days: res.retention_days ?? 7,
          drive_emergency_enabled: res.emergency_enabled !== false,
          drive_emergency_folder: res.emergency_folder || 'Finances — In Case of Emergency',
        }));
      }
      return res;
    } catch (err) {
      if (notify) notify(err.message);
      return null;
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    let active = true;
    api
      .getGoogleDriveStatus()
      .then((res) => {
        if (!active) return;
        setStatus(res);
        setForm((prev) => ({
          ...prev,
          drive_folder: res.folder || 'Sol Budget (Home Assistant)',
          drive_backup_enabled: res.enabled !== false,
          drive_retention_days: res.retention_days ?? 7,
          drive_emergency_enabled: res.emergency_enabled !== false,
          drive_emergency_folder: res.emergency_folder || 'Finances — In Case of Emergency',
        }));
      })
      .catch((err) => {
        if (active && notify) notify(err.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [notify]);

  // Poll automatically while Google Device Flow sign-in is pending
  const pendingActive = Boolean(status?.pending && !status?.pending?.error && !status?.connected);
  const pollCbRef = useRef({ fetchStatus, notify });
  useEffect(() => {
    pollCbRef.current = { fetchStatus, notify };
  }, [fetchStatus, notify]);
  useEffect(() => {
    if (!pendingActive) return undefined;
    const timer = setInterval(async () => {
      const { fetchStatus: doFetch, notify: doNotify } = pollCbRef.current;
      const res = await doFetch(false);
      if (res?.connected) {
        if (doNotify) doNotify(`Connected Google Drive${res.email ? ` as ${res.email}` : ''}!`);
      }
    }, 3000);
    return () => clearInterval(timer);
  }, [pendingActive]);

  async function handleSaveSettings(e) {
    e.preventDefault();
    try {
      const res = await api.saveGoogleDriveSettings({
        google_client_id: form.google_client_id.trim() || undefined,
        google_client_secret: form.google_client_secret.trim() || undefined,
        drive_folder: form.drive_folder.trim() || 'Sol Budget (Home Assistant)',
        drive_backup_enabled: Boolean(form.drive_backup_enabled),
        drive_retention_days: Number(form.drive_retention_days) || 7,
        drive_emergency_enabled: Boolean(form.drive_emergency_enabled),
        drive_emergency_folder: form.drive_emergency_folder.trim() || 'Finances — In Case of Emergency',
      });
      setStatus(res);
      setForm((prev) => ({ ...prev, google_client_id: '', google_client_secret: '' }));
      setShowConfig(false);
      if (notify) notify('Saved Google Drive backup settings');
    } catch (err) {
      if (notify) notify(err.message);
    }
  }

  async function handleConnect() {
    setConnecting(true);
    try {
      await api.connectGoogleDrive();
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      await fetchStatus(false);
      setConnecting(false);
    }
  }

  async function handleDisconnect() {
    const ok = await confirm({
      title: 'Disconnect Google Drive?',
      message: 'Automatic daily backups to Google Drive will pause. Existing backup files in your Drive will NOT be deleted.',
      confirmLabel: 'Disconnect',
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await api.disconnectGoogleDrive();
      setStatus(res);
      if (notify) notify('Disconnected Google Drive');
    } catch (err) {
      if (notify) notify(err.message);
    }
  }

  async function handleBackupNow() {
    setBackingUp(true);
    try {
      const res = await api.runGoogleDriveBackup();
      const prunedNote = res.pruned_dates?.length ? ` · pruned ${res.pruned_dates.length} old` : '';
      if (notify) {
        notify(`Backed up ${res.uploaded?.length || 5} files to Google Drive (${res.backup_date}${prunedNote})`);
      }
    } catch (err) {
      if (notify) notify(err.message);
    } finally {
      await fetchStatus(false);
      setBackingUp(false);
    }
  }

  async function handleOpenSnapshots() {
    setShowRestoreModal(true);
    setLoadingSnapshots(true);
    try {
      const res = await api.listGoogleDriveBackups();
      setSnapshots(res.snapshots || []);
    } catch (err) {
      if (notify) notify(err.message);
      setSnapshots([]);
      await fetchStatus(false);
    } finally {
      setLoadingSnapshots(false);
    }
  }

  async function handleRestoreSnapshot(snap) {
    if (!snap?.backup_file_id) {
      if (notify) notify('No .backup file found in that snapshot folder.');
      return;
    }
    const ok = await confirm({
      title: `Restore ${snap.date} Backup?`,
      message:
        `This will replace your current Sol database with the ${snap.date} snapshot from Google Drive.\n\nA local safety copy (budget.db.pre-restore) is saved automatically first.`,
      confirmLabel: 'Restore Snapshot',
      danger: true,
    });
    if (!ok) return;

    setRestoringId(snap.folder_id);
    try {
      const res = await api.restoreGoogleDriveBackup({
        file_id: snap.backup_file_id,
        folder_id: snap.folder_id,
      });
      setShowRestoreModal(false);
      const txCount = res.counts?.transactions ?? 0;
      const acctCount = res.counts?.accounts ?? 0;
      if (notify) notify(`Restored ${snap.date} backup (${acctCount} accounts, ${txCount} transactions)`);
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      if (notify) notify(err.message);
      await fetchStatus(false);
    } finally {
      setRestoringId(null);
    }
  }

  async function handleCopyCode(code) {
    try {
      await navigator.clipboard.writeText(code);
      if (notify) notify(`Copied code ${code}`);
    } catch {
      if (notify) notify(`Code: ${code}`);
    }
  }

  const connected = Boolean(status?.connected);
  const configured = Boolean(status?.configured);
  const pending = status?.pending;

  return (
    <section className="panel">
      <div className="panel-header">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h2 className="panel-title">Google Drive Daily Backups</h2>
            {!loading && (
              <span className={`badge ${connected ? 'badge-income' : 'badge-neutral'}`}>
                {connected ? `Connected${status.email ? ` · ${status.email}` : ''}` : configured ? 'Ready to Connect' : 'Not Configured'}
              </span>
            )}
          </div>
          <p className="panel-subtitle">
            Runs nightly at <strong>{formatScheduleTime(status?.sync_hour, status?.sync_minute)}</strong> and keeps a rolling{' '}
            <strong>{status?.retention_days ?? 7}-day</strong> archive: Family Financial Guide, Accounts &amp; Recurring lists, full <span className="mono">.backup</span>, plus Monarch &amp; Simplifi CSVs &amp; ZIPs.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-subtle btn-sm"
          onClick={() => setShowConfig((v) => !v)}
        >
          {showConfig ? 'Hide Setup' : 'Setup'}
        </button>
      </div>

      <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
        {/* Status Summary Row */}
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            gap: 12,
            justifyContent: 'space-between',
            alignItems: 'center',
            padding: '10px 12px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--bg-subtle)',
            border: '1px solid var(--border-hairline)',
            fontSize: 12.5,
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
            <div>
              <span style={{ color: 'var(--ink-muted)' }}>7-Day Archive: </span>
              <strong>{status?.folder || 'Sol Budget (Home Assistant)'}</strong>
              {status?.folder_url && (
                <>
                  {' · '}
                  <a
                    href={status.folder_url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: 'var(--accent-sol)', fontWeight: 600, textDecoration: 'none' }}
                  >
                    Open in Drive ↗
                  </a>
                </>
              )}
            </div>
            {status?.emergency_enabled !== false && (
              <div>
                <span style={{ color: 'var(--ink-muted)' }}>Emergency Copy (Latest): </span>
                <strong>{status?.emergency_folder || 'Finances — In Case of Emergency'}</strong>
                {status?.emergency_folder_url && (
                  <>
                    {' · '}
                    <a
                      href={status.emergency_folder_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: 'var(--accent-sol)', fontWeight: 600, textDecoration: 'none' }}
                    >
                      Open in Drive ↗
                    </a>
                  </>
                )}
              </div>
            )}
            <div style={{ color: 'var(--ink-muted)' }}>
              Last backup: <strong style={{ color: 'var(--ink-primary)' }}>{formatTimestamp(status?.last_backup)}</strong>
              {' · '}
              Auto-backup: <strong style={{ color: 'var(--ink-primary)' }}>{status?.enabled !== false ? 'On' : 'Paused'}</strong>
            </div>
          </div>

          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {connected ? (
              <>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={backingUp}
                  onClick={handleBackupNow}
                >
                  {backingUp ? 'Backing Up…' : 'Back Up Now'}
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  onClick={handleOpenSnapshots}
                >
                  Restore from Drive…
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  style={{ color: 'var(--accent-danger)' }}
                  onClick={handleDisconnect}
                >
                  Disconnect
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={connecting}
                onClick={() => (configured ? handleConnect() : setShowConfig(true))}
              >
                {connecting ? 'Starting…' : configured ? 'Connect Google Drive' : 'Add OAuth Credentials'}
              </button>
            )}
          </div>
        </div>

        {/* Last Error Banner */}
        {status?.last_error && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-sm)',
              background: 'var(--accent-danger-soft)',
              color: 'var(--accent-danger)',
              fontSize: 12.5,
              fontWeight: 500,
            }}
          >
            {status.last_error}
          </div>
        )}

        {/* Active Google Device Flow Sign-In Box */}
        {pending && !connected && (
          <div
            style={{
              padding: 14,
              borderRadius: 'var(--radius-sm)',
              background: 'var(--accent-sol-soft)',
              border: '1px solid var(--border-hairline)',
              display: 'flex',
              flexDirection: 'column',
              gap: 10,
            }}
          >
            <div style={{ fontSize: 13, fontWeight: 700, color: 'var(--ink-primary)' }}>
              Finish connecting Google Drive
            </div>
            {pending.error ? (
              <div style={{ fontSize: 12.5, color: 'var(--accent-danger)' }}>{pending.error}</div>
            ) : (
              <>
                <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', lineHeight: 1.5 }}>
                  Copy this code, open Google’s device sign-in page, and approve access (scoped strictly to Sol’s own backup files).
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                  <span
                    className="mono"
                    style={{
                      fontSize: 20,
                      fontWeight: 800,
                      letterSpacing: '0.08em',
                      padding: '6px 12px',
                      borderRadius: 8,
                      background: 'var(--bg-paper)',
                      border: '1px solid var(--border-strong)',
                    }}
                  >
                    {pending.user_code}
                  </span>
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    onClick={() => handleCopyCode(pending.user_code)}
                  >
                    Copy Code
                  </button>
                  <a
                    href={pending.verification_url}
                    target="_blank"
                    rel="noreferrer"
                    className="btn btn-primary btn-sm"
                    style={{ textDecoration: 'none' }}
                  >
                    Open Google Sign-In ↗
                  </a>
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                  Waiting for approval… this panel updates automatically once you approve.
                </div>
              </>
            )}
          </div>
        )}

        {/* What Gets Backed Up Summary */}
        <div style={{ fontSize: 12, color: 'var(--ink-muted)', lineHeight: 1.55, display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div>
            Each daily folder (<span className="mono">YYYY-MM-DD/</span>) contains:{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>00-START-HERE Family Financial Guide (.html)</strong>,{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>Accounts Directory (.csv)</strong>,{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>Recurring Bills (.csv)</strong>,{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>Full Sol .backup</strong>,{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>Monarch .zip &amp; .csv</strong>, and{' '}
            <strong style={{ color: 'var(--ink-secondary)' }}>Simplifi .zip &amp; .csv</strong>. Older folders beyond{' '}
            {status?.retention_days ?? 7} days are moved to Drive Trash.
          </div>
          {status?.emergency_enabled !== false && (
            <div>
              <strong style={{ color: 'var(--ink-secondary)' }}>Emergency Copy in Drive:</strong>{' '}
              After your first backup, drag <strong>{status?.emergency_folder || 'Finances — In Case of Emergency'}</strong> once into your{' '}
              <span className="mono">Important Documents / In Case of Emergency</span> folder. Sol tracks it by permanent Drive ID and keeps the latest files updated there automatically every night.
            </div>
          )}
        </div>

        {/* Collapsible Setup Form */}
        {showConfig && (
          <form
            onSubmit={handleSaveSettings}
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: 12,
              paddingTop: 12,
              borderTop: '1px solid var(--border-hairline)',
            }}
          >
            <div style={{ fontSize: 12, color: 'var(--ink-muted)', lineHeight: 1.5 }}>
              Uses a Google OAuth <strong>TVs &amp; Limited Input devices</strong> Client ID &amp; Secret (paste here or set in the Home Assistant add-on Configuration tab).
            </div>

            <div className="form-grid-2">
              <div className="field">
                <label>
                  Google Client ID {status?.has_client_id ? '(saved — leave blank to keep)' : ''}
                </label>
                <input
                  className="input"
                  value={form.google_client_id}
                  onChange={(e) => setForm({ ...form, google_client_id: e.target.value })}
                  placeholder={status?.client_id_preview || 'xxxx.apps.googleusercontent.com'}
                />
              </div>
              <div className="field">
                <label>
                  Google Client Secret {status?.has_client_secret ? '(saved — leave blank to keep)' : ''}
                </label>
                <input
                  className="input"
                  type="password"
                  value={form.google_client_secret}
                  onChange={(e) => setForm({ ...form, google_client_secret: e.target.value })}
                  placeholder={status?.has_client_secret ? '••••••••••••' : 'GOCSPX-…'}
                />
              </div>
            </div>

            <div className="form-grid-2">
              <div className="field">
                <label>7-Day Archive Folder Name</label>
                <input
                  className="input"
                  value={form.drive_folder}
                  onChange={(e) => setForm({ ...form, drive_folder: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Keep Daily Snapshots (Days)</label>
                <input
                  className="input num"
                  type="number"
                  min={1}
                  max={90}
                  value={form.drive_retention_days}
                  onChange={(e) => {
                    const raw = e.target.value;
                    setForm({ ...form, drive_retention_days: raw === '' ? '' : Number(raw) });
                  }}
                  required
                />
              </div>
            </div>

            <div className="form-grid-2">
              <div className="field">
                <label>Emergency Mirror Folder Name (Always Latest)</label>
                <input
                  className="input"
                  value={form.drive_emergency_folder}
                  onChange={(e) => setForm({ ...form, drive_emergency_folder: e.target.value })}
                  disabled={!form.drive_emergency_enabled}
                />
              </div>
              <div className="field" style={{ justifyContent: 'flex-end' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13, marginTop: 8 }}>
                  <input
                    type="checkbox"
                    checked={form.drive_emergency_enabled}
                    onChange={(e) => setForm({ ...form, drive_emergency_enabled: e.target.checked })}
                  />
                  Also mirror latest copy to Emergency folder
                </label>
              </div>
            </div>

            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 13 }}>
              <input
                type="checkbox"
                checked={form.drive_backup_enabled}
                onChange={(e) => setForm({ ...form, drive_backup_enabled: e.target.checked })}
              />
              Enable automatic daily backup to Google Drive
            </label>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowConfig(false)}>
                Cancel
              </button>
              <button type="submit" className="btn btn-primary btn-sm">
                Save Drive Settings
              </button>
            </div>
          </form>
        )}
      </div>

      {/* Snapshots & Restore Modal */}
      {showRestoreModal && (
        <SheetModal
          title="Google Drive Backup Snapshots"
          maxWidth={560}
          onClose={() => setShowRestoreModal(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {loadingSnapshots ? (
              <div style={{ fontSize: 13, color: 'var(--ink-muted)', padding: '16px 0' }}>
                Loading snapshots from Google Drive…
              </div>
            ) : snapshots.length === 0 ? (
              <div style={{ fontSize: 13, color: 'var(--ink-muted)', padding: '16px 0' }}>
                No snapshots found in Google Drive yet. Tap <strong>Back Up Now</strong> to create your first one.
              </div>
            ) : (
              snapshots.map((snap) => (
                <div
                  key={snap.folder_id}
                  style={{
                    padding: 12,
                    borderRadius: 'var(--radius-sm)',
                    border: '1px solid var(--border-hairline)',
                    background: 'var(--bg-subtle)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                    <div>
                      <div style={{ fontWeight: 700, fontSize: 14 }}>{snap.date}</div>
                      <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                        {snap.files.length} files ·{' '}
                        <a
                          href={snap.folder_url}
                          target="_blank"
                          rel="noreferrer"
                          style={{ color: 'var(--accent-sol)', textDecoration: 'none' }}
                        >
                          Open folder ↗
                        </a>
                      </div>
                    </div>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={!snap.backup_file_id || restoringId === snap.folder_id}
                      onClick={() => handleRestoreSnapshot(snap)}
                    >
                      {restoringId === snap.folder_id ? 'Restoring…' : 'Restore .backup'}
                    </button>
                  </div>

                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {snap.files.map((f) => (
                      <span
                        key={f.id}
                        className="badge badge-neutral"
                        style={{ fontSize: 11, fontFamily: 'var(--font-mono)' }}
                      >
                        {f.name} ({formatBytes(f.size_bytes)})
                      </span>
                    ))}
                  </div>
                </div>
              ))
            )}
          </div>
        </SheetModal>
      )}
    </section>
  );
}
