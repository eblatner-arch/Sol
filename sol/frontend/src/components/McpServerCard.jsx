import { useEffect, useState } from 'react';
import { api } from '../api';
import { useConfirm } from './ConfirmDialog';

export default function McpServerCard({ notify }) {
  const confirm = useConfirm();
  const [status, setStatus] = useState(null);
  const [publicUrlDraft, setPublicUrlDraft] = useState('');
  const [cfTeamDomainDraft, setCfTeamDomainDraft] = useState('');
  const [cfAudDraft, setCfAudDraft] = useState('');
  const [passcodeDraft, setPasscodeDraft] = useState('');
  const [showSecrets, setShowSecrets] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let active = true;
    api
      .getMcpStatus()
      .then((res) => {
        if (!active) return;
        setStatus(res);
        setPublicUrlDraft(res.public_url || '');
        setCfTeamDomainDraft(res.cf_team_domain || '');
        setCfAudDraft(res.cf_aud || '');
      })
      .catch((err) => {
        if (active) notify(err.message);
      });
    return () => {
      active = false;
    };
  }, [notify]);

  async function updateSettings(patch, successMsg = 'MCP settings updated') {
    setSaving(true);
    try {
      const res = await api.saveMcpSettings(patch);
      setStatus(res);
      setPublicUrlDraft(res.public_url || '');
      setCfTeamDomainDraft(res.cf_team_domain || '');
      setCfAudDraft(res.cf_aud || '');
      if (patch.passcode) setPasscodeDraft('');
      notify(successMsg);
    } catch (err) {
      notify(err.message);
    } finally {
      setSaving(false);
    }
  }

  async function handleCopy(label, text) {
    try {
      await navigator.clipboard.writeText(text || '');
      notify(`Copied ${label}`);
    } catch {
      notify(`Could not copy ${label}`);
    }
  }

  async function handleRotate(rotatePasscode = false) {
    const ok = await confirm({
      title: rotatePasscode ? 'Rotate Credentials & Passcode?' : 'Rotate OAuth Client Credentials?',
      message:
        'This generates a new Client ID and Client Secret and disconnects any active Gemini / MCP sessions until you reconnect with the new credentials.',
      confirmLabel: 'Rotate Now',
      danger: true,
    });
    if (!ok) return;
    setSaving(true);
    try {
      const res = await api.rotateMcpCredentials({ rotate_passcode: rotatePasscode });
      setStatus(res);
      notify('Rotated MCP credentials & revoked old sessions');
    } catch (err) {
      notify(err.message);
    } finally {
      setSaving(false);
    }
  }

  async function handleRevoke(sessionId = null) {
    const ok = await confirm({
      title: sessionId ? 'Disconnect Session?' : 'Revoke All MCP Sessions?',
      message: sessionId
        ? 'This immediately invalidates this client’s OAuth token.'
        : 'This immediately disconnects Gemini and any other connected MCP apps.',
      confirmLabel: 'Revoke',
      danger: true,
    });
    if (!ok) return;
    setSaving(true);
    try {
      const res = await api.revokeMcpTokens({ session_id: sessionId });
      setStatus(res);
      notify(sessionId ? 'Session disconnected' : 'All MCP sessions revoked');
    } catch (err) {
      notify(err.message);
    } finally {
      setSaving(false);
    }
  }

  if (!status) {
    return (
      <section className="panel">
        <div className="panel-body" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
          Loading MCP server settings…
        </div>
      </section>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      {/* Main MCP Status & Toggles */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Gemini &amp; MCP Server</h2>
            <p className="panel-subtitle">
              Streamable HTTP MCP endpoint ({status.tool_count} tools) supporting Cloudflare Access Managed OAuth &amp; OAuth 2.1 + PKCE.
            </p>
          </div>
          <span className={`badge ${status.enabled ? 'badge-income' : 'badge-neutral'}`}>
            {status.enabled ? 'Enabled' : 'Disabled'}
          </span>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '10px 12px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', cursor: 'pointer' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 13.5 }}>Enable Sol MCP Server</div>
                <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                  Turns on <span className="mono">/mcp</span>. Turn off anytime as an instant kill switch.
                </div>
              </div>
              <input
                type="checkbox"
                checked={Boolean(status.enabled)}
                disabled={saving}
                onChange={(e) =>
                  updateSettings(
                    { enabled: e.target.checked },
                    e.target.checked ? 'MCP server enabled' : 'MCP server disabled'
                  )
                }
              />
            </label>

            <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '10px 12px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', cursor: 'pointer' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 13.5 }}>Allow Full Read &amp; Write</div>
                <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                  Lets Gemini create/edit transactions, budgets, categories/groups, recurring bills, rules, and accounts. Uncheck for Read-Only.
                </div>
              </div>
              <input
                type="checkbox"
                checked={Boolean(status.allow_writes)}
                disabled={saving}
                onChange={(e) =>
                  updateSettings(
                    { allow_writes: e.target.checked },
                    e.target.checked ? 'Full Read & Write enabled' : 'Switched MCP to Read-Only mode'
                  )
                }
              />
            </label>

            <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '10px 12px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', cursor: 'pointer' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 13.5 }}>Allow Dynamic Client Registration (Direct OAuth only)</div>
                <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                  Leave OFF when using Cloudflare Access Managed OAuth or static Client ID &amp; Secret.
                </div>
              </div>
              <input
                type="checkbox"
                checked={Boolean(status.allow_dcr)}
                disabled={saving}
                onChange={(e) =>
                  updateSettings(
                    { allow_dcr: e.target.checked },
                    e.target.checked ? 'Dynamic Client Registration enabled' : 'Locked to static OAuth credentials'
                  )
                }
              />
            </label>
          </div>

          {/* Public Cloudflare Domain Override */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              updateSettings({ public_url: publicUrlDraft }, 'Saved public HTTPS URL');
            }}
            style={{ display: 'flex', gap: 8, alignItems: 'flex-end', flexWrap: 'wrap' }}
          >
            <div className="field" style={{ flex: '1 1 240px' }}>
              <label htmlFor="mcp-public-url">Public HTTPS Domain (Cloudflare Tunnel)</label>
              <input
                id="mcp-public-url"
                className="input mono"
                placeholder="https://sol.yourdomain.com"
                value={publicUrlDraft}
                onChange={(e) => setPublicUrlDraft(e.target.value)}
              />
            </div>
            <button type="submit" className="btn btn-primary btn-sm" disabled={saving} style={{ height: 38 }}>
              Save URL
            </button>
          </form>
        </div>
      </section>

      {/* Cloudflare Access Managed OAuth (Edge Auth — Zero Bypass Rules) */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Cloudflare Access Managed OAuth</h2>
            <p className="panel-subtitle">
              Recommended: Cloudflare authenticates Gemini at the edge and blocks bad tokens before they reach your home server — zero Access Bypass rules needed.
            </p>
          </div>
          <span className={`badge ${status.cf_access_enabled ? 'badge-income' : 'badge-neutral'}`}>
            {status.cf_access_enabled ? 'Active' : 'Off'}
          </span>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '10px 12px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', cursor: 'pointer' }}>
            <div>
              <div style={{ fontWeight: 700, fontSize: 13.5 }}>Accept Cloudflare Access Managed OAuth</div>
              <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                Cryptographically verifies Cloudflare’s <span className="mono">Cf-Access-Jwt-Assertion</span> RS256 JWT on <span className="mono">/mcp</span>.
              </div>
            </div>
            <input
              type="checkbox"
              checked={Boolean(status.cf_access_enabled)}
              disabled={saving}
              onChange={(e) =>
                updateSettings(
                  { cf_access_enabled: e.target.checked },
                  e.target.checked ? 'Cloudflare Access Managed OAuth enabled' : 'Cloudflare Access Managed OAuth disabled'
                )
              }
            />
          </label>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              updateSettings(
                {
                  cf_access_enabled: true,
                  cf_team_domain: cfTeamDomainDraft,
                  cf_aud: cfAudDraft,
                },
                'Saved Cloudflare Access Managed OAuth settings'
              );
            }}
            style={{ display: 'flex', flexDirection: 'column', gap: 10 }}
          >
            <div className="field">
              <label htmlFor="mcp-cf-team">Cloudflare Zero Trust Team Domain</label>
              <input
                id="mcp-cf-team"
                className="input mono"
                placeholder="https://yourteam.cloudflareaccess.com"
                value={cfTeamDomainDraft}
                onChange={(e) => setCfTeamDomainDraft(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="mcp-cf-aud">Application Audience (AUD) Tag</label>
              <input
                id="mcp-cf-aud"
                className="input mono"
                placeholder="Paste 64-character AUD tag from Access → Applications → Sol Budget"
                value={cfAudDraft}
                onChange={(e) => setCfAudDraft(e.target.value)}
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
              <button type="submit" className="btn btn-primary btn-sm" disabled={saving}>
                Save Cloudflare Auth
              </button>
            </div>
          </form>
        </div>
      </section>

      {/* Gemini Connection Credentials Card */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              {status.cf_access_enabled ? 'Direct OAuth 2.1 Credentials (Optional Fallback)' : 'Gemini Connector Credentials'}
            </h2>
            <p className="panel-subtitle">
              {status.cf_access_enabled
                ? 'With Cloudflare Managed OAuth enabled, you only need the MCP Server URL in Gemini (leave Client ID & Secret blank).'
                : <>Paste these into <strong>gemini.google.com → Connectors → + Custom</strong>.</>}
            </p>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowSecrets((v) => !v)}>
              {showSecrets ? 'Hide Secrets' : 'Reveal Secrets'}
            </button>
            <button type="button" className="btn btn-subtle btn-sm" disabled={saving} onClick={() => handleRotate(false)}>
              Rotate Keys
            </button>
          </div>
        </div>

        <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {[
            { label: 'MCP Server URL', val: status.mcp_url, secret: false },
            { label: 'OAuth Client ID', val: status.client_id, secret: false },
            { label: 'OAuth Client Secret', val: status.client_secret, secret: true },
            { label: 'Consent Passcode (for Approve screen)', val: status.passcode, secret: true },
          ].map((row) => (
            <div key={row.label} className="field">
              <label>{row.label}</label>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <input
                  readOnly
                  className="input mono"
                  style={{ flex: 1 }}
                  type={row.secret && !showSecrets ? 'password' : 'text'}
                  value={row.val || ''}
                />
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  style={{ height: 38, flexShrink: 0 }}
                  onClick={() => handleCopy(row.label, row.val)}
                >
                  Copy
                </button>
              </div>
            </div>
          ))}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!passcodeDraft.trim()) return;
              updateSettings({ passcode: passcodeDraft }, 'Updated consent passcode');
            }}
            style={{ display: 'flex', gap: 8, alignItems: 'flex-end', flexWrap: 'wrap', paddingTop: 6, borderTop: '1px solid var(--border-hairline)' }}
          >
            <div className="field" style={{ flex: '1 1 200px' }}>
              <label htmlFor="mcp-custom-pass">Set Custom Consent Passcode (min 6 chars)</label>
              <input
                id="mcp-custom-pass"
                type="password"
                className="input mono"
                placeholder="Enter new passcode…"
                value={passcodeDraft}
                onChange={(e) => setPasscodeDraft(e.target.value)}
              />
            </div>
            <button type="submit" className="btn btn-subtle btn-sm" disabled={saving || passcodeDraft.trim().length < 6} style={{ height: 38 }}>
              Update Passcode
            </button>
          </form>
        </div>
      </section>

      {/* Active Connected Sessions */}
      <section className="panel">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Connected MCP Sessions ({status.active_session_count})</h2>
            <p className="panel-subtitle">Active OAuth 2.1 tokens authorized to access Sol.</p>
          </div>
          {status.active_session_count > 0 && (
            <button type="button" className="btn btn-danger btn-sm" disabled={saving} onClick={() => handleRevoke(null)}>
              Revoke All
            </button>
          )}
        </div>
        {status.active_sessions.length === 0 ? (
          <div className="panel-body" style={{ fontSize: 13, color: 'var(--ink-muted)' }}>
            No active MCP sessions yet.
          </div>
        ) : (
          <div>
            {status.active_sessions.map((sess) => (
              <div key={sess.id} className="tx-feed-row" style={{ cursor: 'default' }}>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ fontWeight: 700, fontSize: 13.5 }}>{sess.client_name}</div>
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                    Connected {sess.created_at?.slice(0, 10)} · Last used {sess.last_used_at?.slice(0, 16).replace('T', ' ')} UTC
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-danger btn-sm"
                  disabled={saving}
                  onClick={() => handleRevoke(sess.id)}
                >
                  Revoke
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Recent Tool Audit Log */}
      {status.recent_audit.length > 0 && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Recent MCP Activity</h2>
              <p className="panel-subtitle">Last {status.recent_audit.length} tool calls executed via MCP.</p>
            </div>
          </div>
          <div>
            {status.recent_audit.map((entry, idx) => (
              <div key={`${entry.at}-${idx}`} className="tx-feed-row" style={{ cursor: 'default' }}>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span className="mono" style={{ fontWeight: 700, fontSize: 12.5 }}>{entry.tool}</span>
                    <span className={`badge ${entry.status === 'ok' ? 'badge-income' : 'badge-danger'}`}>
                      {entry.status}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 2 }}>
                    {entry.at?.replace('T', ' ').slice(0, 19)} UTC · {entry.summary || entry.client}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
