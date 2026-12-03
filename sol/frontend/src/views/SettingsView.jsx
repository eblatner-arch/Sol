import { useEffect, useRef, useState } from 'react';
import { api, formatMoney } from '../api';
import AccountIcon from '../components/AccountIcon';
import AccountPicker from '../components/AccountPicker';
import CategoriesManagerPanel from '../components/CategoriesManagerPanel';
import CategoryPicker from '../components/CategoryPicker';
import { useConfirm } from '../components/ConfirmDialog';
import CsvAccountSetupModal from '../components/CsvAccountSetupModal';
import GoogleDriveBackupCard from '../components/GoogleDriveBackupCard';
import McpServerCard from '../components/McpServerCard';
import {
  amountBoundsFromCondition,
  amountConditionFromBounds,
  formatRuleAmountBadge,
  RuleAmountFields,
  RuleMatchPreviewList,
} from '../components/RuleMatchPreview';
import SheetModal from '../components/SheetModal';
import ZillowPropertiesCard from '../components/ZillowPropertiesCard';
import { openPlaidLinkModal } from '../plaidLink';

function formatDailyIntervalLabel(minutes) {
  const m = Number(minutes);
  if (!Number.isFinite(m) || m <= 0) return 'Nightly only';
  if (m === 60) return 'Every 60 min';
  if (m < 60) return `Every ${m} min`;
  if (m % 60 === 0) {
    const hrs = m / 60;
    return hrs === 1 ? 'Every 1 hour' : `Every ${hrs} hours`;
  }
  return `Every ${m} min`;
}

function formatSyncTimestamp(iso) {
  if (!iso) return 'Never';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) {
    return String(iso).replace('T', ' ').replace('Z', '');
  }
  const diffSec = Math.floor((Date.now() - dt.getTime()) / 1000);
  if (diffSec < 60 && diffSec >= 0) return 'Just now';
  if (diffSec >= 60 && diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec >= 3600 && diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  if (diffSec >= 86400 && diffSec < 604800) return `${Math.floor(diffSec / 86400)}d ago`;
  return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function getConsentBadge(iso) {
  if (!iso) return null;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return null;
  const daysLeft = Math.floor((dt.getTime() - Date.now()) / 86400000);
  if (daysLeft < 0) {
    return { label: 'Consent expired', urgent: true };
  }
  if (daysLeft === 0) {
    return { label: 'Consent expires today', urgent: true };
  }
  return {
    label: `Consent expires in ${daysLeft}d`,
    urgent: daysLeft <= 7,
  };
}

function computePlaidItemHealth(inst, nowMs = Date.now()) {
  if (inst?.health?.state) return inst.health;
  const STALE_MS = 48 * 60 * 60 * 1000;
  const CONSENT_WARN_MS = 7 * 24 * 60 * 60 * 1000;

  const lastSuccessMs = inst?.plaid_last_update_at ? new Date(inst.plaid_last_update_at).getTime() : NaN;
  const lastFailMs = inst?.plaid_last_failed_at ? new Date(inst.plaid_last_failed_at).getTime() : NaN;
  const consentExpMs = inst?.consent_expiration_time ? new Date(inst.consent_expiration_time).getTime() : NaN;

  const errCode =
    inst?.last_error_code ||
    (inst?.status && inst.status !== 'ok' ? inst.last_error || inst.status : null);

  if (errCode) {
    return { state: 'action_required', label: 'Action Required', reason: errCode };
  }
  if (!Number.isNaN(consentExpMs) && consentExpMs - nowMs <= CONSENT_WARN_MS) {
    return { state: 'action_required', label: 'Action Required', reason: 'Consent expiring soon' };
  }
  if (!Number.isNaN(lastFailMs) && (Number.isNaN(lastSuccessMs) || lastFailMs > lastSuccessMs)) {
    return { state: 'failing', label: 'Failing', reason: 'Last background bank update failed' };
  }
  if (inst?.has_daily_account !== false && !Number.isNaN(lastSuccessMs) && nowMs - lastSuccessMs > STALE_MS) {
    return { state: 'failing', label: 'Failing', reason: 'No bank update in over 48 hours' };
  }
  return { state: 'healthy', label: 'Healthy', reason: null };
}

function MerchantLogoAvatar({ merchant }) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [merchant.merchant_logo_url]);

  if (merchant.merchant_logo_url && !imgFailed) {
    return (
      <img
        src={merchant.merchant_logo_url}
        alt={merchant.merchant}
        loading="lazy"
        onError={() => setImgFailed(true)}
        style={{
          width: 32,
          height: 32,
          borderRadius: 10,
          background: '#ffffff',
          objectFit: 'contain',
          padding: 3,
          border: '1px solid var(--border-hairline)',
          flexShrink: 0,
        }}
      />
    );
  }
  return (
    <span
      style={{
        width: 32,
        height: 32,
        borderRadius: 10,
        background: merchant.brand_color,
        color: '#fff',
        fontWeight: 800,
        fontSize: 11.5,
        display: 'inline-flex',
        alignItems: 'center',
        justifyContent: 'center',
        flexShrink: 0,
      }}
    >
      {merchant.brand_badge}
    </span>
  );
}

export default function SettingsView({
  accounts = [],
  categoriesTree,
  bills = [],
  initialSubTab = 'categories',
  onDataChanged,
  notify,
}) {
  const confirm = useConfirm();
  const [subTab, setSubTab] = useState(initialSubTab || 'categories'); // 'categories' | 'plaid' | 'rules' | 'merchants' | 'backups'
  const [instInfo, setInstInfo] = useState(() => api.getCachedInstitutions() || null);
  const [rules, setRules] = useState(() => api.getCachedRules()?.rules || []);
  const [merchants, setMerchants] = useState(() => api.getCachedMerchants()?.merchants || []);
  const [syncing, setSyncing] = useState(false);
  const [refreshingLogos, setRefreshingLogos] = useState(false);

  // Collapsible Forms (Progressive Disclosure)
  const [showPlaidKeys, setShowPlaidKeys] = useState(false);
  const [showAddAcct, setShowAddAcct] = useState(false);
  const [showCsvAccountSetup, setShowCsvAccountSetup] = useState(false);
  const [showRuleForm, setShowRuleForm] = useState(false);
  const [plaidForm, setPlaidForm] = useState(() => {
    const cached = api.getCachedInstitutions();
    return {
      plaid_client_id: '',
      plaid_secret: '',
      plaid_env: cached?.plaid_env || 'production',
      plaid_redirect_uri: cached?.plaid_redirect_uri || '',
      plaid_trial_item_cap: cached?.plaid_trial_item_cap ?? 0,
      sync_hour: cached?.sync_hour ?? 3,
      sync_minute: cached?.sync_minute ?? 17,
      daily_sync_interval_minutes: cached?.daily_sync_interval_minutes ?? 60,
    };
  });

  // Manual Account Form
  const [newAcct, setNewAcct] = useState({
    name: '',
    institution_name: '',
    mask: '',
    account_type: 'checking',
    tracking_mode: 'transactions',
    sync_cadence: 'manual',
    sync_day: 1,
    sync_start_date: '',
    owner: 'Joint',
    initial_balance: '',
  });

  // Attach Plaid -> Take Over Manual Account Modal
  const [attachModal, setAttachModal] = useState(null);
  const [attaching, setAttaching] = useState(false);
  const [editingAccountId, setEditingAccountId] = useState(null);
  const [reconnectingKey, setReconnectingKey] = useState(null);

  // Rule Create / Edit Form
  const [editingRuleId, setEditingRuleId] = useState(null);
  const [ruleForm, setRuleForm] = useState({
    priority: 50,
    match_type: 'contains',
    match_merchant_regex: '',
    exclude_merchant_contains: '',
    direction: 'any',
    match_account_id: '',
    amount_op: 'any',
    amount_val: '',
    amount_max: '',
    set_merchant: '',
    set_category_id: '',
    set_transfer_account_id: '',
    set_bill_id: '',
    set_is_bill: false,
    set_is_transfer: false,
    set_exclude_from_budget: false,
    set_exclude_from_reports: false,
    set_is_reviewed: false,
  });
  const [ruleTestResult, setRuleTestResult] = useState(null);

  // Merchant Rename Modal
  const [renamingMerchant, setRenamingMerchant] = useState(null);

  function loadSettingsData() {
    return Promise.all([api.getInstitutions(), api.getRules(), api.getMerchants()])
      .then(([instRes, rulesRes, merchRes]) => {
        setInstInfo(instRes);
        setRules(rulesRes.rules || []);
        setMerchants(merchRes.merchants || []);
        setPlaidForm((prev) => ({
          ...prev,
          plaid_env: instRes.plaid_env || 'production',
          plaid_redirect_uri: instRes.plaid_redirect_uri || '',
          plaid_trial_item_cap: instRes.plaid_trial_item_cap ?? 10,
          sync_hour: instRes.sync_hour ?? 3,
          sync_minute: instRes.sync_minute ?? 17,
          daily_sync_interval_minutes: instRes.daily_sync_interval_minutes ?? 60,
        }));
      })
      .catch((err) => notify(err.message));
  }

  useEffect(() => {
    let active = true;
    Promise.all([api.getInstitutions(), api.getRules(), api.getMerchants()])
      .then(([instRes, rulesRes, merchRes]) => {
        if (!active) return;
        setInstInfo(instRes);
        setRules(rulesRes.rules || []);
        setMerchants(merchRes.merchants || []);
        setPlaidForm((prev) => ({
          ...prev,
          plaid_env: instRes.plaid_env || 'production',
          plaid_redirect_uri: instRes.plaid_redirect_uri || '',
          plaid_trial_item_cap: instRes.plaid_trial_item_cap ?? 10,
          sync_hour: instRes.sync_hour ?? 3,
          sync_minute: instRes.sync_minute ?? 17,
          daily_sync_interval_minutes: instRes.daily_sync_interval_minutes ?? 60,
        }));
      })
      .catch((err) => {
        if (active) notify(err.message);
      });
    return () => {
      active = false;
    };
  }, [notify]);

  async function handleSavePlaidConfig(e) {
    e.preventDefault();
    try {
      await api.savePlaidSettings({
        plaid_client_id: plaidForm.plaid_client_id || undefined,
        plaid_secret: plaidForm.plaid_secret || undefined,
        plaid_env: plaidForm.plaid_env,
        plaid_redirect_uri: plaidForm.plaid_redirect_uri,
        plaid_trial_item_cap: Number(plaidForm.plaid_trial_item_cap || 0),
        sync_hour: Number(plaidForm.sync_hour),
        sync_minute: Number(plaidForm.sync_minute),
        daily_sync_interval_minutes: Number(plaidForm.daily_sync_interval_minutes),
      });
      setPlaidForm({ ...plaidForm, plaid_secret: '' });
      setShowPlaidKeys(false);
      notify('Saved Plaid settings');
      await loadSettingsData();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleConnectPlaid(productScope = 'transactions', updateInstitutionId = null) {
    const lockKey = updateInstitutionId != null ? String(updateInstitutionId) : `create:${productScope}`;
    if (reconnectingKey) return;
    setReconnectingKey(lockKey);
    try {
      const tokenRes = await api.createPlaidLinkToken({
        product_scope: productScope,
        institution_id_for_update: updateInstitutionId,
      });

      try {
        sessionStorage.setItem(
          'sol-plaid-oauth-state',
          JSON.stringify({
            linkToken: tokenRes.link_token,
            productScope,
            updateInstitutionId,
            ts: Date.now(),
          })
        );
      } catch {
        // ignore storage restrictions
      }

      await openPlaidLinkModal({
        linkToken: tokenRes.link_token,
        onSuccess: async (publicToken, metadata, info) => {
          try {
            sessionStorage.removeItem('sol-plaid-oauth-state');
          } catch {
            // ignore
          }
          try {
            if (updateInstitutionId) {
              await api.completeReauthSync(updateInstitutionId);
              if (info?.elapsedMs && info.elapsedMs < 1500) {
                notify('Plaid verified this connection is already healthy (no re-login needed) · synced');
              } else {
                notify('Reconnected via Update Mode & synced');
              }
            } else {
              const instName = metadata?.institution?.name || 'Plaid Institution';
              const plaidInstId = metadata?.institution?.institution_id || null;
              const res = await api.exchangePlaidToken({
                public_token: publicToken,
                institution_name: instName,
                plaid_institution_id: plaidInstId,
                product_scope: productScope,
              });
              const takenOver = res?.initial_sync?.accounts_taken_over || 0;
              notify(
                takenOver > 0
                  ? `Connected "${instName}" & automatically linked ${takenOver} existing manual account(s)`
                  : `Connected "${instName}" & ran initial sync`
              );
            }
            await loadSettingsData();
            if (onDataChanged) onDataChanged();
          } catch (err) {
            notify(err.message);
          }
        },
        onExit: (err, metadata) => {
          try {
            sessionStorage.removeItem('sol-plaid-oauth-state');
          } catch {
            // ignore
          }
          if (err) {
            console.error('Plaid Link exited with error:', err, 'link_session_id:', metadata?.link_session_id);
            const msg = err.display_message || err.error_message || err.error_code || 'Plaid Link exited with an error';
            notify(`Plaid Reconnect failed: ${msg}`);
          }
        },
      });
    } catch (err) {
      notify(err.message || 'Could not open Plaid Link');
    } finally {
      setReconnectingKey(null);
    }
  }

  async function handleDisconnectInstitution(inst) {
    const ok = await confirm({
      title: `Disconnect "${inst.name}" from Plaid?`,
      message:
        'Calls Plaid /item/remove to stop monthly Plaid billing for this bank. All of its accounts, transactions, and balance history stay intact in Sol as manual accounts.',
      confirmLabel: 'Disconnect Bank',
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await api.disconnectInstitution(inst.id);
      notify(
        `Disconnected "${res.institution_name}" (${res.converted_accounts} account${res.converted_accounts === 1 ? '' : 's'} kept as manual)`
      );
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSimulatePlaid(action, institutionId = null) {
    setSyncing(true);
    try {
      const res = await api.simulatePlaid({ action, institution_id: institutionId });
      if (res.action === 'linked') {
        notify('Simulated link: added test accounts & sample transactions');
      } else if (res.action === 'synced_followup') {
        notify('Simulated sync: updated pending transaction to posted');
      } else if (res.action === 'trigger_reauth') {
        notify('Simulated expired bank login — check the alert bell in the top bar');
      } else if (res.action === 'resolved_reauth') {
        notify('Resolved via Update Mode (0 trial slots used) & synced');
      }
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setSyncing(false);
    }
  }

  async function handleRunSync(institutionId = null, { resetCursor = false } = {}) {
    setSyncing(true);
    try {
      const isSyncAll = institutionId === null;
      const res = await api.runSync({
        institution_id: institutionId,
        daily_only: isSyncAll,
        force_write: !isSyncAll || resetCursor,
        reset_cursor: resetCursor,
      });
      const results = res?.results || [];
      const syncedCount = results.filter((r) => r.status === 'ok').length;
      const skippedCount = results.filter((r) => r.status === 'skipped_cadence').length;
      const failedResults = results.filter(
        (r) => r.status && r.status !== 'ok' && r.status !== 'skipped' && r.status !== 'skipped_cadence'
      );
      const pendingResolved = results.reduce((sum, r) => sum + Number(r.pending_resolved || 0), 0);
      const stalePruned = results.reduce((sum, r) => sum + Number(r.stale_pending_pruned || 0), 0);
      const pendingParts = [];
      if (pendingResolved > 0) pendingParts.push(`${pendingResolved} pending resolved`);
      if (stalePruned > 0) pendingParts.push(`${stalePruned} vanished hold${stalePruned === 1 ? '' : 's'} removed`);
      const pendingSuffix = pendingParts.length > 0 ? ` · ${pendingParts.join(', ')}` : '';
      if (failedResults.length > 0) {
        const firstErr = failedResults[0];
        const instName =
          firstErr.institution_name ||
          (instInfo?.institutions || []).find((i) => i.id === (firstErr.institution_id ?? institutionId))?.name;
        const errLabel = instName
          ? `${instName}: ${firstErr.error || firstErr.status}`
          : firstErr.error || firstErr.status;
        if (isSyncAll) {
          notify(
            syncedCount > 0
              ? `Synced ${syncedCount} bank${syncedCount === 1 ? '' : 's'}, but ${failedResults.length} failed (${errLabel})`
              : `Sync failed for ${failedResults.length} bank${failedResults.length === 1 ? '' : 's'} (${errLabel})`
          );
        } else {
          notify(`Sync failed: ${errLabel}`);
        }
      } else if (isSyncAll) {
        if (syncedCount === 0 && skippedCount > 0) {
          notify(`Skipped ${skippedCount} non-daily bank${skippedCount === 1 ? '' : 's'} (no daily accounts to sync)`);
        } else if (skippedCount > 0) {
          notify(`Synced ${syncedCount} daily bank${syncedCount === 1 ? '' : 's'} · skipped ${skippedCount} non-daily${pendingSuffix}`);
        } else {
          notify(`Synced ${syncedCount} daily bank${syncedCount === 1 ? '' : 's'} cleanly${pendingSuffix}`);
        }
      } else if (resetCursor) {
        notify(`Reconciled bank cleanly${pendingSuffix}`);
      } else {
        notify(`Sync completed cleanly${pendingSuffix}`);
      }
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      const bankName =
        institutionId !== null
          ? (instInfo?.institutions || []).find((i) => i.id === institutionId)?.name
          : null;
      const msg = err?.message || 'Sync failed';
      notify(bankName && !msg.includes(bankName) ? `${bankName}: ${msg}` : msg);
    } finally {
      setSyncing(false);
    }
  }

  async function handleRefreshLogos() {
    setRefreshingLogos(true);
    try {
      const res = await api.refreshInstitutionLogos(true);
      notify(
        res.updated > 0
          ? `Updated ${res.updated} bank logo${res.updated === 1 ? '' : 's'} from Plaid`
          : 'All bank logos are already up to date'
      );
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setRefreshingLogos(false);
    }
  }

  async function handleCreateAccount(e) {
    e.preventDefault();
    if (!newAcct.name.trim()) return;
    try {
      await api.createAccount({
        ...newAcct,
        sync_day: Number(newAcct.sync_day || 1),
        sync_start_date: newAcct.sync_start_date || null,
        initial_balance: newAcct.initial_balance !== '' ? parseFloat(newAcct.initial_balance) : null,
      });
      setNewAcct({
        name: '',
        institution_name: '',
        mask: '',
        account_type: 'checking',
        tracking_mode: 'transactions',
        sync_cadence: 'manual',
        sync_day: 1,
        sync_start_date: '',
        owner: 'Joint',
        initial_balance: '',
      });
      notify('Added manual account');
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function patchAccount(id, patch) {
    try {
      await api.updateAccount(id, patch);
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  function openAttachModal({ manualAccount = null, plaidAccount = null }) {
    const availableTargets = accounts.filter((a) => !a.is_closed && !a.zillow_zpid);
    const availablePlaid = accounts.filter(
      (a) => !a.is_closed && a.institution_provider === 'plaid' && Boolean(a.external_account_id)
    );
    if (availableTargets.length < 2 || availablePlaid.length === 0) return;

    let chosenTarget = manualAccount;
    let chosenPlaid = plaidAccount;

    if (!chosenPlaid) {
      const otherPlaid = availablePlaid.filter((p) => !chosenTarget || p.id !== chosenTarget.id);
      chosenPlaid =
        otherPlaid.find(
          (p) =>
            chosenTarget &&
            ((p.mask && chosenTarget.mask && p.mask.slice(-4) === chosenTarget.mask.slice(-4)) ||
              p.account_type === chosenTarget.account_type)
        ) || otherPlaid[0];
    }
    if (!chosenPlaid) return;

    if (!chosenTarget) {
      const otherTargets = availableTargets.filter((t) => t.id !== chosenPlaid.id);
      chosenTarget =
        otherTargets.find(
          (t) =>
            t.mask &&
            chosenPlaid.mask &&
            t.mask.slice(-4) === chosenPlaid.mask.slice(-4) &&
            t.account_type === chosenPlaid.account_type
        ) ||
        otherTargets.find((t) => t.account_type === chosenPlaid.account_type) ||
        otherTargets[0];
    }
    if (!chosenTarget || chosenTarget.id === chosenPlaid.id) return;

    const isCrossPlaid =
      chosenTarget.institution_provider === 'plaid' &&
      chosenTarget.institution_id &&
      chosenTarget.institution_id !== chosenPlaid.institution_id;

    setAttachModal({
      manualId: String(chosenTarget.id),
      plaidId: String(chosenPlaid.id),
      sync_start_date: chosenTarget.sync_start_date || '',
      disconnect_old_institution: Boolean(isCrossPlaid && slots.unlimited),
    });
  }

  async function handleConfirmAttachPlaid(e) {
    e.preventDefault();
    if (!attachModal?.manualId || !attachModal?.plaidId) return;
    if (String(attachModal.manualId) === String(attachModal.plaidId)) {
      notify('Choose two different accounts.');
      return;
    }
    setAttaching(true);
    try {
      const res = await api.attachPlaidToManualAccount(Number(attachModal.manualId), {
        plaid_account_id: Number(attachModal.plaidId),
        sync_start_date: attachModal.sync_start_date,
        disconnect_old_institution: Boolean(attachModal.disconnect_old_institution),
      });
      const details = [];
      if (res.tx_moved) details.push(`${res.tx_moved} new`);
      if (res.tx_linked_existing) details.push(`${res.tx_linked_existing} matched existing`);
      if (res.tx_skipped_cutoff) details.push(`${res.tx_skipped_cutoff} skipped before cutoff`);
      const detailText = details.length ? ` (${details.join(', ')})` : '';
      let extraMsg = '';
      if (res.old_institution_disconnected) {
        extraMsg = ` · Disconnected old "${res.old_institution_name}" login`;
      } else if (res.old_institution_disconnect_error) {
        extraMsg = ` · Note: old login not disconnected (${res.old_institution_disconnect_error})`;
      } else if (res.old_institution_remaining_accounts > 0 && attachModal.disconnect_old_institution) {
        extraMsg = ` · Kept "${res.old_institution_name}" (${res.old_institution_remaining_accounts} other account(s) still linked)`;
      }
      notify(`"${res.manual_account_name}" is now synced via ${res.institution_name || 'Plaid'}${detailText}${extraMsg}`);
      setAttachModal(null);
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setAttaching(false);
    }
  }

  async function handleDeleteAccount(acct) {
    const isZillow = Boolean(acct.zillow_zpid);
    const isPlaid = acct.institution_provider === 'plaid' && !isZillow;
    const ok = await confirm({
      title: `Delete "${acct.name}"?`,
      message: isPlaid
        ? `Permanently deletes this account along with its transactions, balance history, and holdings from Sol. Note: If Plaid is still fetching this account from ${acct.institution_name || 'your bank'}, it will come back on the next sync — uncheck it via Reconnect first if you don't want it to return.`
        : isZillow
          ? 'Permanently removes this Zillow property and its value history from Net Worth.'
          : 'Permanently deletes this manual account along with its transactions and balance history.',
      confirmLabel: 'Delete Account',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteAccount(acct.id);
      if (editingAccountId === acct.id) setEditingAccountId(null);
      notify(`Deleted "${acct.name}"`);
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCloseAccount(acct) {
    const ok = await confirm({
      title: `Close "${acct.name}"?`,
      message:
        'Sets balance to $0.00, pauses all Plaid & Zillow syncs, removes it from your Family Financial Guide (Emergency document), and keeps all past transactions in Spending Plan & Reports. You can reopen it anytime.',
      confirmLabel: 'Close Account',
    });
    if (!ok) return;
    try {
      await api.closeAccount(acct.id);
      notify(`Closed "${acct.name}" — balance zeroed, syncs paused, history kept`);
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleReopenAccount(acct) {
    try {
      await api.reopenAccount(acct.id);
      notify(`Reopened "${acct.name}" — sync settings and prior balance restored`);
      await loadSettingsData();
      if (onDataChanged) await onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDeleteRule(rule) {
    const ok = await confirm({
      title: 'Delete Rule?',
      message: `Remove rule matching "${rule.match_merchant_regex || '*'}"? Existing transactions stay as they are.`,
      confirmLabel: 'Delete Rule',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteRule(rule.id);
      notify('Deleted rule');
      await loadSettingsData();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleClearTombstones(acct) {
    const ok = await confirm({
      title: 'Reset Blocked Plaid Transactions?',
      message: `Allow Plaid to re-import ${acct.dismissed_tx_count} previously deleted transaction(s) for "${acct.name}" and reconcile now?`,
      confirmLabel: 'Reset & Re-sync',
      danger: false,
    });
    if (!ok) return;
    try {
      const res = await api.clearAccountTombstones(acct.id);
      const rec = res?.reconciled;
      const extra = rec && rec.status === 'ok'
        ? ` · re-synced (${rec.tx_added || 0} added, ${rec.pending_resolved || 0} pending resolved)`
        : '';
      notify(`Cleared ${res.cleared} blocked Plaid transaction(s) for "${acct.name}"${extra}`);
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSubmitRule(e) {
    e.preventDefault();
    const bounds = amountBoundsFromCondition(ruleForm.amount_op, ruleForm.amount_val, ruleForm.amount_max);
    const payload = {
      priority: Number(ruleForm.priority || 100),
      match_type: ruleForm.match_type || 'contains',
      match_merchant_regex: ruleForm.match_merchant_regex || null,
      exclude_merchant_contains: ruleForm.exclude_merchant_contains || null,
      direction: ruleForm.direction || 'any',
      match_account_id: ruleForm.match_account_id ? Number(ruleForm.match_account_id) : null,
      ...bounds,
      set_merchant: ruleForm.set_merchant || null,
      set_category_id: ruleForm.set_category_id ? Number(ruleForm.set_category_id) : null,
      set_transfer_account_id: ruleForm.set_transfer_account_id ? Number(ruleForm.set_transfer_account_id) : null,
      set_bill_id: ruleForm.set_bill_id ? Number(ruleForm.set_bill_id) : null,
      set_is_bill: ruleForm.set_is_bill || ruleForm.set_bill_id ? 1 : null,
      set_is_transfer: ruleForm.set_is_transfer || ruleForm.set_transfer_account_id ? 1 : null,
      set_exclude_from_budget: ruleForm.set_exclude_from_budget ? 1 : null,
      set_exclude_from_reports: ruleForm.set_exclude_from_reports ? 1 : null,
      set_is_reviewed: ruleForm.set_is_reviewed ? 1 : null,
      apply_now: true,
    };

    try {
      if (editingRuleId) {
        await api.updateRule(editingRuleId, payload);
        notify('Updated rule & applied to matching transactions');
      } else {
        const res = await api.createRule(payload);
        notify(`Rule added · Updated ${res.applied?.updated || 0} transaction(s)`);
      }
      setEditingRuleId(null);
      setShowRuleForm(false);
      setRuleForm({
        priority: 50,
        match_type: 'contains',
        match_merchant_regex: '',
        exclude_merchant_contains: '',
        direction: 'any',
        match_account_id: '',
        amount_op: 'any',
        amount_val: '',
        amount_max: '',
        set_merchant: '',
        set_category_id: '',
        set_transfer_account_id: '',
        set_bill_id: '',
        set_is_bill: false,
        set_is_transfer: false,
        set_exclude_from_budget: false,
        set_exclude_from_reports: false,
        set_is_reviewed: false,
      });
      setRuleTestResult(null);
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  function startEditRule(r) {
    setEditingRuleId(r.id);
    setShowRuleForm(true);
    const amtCond = amountConditionFromBounds(r.min_amount, r.max_amount);
    setRuleForm({
      priority: r.priority ?? 50,
      match_type: r.match_type || 'regex',
      match_merchant_regex: r.match_merchant_regex || '',
      exclude_merchant_contains: r.exclude_merchant_contains || '',
      direction: r.direction || 'any',
      match_account_id: r.match_account_id ? String(r.match_account_id) : '',
      ...amtCond,
      set_merchant: r.set_merchant || '',
      set_category_id: r.set_category_id ? String(r.set_category_id) : '',
      set_transfer_account_id: r.set_transfer_account_id ? String(r.set_transfer_account_id) : '',
      set_bill_id: r.set_bill_id ? String(r.set_bill_id) : '',
      set_is_bill: Boolean(r.set_is_bill),
      set_is_transfer: Boolean(r.set_is_transfer || r.set_transfer_account_id),
      set_exclude_from_budget: Boolean(r.set_exclude_from_budget),
      set_exclude_from_reports: Boolean(r.set_exclude_from_reports),
      set_is_reviewed: Boolean(r.set_is_reviewed),
    });
    api
      .previewRule({
        match_type: r.match_type || 'regex',
        match_merchant_regex: r.match_merchant_regex || null,
        exclude_merchant_contains: r.exclude_merchant_contains || null,
        direction: r.direction || 'any',
        match_account_id: r.match_account_id ? Number(r.match_account_id) : null,
        min_amount: r.min_amount ?? null,
        max_amount: r.max_amount ?? null,
      })
      .then(setRuleTestResult)
      .catch(() => {});
  }

  async function handleSaveMerchantRename(e) {
    e.preventDefault();
    if (!renamingMerchant) return;
    try {
      const res = await api.renameMerchant({
        old_merchant: renamingMerchant.old_merchant,
        new_merchant: renamingMerchant.new_merchant,
        create_rule: renamingMerchant.create_rule,
        default_category_id: renamingMerchant.default_category_id ? Number(renamingMerchant.default_category_id) : null,
      });
      setRenamingMerchant(null);
      notify(`Renamed ${res.updated_transactions} transaction(s)${res.created_rule_id ? ' & created renaming rule' : ''}`);
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleResetAll() {
    const ok = await confirm({
      title: 'Reset All Data?',
      message: 'This clears all accounts, transactions, recurring bills, rules, and budgets back to a blank slate.',
      confirmLabel: 'Reset Everything',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.resetData();
      notify('Database reset to fresh default categories');
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    }
  }

  const restoreInputRef = useRef(null);
  const [restoringLocal, setRestoringLocal] = useState(false);

  async function handleRestoreLocalFile(e) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    const ok = await confirm({
      title: 'Restore Backup File?',
      message: `Replace your current Sol database with "${file.name}"?\n\nA local safety copy (budget.db.pre-restore) is saved automatically first.`,
      confirmLabel: 'Restore Backup',
      danger: true,
    });
    if (!ok) return;

    setRestoringLocal(true);
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await api.restoreLocalBackup(fd);
      const txCount = res.counts?.transactions ?? 0;
      const acctCount = res.counts?.accounts ?? 0;
      notify(`Restored backup (${acctCount} accounts, ${txCount} transactions)`);
      await loadSettingsData();
      if (onDataChanged) onDataChanged();
    } catch (err) {
      notify(err.message);
    } finally {
      setRestoringLocal(false);
    }
  }

  const groups = categoriesTree?.groups || [];
  const slots = instInfo?.plaid_trial_slots || { used_items: 0, trial_cap: 10, remaining_slots: 10 };
  const plaidInstitutions = (instInfo?.institutions || []).filter((i) => i.provider === 'plaid');
  const hasSimInst = plaidInstitutions.some((i) => String(i.external_item_id || '').startsWith('sim_'));
  const plaidAccounts = accounts.filter(
    (a) => !a.is_closed && a.institution_provider === 'plaid' && Boolean(a.external_account_id)
  );
  const manualAccounts = accounts.filter(
    (a) => !a.is_closed && a.institution_provider !== 'plaid' && !a.external_account_id && !a.zillow_zpid
  );
  const takeoverTargetAccounts = accounts.filter((a) => !a.is_closed && !a.zillow_zpid);
  const selectedAttachManual = attachModal
    ? takeoverTargetAccounts.find((a) => String(a.id) === String(attachModal.manualId))
    : null;
  const selectedAttachPlaid = attachModal
    ? plaidAccounts.find((a) => String(a.id) === String(attachModal.plaidId))
    : null;
  const showDisconnectOldOption = Boolean(
    selectedAttachManual &&
      selectedAttachPlaid &&
      selectedAttachManual.institution_provider === 'plaid' &&
      selectedAttachManual.institution_id &&
      selectedAttachManual.institution_id !== selectedAttachPlaid.institution_id &&
      (slots.unlimited || String(selectedAttachManual.external_account_id || '').startsWith('sim_'))
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      {/* Settings Sub-Navigation */}
      <div className="pill-rail">
        <button type="button" className={`filter-pill ${subTab === 'categories' ? 'active' : ''}`} onClick={() => setSubTab('categories')}>
          Categories ({(categoriesTree?.categories || []).length})
        </button>
        <button type="button" className={`filter-pill ${subTab === 'plaid' ? 'active' : ''}`} onClick={() => setSubTab('plaid')}>
          Accounts &amp; Sync ({accounts.length})
        </button>
        <button type="button" className={`filter-pill ${subTab === 'rules' ? 'active' : ''}`} onClick={() => setSubTab('rules')}>
          Rules ({rules.length})
        </button>
        <button type="button" className={`filter-pill ${subTab === 'merchants' ? 'active' : ''}`} onClick={() => setSubTab('merchants')}>
          Merchants ({merchants.length})
        </button>
        <button type="button" className={`filter-pill ${subTab === 'backups' ? 'active' : ''}`} onClick={() => setSubTab('backups')}>
          Exports &amp; Backups
        </button>
        <button type="button" className={`filter-pill ${subTab === 'mcp' ? 'active' : ''}`} onClick={() => setSubTab('mcp')}>
          AI &amp; MCP
        </button>
      </div>

      {/* SUBTAB 0: DEDICATED CATEGORIES & SPENDING PLAN VISIBILITY PAGE */}
      {subTab === 'categories' && (
        <CategoriesManagerPanel
          categoriesTree={categoriesTree}
          onDataChanged={onDataChanged}
          notify={notify}
        />
      )}

      {/* SUBTAB 1: BANK SYNC (PLAID), ZILLOW PROPERTIES & ACCOUNTS */}
      {subTab === 'plaid' && (
        <>
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Bank Sync (Plaid)</h2>
                <p className="panel-subtitle">
                  Syncs transactions and balances automatically on your schedule. Paid per-call Plaid endpoints are disabled to prevent surprise fees.
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowPlaidKeys((v) => !v)}>
                  {showPlaidKeys ? 'Close' : 'API Keys & Schedule'}
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={!instInfo?.plaid_configured}
                  onClick={() => handleConnectPlaid('transactions')}
                >
                  + Add Bank
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!instInfo?.plaid_configured}
                  title="Connect a brokerage, 401(k), or invested HSA via Plaid Investments Holdings"
                  onClick={() => handleConnectPlaid('investments')}
                >
                  + Add Investment
                </button>
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  disabled={syncing || plaidInstitutions.length === 0}
                  title="Syncs daily accounts only (skips monthly & manual accounts to avoid 2FA prompts)"
                  onClick={() => handleRunSync(null)}
                >
                  {syncing ? 'Syncing…' : 'Sync Daily Now'}
                </button>
                {instInfo?.plaid_configured && (
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    disabled={refreshingLogos}
                    title="Fetch official bank icons from Plaid ($0 metadata lookup)"
                    onClick={handleRefreshLogos}
                  >
                    {refreshingLogos ? 'Refreshing…' : 'Refresh Logos'}
                  </button>
                )}
              </div>
            </div>

            {showPlaidKeys && (
              <form onSubmit={handleSavePlaidConfig} style={{ padding: 18, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)' }}>
                <div className="form-grid">
                  <div className="field">
                    <label>Plaid Client ID</label>
                    <input
                      className="input mono"
                      placeholder={instInfo?.plaid_client_id_masked || 'Enter client_id'}
                      value={plaidForm.plaid_client_id}
                      onChange={(e) => setPlaidForm({ ...plaidForm, plaid_client_id: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>Plaid Secret (stored encrypted)</label>
                    <input
                      type="password"
                      className="input mono"
                      placeholder={instInfo?.plaid_configured ? '•••••••••••• (leave blank to keep)' : 'Enter secret'}
                      value={plaidForm.plaid_secret}
                      onChange={(e) => setPlaidForm({ ...plaidForm, plaid_secret: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>Environment</label>
                    <select
                      className="select"
                      value={plaidForm.plaid_env}
                      onChange={(e) => setPlaidForm({ ...plaidForm, plaid_env: e.target.value })}
                    >
                      <option value="production">Production (Pay-As-You-Go / Trial)</option>
                      <option value="sandbox">Sandbox (Testing)</option>
                    </select>
                  </div>
                  <div className="field">
                    <label>Plaid Plan</label>
                    <select
                      className="select"
                      value={Number(plaidForm.plaid_trial_item_cap) === 0 ? '0' : '10'}
                      onChange={(e) => setPlaidForm({ ...plaidForm, plaid_trial_item_cap: Number(e.target.value) })}
                    >
                      <option value="0">Production (Unlimited Items · Disconnect Enabled)</option>
                      <option value="10">Trial Plan (10-Item Lifetime Cap)</option>
                    </select>
                  </div>
                  <div className="field">
                    <label>OAuth Redirect URI (HTTPS, optional)</label>
                    <input
                      type="url"
                      className="input mono"
                      placeholder="https://budget.yourdomain.com/"
                      value={plaidForm.plaid_redirect_uri}
                      onChange={(e) => setPlaidForm({ ...plaidForm, plaid_redirect_uri: e.target.value })}
                    />
                    <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                      For mobile/PWA OAuth banks (Chase, BofA, Capital One), add this exact URL under Plaid Dashboard → API → Allowed redirect URIs.
                    </span>
                  </div>
                  <div className="field">
                    <label>Nightly Sync Time (24h HH:MM)</label>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <input
                        type="number"
                        min="0"
                        max="23"
                        className="input num"
                        value={plaidForm.sync_hour}
                        onChange={(e) => setPlaidForm({ ...plaidForm, sync_hour: e.target.value })}
                      />
                      <input
                        type="number"
                        min="0"
                        max="59"
                        className="input num"
                        value={plaidForm.sync_minute}
                        onChange={(e) => setPlaidForm({ ...plaidForm, sync_minute: e.target.value })}
                      />
                    </div>
                  </div>
                  <div className="field">
                    <label>Daily Bank Sync Interval</label>
                    <select
                      className="select"
                      value={String(plaidForm.daily_sync_interval_minutes ?? 60)}
                      onChange={(e) => setPlaidForm({ ...plaidForm, daily_sync_interval_minutes: Number(e.target.value) })}
                    >
                      <option value="60">Every 60 minutes</option>
                      <option value="30">Every 30 minutes</option>
                      <option value="120">Every 2 hours</option>
                      <option value="240">Every 4 hours</option>
                      <option value="0">Nightly only</option>
                    </select>
                  </div>
                </div>
                <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                  <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowPlaidKeys(false)}>Cancel</button>
                  <button type="submit" className="btn btn-primary btn-sm">Save Settings</button>
                </div>
              </form>
            )}

            <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              {/* Plaid Connection Status & Optional Test Simulator */}
              <div style={{ padding: 14, borderRadius: 14, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <div>
                  <div style={{ fontWeight: 700 }}>
                    {slots.unlimited ? (
                      <>Plaid Connections: <span className="num">{slots.used_items}</span> linked · Production (Unlimited)</>
                    ) : (
                      <>Plaid Connections: <span className="num">{slots.used_items} / {slots.trial_cap}</span> trial slots used ({slots.remaining_slots} remaining)</>
                    )}
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 2 }}>
                    Environment: <strong className="mono">{instInfo?.plaid_env || 'production'}</strong> · API Keys: <strong>{instInfo?.plaid_configured ? 'Saved ✓' : 'Not set'}</strong>{instInfo?.plaid_redirect_uri ? ' · OAuth Redirect: Saved ✓' : ''} · Nightly sync: <strong className="mono">{String(instInfo?.sync_hour ?? 3).padStart(2, '0')}:{String(instInfo?.sync_minute ?? 17).padStart(2, '0')}</strong> · Daily sync: <strong>{formatDailyIntervalLabel(instInfo?.daily_sync_interval_minutes ?? 60)}</strong>
                  </div>
                </div>

                {(!instInfo?.plaid_configured || hasSimInst) && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      disabled={syncing}
                      onClick={() => handleSimulatePlaid('link_and_sync')}
                      title="Test bank sync locally without calling Plaid"
                    >
                      Run Test Simulator
                    </button>
                    {hasSimInst && (
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm"
                        onClick={() => handleSimulatePlaid('trigger_reauth')}
                      >
                        Test Reconnect Alert
                      </button>
                    )}
                  </div>
                )}
              </div>

              {plaidInstitutions.length > 0 && (
                <div className="institution-list">
                  {plaidInstitutions.map((inst) => {
                    const isSim = String(inst.external_item_id || '').startsWith('sim_');
                    const health = computePlaidItemHealth(inst);
                    const syncedPretty = formatSyncTimestamp(inst.last_synced_at);
                    const bankUpdatedPretty = inst.plaid_last_update_at
                      ? formatSyncTimestamp(inst.plaid_last_update_at)
                      : null;
                    const lastFailedPretty = inst.plaid_last_failed_at
                      ? formatSyncTimestamp(inst.plaid_last_failed_at)
                      : null;
                    const lastSuccessMs = inst.plaid_last_update_at ? new Date(inst.plaid_last_update_at).getTime() : NaN;
                    const lastFailMs = inst.plaid_last_failed_at ? new Date(inst.plaid_last_failed_at).getTime() : NaN;
                    const failIsNewer = !Number.isNaN(lastFailMs) && (Number.isNaN(lastSuccessMs) || lastFailMs > lastSuccessMs);
                    const consentBadge = getConsentBadge(inst.consent_expiration_time);
                    const isOpeningLink = reconnectingKey === String(inst.id);
                    const badgeStyle =
                      health.state === 'failing'
                        ? { background: 'rgba(217, 119, 6, 0.14)', color: '#d97706' }
                        : undefined;
                    const badgeClass =
                      health.state === 'healthy'
                        ? 'badge-income'
                        : health.state === 'action_required'
                          ? 'badge-danger'
                          : 'badge-neutral';
                    return (
                      <div key={inst.id} className="institution-row">
                        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flex: '1 1 220px', minWidth: 0 }}>
                          <AccountIcon institution={inst} size={36} />
                          <div style={{ minWidth: 0, flex: 1 }}>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                              <span style={{ fontWeight: 700, fontSize: 14.5 }}>{inst.name}</span>
                              <span className={`badge ${badgeClass}`} style={badgeStyle}>
                                {health.label}
                              </span>
                              {consentBadge && (
                                <span
                                  className={`badge ${consentBadge.urgent ? 'badge-danger' : 'badge-neutral'}`}
                                  style={
                                    consentBadge.urgent
                                      ? { background: 'rgba(217, 119, 6, 0.14)', color: '#d97706' }
                                      : undefined
                                  }
                                >
                                  {consentBadge.label}
                                </span>
                              )}
                            </div>
                            <div style={{ fontSize: 12, color: 'var(--ink-secondary)', marginTop: 3 }}>
                              {inst.product_scope === 'investments' ? 'Brokerage' : 'Bank / Card'} · Sol synced:{' '}
                              <span className="mono" style={{ fontSize: 11.5 }}>{syncedPretty}</span>
                              {bankUpdatedPretty && (
                                <>
                                  {' '}· Bank updated:{' '}
                                  <span className="mono" style={{ fontSize: 11.5 }}>{bankUpdatedPretty}</span>
                                </>
                              )}
                              {health.state === 'failing' && failIsNewer && lastFailedPretty && (
                                <span style={{ color: '#d97706', fontWeight: 600 }}>
                                  {' '}· Last failed: <span className="mono" style={{ fontSize: 11.5 }}>{lastFailedPretty}</span>
                                </span>
                              )}
                              {health.state === 'failing' && !failIsNewer && (
                                <span style={{ color: '#d97706', fontWeight: 600 }}> · Stale (&gt;48h)</span>
                              )}
                              {health.state === 'action_required' && (inst.last_error_code || health.reason) && (
                                <span style={{ color: 'var(--accent-danger)', fontWeight: 600 }}>
                                  {' '}· {inst.last_error_code ? `Error: ${inst.last_error_code}` : health.reason}
                                </span>
                              )}
                            </div>
                          </div>
                        </div>
                        <div style={{ display: 'flex', gap: 6, flexShrink: 0, flexWrap: 'wrap' }}>
                          <button
                            type="button"
                            className={`btn btn-sm ${health.state === 'action_required' ? 'btn-danger' : ''}`}
                            disabled={Boolean(reconnectingKey)}
                            title="Re-authenticate via Plaid Update Mode"
                            onClick={() =>
                              isSim
                                ? handleSimulatePlaid('resolve_reauth', inst.id)
                                : handleConnectPlaid(inst.product_scope, inst.id)
                            }
                          >
                            {isOpeningLink ? 'Opening...' : 'Reconnect'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-subtle btn-sm"
                            disabled={syncing}
                            onClick={() => handleRunSync(inst.id)}
                          >
                            Sync
                          </button>
                          {(inst.product_scope || 'transactions') === 'transactions' && (
                            <button
                              type="button"
                              className="btn btn-subtle btn-sm"
                              disabled={syncing}
                              title="Replay free Plaid /transactions/sync cursor ($0) to resolve stuck Pending or unblocked transactions"
                              onClick={() => handleRunSync(inst.id, { resetCursor: true })}
                            >
                              Reconcile
                            </button>
                          )}
                          {(slots.unlimited || isSim) && (
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              title="Call Plaid /item/remove to stop monthly billing and keep accounts as manual"
                              onClick={() => handleDisconnectInstitution(inst)}
                            >
                              Disconnect
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>

          <ZillowPropertiesCard
            accounts={accounts}
            onDataChanged={async () => {
              await loadSettingsData();
              if (onDataChanged) await onDataChanged();
            }}
            notify={notify}
          />

          {/* Accounts List */}
          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Accounts</h2>
                <p className="panel-subtitle">
                  Connected accounts are grouped alphabetically by institution, with manual accounts below.
                </p>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setShowCsvAccountSetup(true)}
                >
                  Create from CSV…
                </button>
                <button
                  type="button"
                  className={`btn btn-sm ${showAddAcct ? 'btn-subtle' : 'btn-primary'}`}
                  onClick={() => setShowAddAcct((v) => !v)}
                >
                  {showAddAcct ? 'Close' : '+ Add Manual Account'}
                </button>
              </div>
            </div>

            {showAddAcct && (
              <form
                onSubmit={async (e) => {
                  await handleCreateAccount(e);
                  setShowAddAcct(false);
                }}
                style={{ padding: 18, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)' }}
              >
                <div className="form-grid">
                  <div className="field">
                    <label>Account Name</label>
                    <input
                      className="input"
                      placeholder="e.g. Chase Checking, Vanguard 401k"
                      value={newAcct.name}
                      onChange={(e) => setNewAcct({ ...newAcct, name: e.target.value })}
                      required
                    />
                  </div>
                  <div className="field">
                    <label>Bank / Provider</label>
                    <input
                      className="input"
                      placeholder="e.g. Chase, Vanguard"
                      value={newAcct.institution_name}
                      onChange={(e) => setNewAcct({ ...newAcct, institution_name: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>Last 4 Digits (Optional)</label>
                    <input
                      className="input mono"
                      maxLength={4}
                      placeholder="4821"
                      title="Matches automatically when you connect Plaid later"
                      value={newAcct.mask}
                      onChange={(e) => setNewAcct({ ...newAcct, mask: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>Account Type</label>
                    <select
                      className="select"
                      value={newAcct.account_type}
                      onChange={(e) => setNewAcct({ ...newAcct, account_type: e.target.value })}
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
                    <label>Tracking</label>
                    <select
                      className="select"
                      value={newAcct.tracking_mode}
                      onChange={(e) => setNewAcct({ ...newAcct, tracking_mode: e.target.value })}
                    >
                      <option value="transactions">Transactions + Balance</option>
                      <option value="balance_only">Balance Only</option>
                    </select>
                  </div>
                  <div className="field">
                    <label>Starting Balance ($)</label>
                    <input
                      type="number"
                      step="0.01"
                      className="input num"
                      placeholder="-850 or 5000"
                      value={newAcct.initial_balance}
                      onChange={(e) => setNewAcct({ ...newAcct, initial_balance: e.target.value })}
                    />
                  </div>
                  {newAcct.tracking_mode !== 'balance_only' && (
                    <div className="field">
                      <label>Ignore Plaid Before (Optional)</label>
                      <input
                        type="date"
                        className="input mono"
                        title="If you import CSV history and link Plaid later, Plaid will skip transactions before this date"
                        value={newAcct.sync_start_date}
                        onChange={(e) => setNewAcct({ ...newAcct, sync_start_date: e.target.value })}
                      />
                    </div>
                  )}
                </div>
                <div style={{ marginTop: 12, display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                  <button type="button" className="btn btn-subtle btn-sm" onClick={() => setShowAddAcct(false)}>Cancel</button>
                  <button type="submit" className="btn btn-primary btn-sm">Add Account</button>
                </div>
              </form>
            )}

            <div className="account-card-list">
              {accounts.length === 0 ? (
                <div className="panel-body" style={{ textAlign: 'center', color: 'var(--ink-muted)', padding: 28 }}>
                  No accounts yet. Link a bank via Plaid above, add a Zillow property, or create a manual account.
                </div>
              ) : (
                (() => {
                  const openConnected = [];
                  const openManual = [];
                  const closedAll = [];

                  accounts.forEach((a) => {
                    if (a.is_closed) {
                      closedAll.push(a);
                    } else if (a.zillow_zpid || a.institution_provider === 'plaid') {
                      openConnected.push(a);
                    } else {
                      openManual.push(a);
                    }
                  });

                  const byInst = new Map();
                  openConnected.forEach((a) => {
                    const instLabel = a.zillow_zpid
                      ? 'Zillow'
                      : (a.institution_name || 'Connected Bank').trim();
                    if (!byInst.has(instLabel)) byInst.set(instLabel, []);
                    byInst.get(instLabel).push(a);
                  });

                  const sections = [];
                  Array.from(byInst.keys())
                    .sort((x, y) => x.localeCompare(y, undefined, { sensitivity: 'base' }))
                    .forEach((instLabel) => {
                      const list = byInst.get(instLabel).sort((x, y) =>
                        (x.name || '').localeCompare(y.name || '', undefined, { sensitivity: 'base' })
                      );
                      sections.push({ key: `inst-${instLabel}`, title: instLabel, items: list });
                    });

                  if (openManual.length > 0) {
                    openManual.sort((x, y) => {
                      const ix = (x.institution_name || 'zzz').trim();
                      const iy = (y.institution_name || 'zzz').trim();
                      const cmp = ix.localeCompare(iy, undefined, { sensitivity: 'base' });
                      return cmp !== 0
                        ? cmp
                        : (x.name || '').localeCompare(y.name || '', undefined, { sensitivity: 'base' });
                    });
                    sections.push({ key: 'manual-accounts', title: 'Manual Accounts', items: openManual });
                  }

                  if (closedAll.length > 0) {
                    closedAll.sort((x, y) =>
                      (x.name || '').localeCompare(y.name || '', undefined, { sensitivity: 'base' })
                    );
                    sections.push({ key: 'closed-accounts', title: 'Closed Accounts', items: closedAll });
                  }

                  const typeLabelMap = {
                    checking: 'Checking',
                    savings: 'Savings',
                    credit: 'Credit Card',
                    investment: 'Investment',
                    loan: 'Loan / Mortgage',
                    asset: 'Real Estate / Asset',
                  };

                  return sections.map((sec) => (
                    <div key={sec.key}>
                      <div className="date-group-header">
                        <span>{sec.title}</span>
                        <span className="num">{sec.items.length}</span>
                      </div>
                      {sec.items.map((a) => {
                        const isClosed = Boolean(a.is_closed);
                        const isZillow = Boolean(a.zillow_zpid);
                        const isPlaid = a.institution_provider === 'plaid' && !isZillow;
                        const isManual = !isPlaid && !isZillow;
                        const isEditing = editingAccountId === a.id;
                        const showCutoffField =
                          !isZillow && (a.tracking_mode !== 'balance_only' || Boolean(a.sync_start_date));

                        const typeLabel = typeLabelMap[a.account_type] || a.account_type || 'Account';
                        const cadenceLabel = isZillow
                          ? a.sync_cadence === 'manual'
                            ? 'Manual'
                            : a.sync_cadence === 'monthly'
                              ? `Monthly (Day ${a.sync_day || 1})`
                              : 'Weekly'
                          : isPlaid
                            ? a.sync_cadence === 'daily'
                              ? 'Daily sync'
                              : a.sync_cadence === 'monthly'
                                ? `Monthly (Day ${a.sync_day || 1})`
                                : 'Sync paused'
                            : 'Manual';
                        const metaParts = [
                          isZillow
                            ? `ZPID ${a.zillow_zpid}`
                            : isManual
                              ? `${a.institution_name || 'No bank set'}${a.mask ? ` ··${a.mask}` : ''}`
                              : a.mask
                                ? `··${a.mask}`
                                : null,
                          typeLabel,
                          !isClosed ? cadenceLabel : null,
                        ].filter(Boolean);

                        return (
                          <div
                            key={a.id}
                            className="account-card-row"
                            style={{ opacity: isClosed ? 0.65 : a.is_hidden ? 0.55 : 1 }}
                          >
                            <div className="account-card-header">
                              <AccountIcon account={a} size={36} />
                              <div className="account-card-identity">
                                <div className="account-card-title-row">
                                  <span className="account-card-name" title={a.name}>
                                    {a.name}
                                  </span>
                                  <span className="num account-card-balance">
                                    {a.current_balance !== null && a.current_balance !== undefined
                                      ? formatMoney(a.current_balance)
                                      : '—'}
                                  </span>
                                </div>

                                <div className="account-card-meta">
                                  <span
                                    className={`badge ${isClosed ? 'badge-neutral' : isPlaid ? 'badge-income' : 'badge-neutral'}`}
                                    style={{ fontSize: 10.5, padding: '1px 7px', lineHeight: 1.4 }}
                                  >
                                    {isPlaid ? 'Plaid' : isZillow ? 'Zillow' : 'Manual'}
                                  </span>
                                  {isClosed && (
                                    <span
                                      className="badge badge-danger"
                                      style={{ fontSize: 10.5, padding: '1px 7px', lineHeight: 1.4 }}
                                    >
                                      Closed{a.closed_at ? ` · ${a.closed_at}` : ''}
                                    </span>
                                  )}
                                  {Boolean(a.is_hidden) && !isClosed && (
                                    <span
                                      className="badge badge-neutral"
                                      style={{ fontSize: 10.5, padding: '1px 7px', lineHeight: 1.4 }}
                                    >
                                      Hidden
                                    </span>
                                  )}
                                  <span>{metaParts.join(' · ')}</span>
                                </div>
                                {!isClosed && a.account_type === 'credit' && Number(a.credit_limit) > 0 && (() => {
                                  const limit = Number(a.credit_limit);
                                  const used = Number(a.credit_used ?? Math.max(0, -Number(a.current_balance || 0)));
                                  const pct = a.utilization_pct !== null && a.utilization_pct !== undefined
                                    ? Number(a.utilization_pct)
                                    : Math.round((used / limit) * 1000) / 10;
                                  const barColor =
                                    pct >= 70
                                      ? 'var(--accent-danger)'
                                      : pct >= 30
                                        ? '#d97706'
                                        : 'var(--accent-income)';
                                  const hasAvail = a.available_balance !== null && a.available_balance !== undefined;
                                  return (
                                    <div style={{ marginTop: 6 }}>
                                      <div
                                        style={{
                                          height: 4,
                                          width: '100%',
                                          maxWidth: 220,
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
                                      <div className="num" style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 3 }}>
                                        {Math.round(pct)}% used · {formatMoney(limit, { decimals: 0 })} limit
                                        {hasAvail ? ` · ${formatMoney(a.available_balance, { decimals: 0 })} avail` : ''}
                                      </div>
                                    </div>
                                  );
                                })()}
                              </div>
                            </div>

                            {isClosed ? (
                              <>
                                <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                                  Closed{a.closed_at ? ` on ${a.closed_at}` : ''}. Balance zeroed, syncs paused, and omitted from your Emergency Guide; past transactions stay in Reports &amp; Spending Plan.
                                </div>
                                <div className="account-card-actions">
                                  <div className="account-card-actions-group">
                                    <button
                                      type="button"
                                      className="btn btn-primary btn-sm"
                                      title="Reopen this account, restore prior balance & sync schedule, and include it in your Emergency Guide again"
                                      onClick={() => handleReopenAccount(a)}
                                    >
                                      Reopen
                                    </button>
                                  </div>
                                  <div className="account-card-actions-group">
                                    <button
                                      type="button"
                                      className="btn btn-danger btn-sm"
                                      title="Permanently delete this account from Sol"
                                      onClick={() => handleDeleteAccount(a)}
                                    >
                                      Delete
                                    </button>
                                  </div>
                                </div>
                              </>
                            ) : (
                              <>
                                <div className="account-card-actions">
                                  <div className="account-card-actions-group">
                                    <button
                                      type="button"
                                      className={`btn btn-sm ${isEditing ? 'btn-primary' : 'btn-subtle'}`}
                                      aria-expanded={isEditing}
                                      onClick={() => setEditingAccountId(isEditing ? null : a.id)}
                                    >
                                      {isEditing ? 'Done' : 'Edit'}
                                    </button>
                                    {isManual && plaidAccounts.length > 0 && (
                                      <button
                                        type="button"
                                        className="btn btn-sm"
                                        title="Attach a connected Plaid account to take over this manual account while preserving your imports and cutoff date"
                                        onClick={() => openAttachModal({ manualAccount: a })}
                                      >
                                        Attach Plaid…
                                      </button>
                                    )}
                                    {isPlaid && takeoverTargetAccounts.some((x) => x.id !== a.id) && (
                                      <button
                                        type="button"
                                        className="btn btn-subtle btn-sm"
                                        title="Move this Plaid connection onto an existing manual or Plaid account to preserve its history"
                                        onClick={() => openAttachModal({ plaidAccount: a })}
                                      >
                                        Take Over Account…
                                      </button>
                                    )}
                                  </div>

                                  <div className="account-card-actions-group">
                                    <button
                                      type="button"
                                      className="btn btn-subtle btn-sm"
                                      title="Zero balance, pause all syncs, remove from Emergency Guide, and keep past transactions in Reports & Spending Plan"
                                      onClick={() => handleCloseAccount(a)}
                                    >
                                      Close
                                    </button>
                                    <button
                                      type="button"
                                      className="btn btn-subtle btn-sm"
                                      title="Hide from Home, Spending Plan, and Reports"
                                      onClick={() => patchAccount(a.id, { is_hidden: a.is_hidden ? 0 : 1 })}
                                    >
                                      {a.is_hidden ? 'Unhide' : 'Hide'}
                                    </button>
                                    <button
                                      type="button"
                                      className="btn btn-danger btn-sm"
                                      title="Permanently delete this account from Sol"
                                      onClick={() => handleDeleteAccount(a)}
                                    >
                                      Delete
                                    </button>
                                  </div>
                                </div>

                                {isEditing && (
                                  <div className="account-card-editor">
                                    <div className="field">
                                      <label>Account Name</label>
                                      <input
                                        key={`an-${a.id}-${a.name}`}
                                        className="input"
                                        defaultValue={a.name}
                                        onBlur={(e) => {
                                          if (e.target.value.trim() && e.target.value !== a.name) {
                                            patchAccount(a.id, { name: e.target.value.trim() });
                                          }
                                        }}
                                      />
                                    </div>

                                    <div className="account-card-controls">
                                      <div className="field">
                                        <label>Account Type</label>
                                        <select
                                          className="select"
                                          value={a.account_type || 'checking'}
                                          onChange={(e) => patchAccount(a.id, { account_type: e.target.value })}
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
                                        <label>Display Group (Home)</label>
                                        <select
                                          className="select"
                                          value={a.display_group || ''}
                                          onChange={(e) => patchAccount(a.id, { display_group: e.target.value })}
                                        >
                                          <option value="">Auto (by Account Type)</option>
                                          <option value="Cash & Banking">Cash &amp; Banking</option>
                                          <option value="Credit Cards">Credit Cards</option>
                                          <option value="Investments & Retirement">Investments &amp; Retirement</option>
                                          <option value="Real Estate & Assets">Real Estate &amp; Assets</option>
                                          <option value="Loans & Mortgages">Loans &amp; Mortgages</option>
                                          <option value="Other Accounts">Other Accounts</option>
                                        </select>
                                      </div>

                                      {isManual && (
                                        <div className="field">
                                          <label>Bank / Provider</label>
                                          <input
                                            key={`inst-${a.id}-${a.institution_name || ''}`}
                                            className="input"
                                            placeholder="e.g. Vanguard, Chase"
                                            defaultValue={a.institution_name || ''}
                                            onBlur={(e) => {
                                              const nextVal = e.target.value.trim();
                                              if (nextVal !== (a.institution_name || '')) {
                                                patchAccount(a.id, { institution_name: nextVal });
                                              }
                                            }}
                                          />
                                        </div>
                                      )}

                                      {!isZillow && (
                                        <div className="field">
                                          <label>Tracking</label>
                                          <select
                                            className="select"
                                            value={a.tracking_mode}
                                            onChange={(e) => patchAccount(a.id, { tracking_mode: e.target.value })}
                                          >
                                            <option value="transactions">Transactions + Balance</option>
                                            <option value="balance_only">Balance Only</option>
                                          </select>
                                        </div>
                                      )}

                                      {isPlaid && (
                                        <div className="field">
                                          <label>Plaid Sync</label>
                                          <select
                                            className="select"
                                            value={a.sync_cadence}
                                            onChange={(e) => patchAccount(a.id, { sync_cadence: e.target.value })}
                                          >
                                            <option value="daily">Daily</option>
                                            <option value="monthly">Monthly</option>
                                            <option value="manual">Paused</option>
                                          </select>
                                        </div>
                                      )}

                                      {isZillow && (
                                        <div className="field">
                                          <label>Zillow Refresh</label>
                                          <select
                                            className="select"
                                            value={a.sync_cadence === 'manual' ? 'manual' : a.sync_cadence === 'monthly' ? 'monthly' : 'weekly'}
                                            onChange={(e) => patchAccount(a.id, { sync_cadence: e.target.value })}
                                          >
                                            <option value="weekly">Weekly</option>
                                            <option value="monthly">Monthly</option>
                                            <option value="manual">Manual only</option>
                                          </select>
                                        </div>
                                      )}

                                      {showCutoffField && (
                                        <div className="field">
                                          <label>{isManual ? 'Ignore Plaid Before (When Linked)' : 'Ignore Plaid Before'}</label>
                                          <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                                            <input
                                              key={`cut-${a.id}-${a.sync_start_date || ''}`}
                                              type="date"
                                              className="input mono"
                                              style={{ flex: 1, fontSize: 13 }}
                                              defaultValue={a.sync_start_date || ''}
                                              title="Plaid skips transactions dated before this cutoff so imported history is never overwritten"
                                              onChange={(e) => patchAccount(a.id, { sync_start_date: e.target.value })}
                                            />
                                            {a.sync_start_date && (
                                              <button
                                                type="button"
                                                className="btn btn-subtle btn-sm"
                                                style={{ padding: '5px 8px', minHeight: 38 }}
                                                title="Clear cutoff date"
                                                aria-label="Clear cutoff date"
                                                onClick={() => patchAccount(a.id, { sync_start_date: '' })}
                                              >
                                                ✕
                                              </button>
                                            )}
                                          </div>
                                        </div>
                                      )}

                                      {(isPlaid || isZillow) && a.sync_cadence === 'monthly' && (
                                        <div className="field">
                                          <label>{isZillow ? 'Refresh Day (1–28)' : 'Monthly Sync Day'}</label>
                                          <input
                                            type="number"
                                            min="1"
                                            max="28"
                                            className="input num"
                                            defaultValue={a.sync_day || 1}
                                            onBlur={(e) => patchAccount(a.id, { sync_day: Number(e.target.value || 1) })}
                                          />
                                        </div>
                                      )}
                                    </div>

                                    {isZillow && (
                                      <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                                        Home Zestimate updates automatically from <strong>Zillow Properties</strong> above (balance only).
                                      </div>
                                    )}

                                    {isPlaid && a.dismissed_tx_count > 0 && (
                                      <div className="account-editor-footer">
                                        <button
                                          type="button"
                                          className="btn btn-subtle btn-sm"
                                          title="Deleted Plaid transactions remembered so sync won't recreate them. Tap to clear."
                                          onClick={() => handleClearTombstones(a)}
                                        >
                                          {a.dismissed_tx_count} blocked · Reset
                                        </button>
                                      </div>
                                    )}
                                  </div>
                                )}
                              </>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  ));
                })()
              )}
            </div>
          </section>
        </>
      )}

      {/* SUBTAB 2: ORDERED RULES & SMART AUTO-CATEGORIZER */}
      {subTab === 'rules' && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Rules</h2>
              <p className="panel-subtitle">
                Automatically rename merchants, assign categories, or link recurring bills as transactions arrive (lowest priority number runs first).
              </p>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                className={`btn btn-sm ${showRuleForm ? 'btn-subtle' : 'btn-primary'}`}
                onClick={() => {
                  if (showRuleForm) setEditingRuleId(null);
                  setShowRuleForm((v) => !v);
                }}
              >
                {showRuleForm ? 'Close' : '+ New Rule'}
              </button>
              {rules.some((r) => r.set_bill_id) && (
                <button
                  type="button"
                  className="btn btn-subtle btn-sm"
                  title="Move rule bounds onto Recurring bills and delete redundant bill rules"
                  onClick={async () => {
                    try {
                      const res = await api.consolidateBillRules();
                      notify(
                        `Merged ${res.consolidated || 0} bill rule(s) into Recurring (${(res.deleted_rule_ids || []).length} redundant rule(s) removed)`
                      );
                      await loadSettingsData();
                      if (onDataChanged) onDataChanged();
                    } catch (err) {
                      notify(err.message);
                    }
                  }}
                >
                  Merge Bill Rules
                </button>
              )}
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                title="Apply rules only to transactions that don't have a category yet"
                onClick={async () => {
                  const res = await api.applyRules(true);
                  notify(`Categorized ${res.updated} uncategorized transaction(s)`);
                  if (onDataChanged) onDataChanged();
                }}
              >
                Categorize Uncategorized
              </button>
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                title="Re-run all rules across existing transactions"
                onClick={async () => {
                  const res = await api.applyRules(false);
                  notify(`Re-applied rules (${res.updated} updated, ${res.linked_transfers} transfers linked)`);
                  if (onDataChanged) onDataChanged();
                }}
              >
                Run All Rules
              </button>
            </div>
          </div>

          {showRuleForm && (
            <form onSubmit={handleSubmitRule} style={{ padding: 18, background: 'var(--bg-canvas)', borderBottom: '1px solid var(--border-hairline)' }}>
              <div className="form-grid">
                <div className="field">
                  <label>Priority (lower runs first)</label>
                  <input
                    type="number"
                    className="input num"
                    value={ruleForm.priority}
                    onChange={(e) => setRuleForm({ ...ruleForm, priority: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Match Type</label>
                  <select
                    className="select"
                    value={ruleForm.match_type}
                    onChange={(e) => setRuleForm({ ...ruleForm, match_type: e.target.value })}
                  >
                    <option value="contains">Contains</option>
                    <option value="exact">Exact Match</option>
                    <option value="regex">Regex (Advanced)</option>
                  </select>
                </div>
                <div className="field">
                  <label>
                    {ruleForm.match_type === 'exact'
                      ? 'Merchant Equals'
                      : ruleForm.match_type === 'regex'
                        ? 'Merchant Regex'
                        : 'Merchant Contains'}
                  </label>
                  <input
                    className={`input ${ruleForm.match_type === 'regex' ? 'mono' : ''}`}
                    placeholder={
                      ruleForm.match_type === 'exact'
                        ? 'e.g. Tesla'
                        : ruleForm.match_type === 'regex'
                          ? 'e.g. AMZN|AMAZON'
                          : 'e.g. uber, lyft (comma-separated)'
                    }
                    value={ruleForm.match_merchant_regex}
                    onChange={(e) => setRuleForm({ ...ruleForm, match_merchant_regex: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Direction</label>
                  <select
                    className="select"
                    value={ruleForm.direction || 'any'}
                    onChange={(e) => setRuleForm({ ...ruleForm, direction: e.target.value })}
                  >
                    <option value="any">Any Direction</option>
                    <option value="expense">Expenses Only (-)</option>
                    <option value="income">Income & Refunds (+)</option>
                  </select>
                </div>
                <div className="field">
                  <label>Does Not Contain (Optional)</label>
                  <input
                    className="input"
                    placeholder="e.g. subscription, insurance"
                    value={ruleForm.exclude_merchant_contains}
                    onChange={(e) => setRuleForm({ ...ruleForm, exclude_merchant_contains: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Match Account (Optional)</label>
                  <AccountPicker
                    accounts={accounts}
                    value={ruleForm.match_account_id}
                    placeholder="Any Account"
                    onChange={(val) => setRuleForm({ ...ruleForm, match_account_id: val })}
                  />
                </div>
                <div className="field">
                  <label>Rename Merchant To</label>
                  <input
                    className="input"
                    placeholder="e.g. Tesla"
                    value={ruleForm.set_merchant}
                    onChange={(e) => setRuleForm({ ...ruleForm, set_merchant: e.target.value })}
                  />
                </div>
                <div className="field">
                  <label>Assign Category</label>
                  <CategoryPicker
                    categoriesTree={categoriesTree}
                    accounts={accounts}
                    categoryId={ruleForm.set_category_id}
                    transferAccountId={ruleForm.set_transfer_account_id}
                    placeholder="— Optional —"
                    allowTransferAccounts={true}
                    txContext={{
                      merchant_raw: ruleForm.match_merchant_regex,
                      merchant_clean: ruleForm.set_merchant || ruleForm.match_merchant_regex,
                      account_id: ruleForm.match_account_id || undefined,
                    }}
                    onChange={({ category_id, transfer_account_id, is_transfer }) =>
                      setRuleForm({
                        ...ruleForm,
                        set_category_id: category_id,
                        set_transfer_account_id: transfer_account_id || '',
                        set_is_transfer: Boolean(is_transfer || transfer_account_id),
                      })
                    }
                  />
                </div>
                <div className="field">
                  <label>Link Recurring Bill</label>
                  <select
                    className="select"
                    value={ruleForm.set_bill_id}
                    onChange={(e) => setRuleForm({ ...ruleForm, set_bill_id: e.target.value })}
                  >
                    <option value="">— None —</option>
                    {bills.map((b) => (
                      <option key={b.id} value={b.id}>{b.name}</option>
                    ))}
                  </select>
                </div>
                <RuleAmountFields
                  amountOp={ruleForm.amount_op}
                  amountVal={ruleForm.amount_val}
                  amountMax={ruleForm.amount_max}
                  onChange={(patch) => setRuleForm({ ...ruleForm, ...patch })}
                />
              </div>

              <div style={{ marginTop: 12, display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12.5 }}>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={ruleForm.set_is_reviewed}
                      onChange={(e) => setRuleForm({ ...ruleForm, set_is_reviewed: e.target.checked })}
                    />
                    Auto-mark Reviewed
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={ruleForm.set_exclude_from_budget}
                      onChange={(e) => setRuleForm({ ...ruleForm, set_exclude_from_budget: e.target.checked })}
                    />
                    Hide from Budget
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={ruleForm.set_exclude_from_reports}
                      onChange={(e) => setRuleForm({ ...ruleForm, set_exclude_from_reports: e.target.checked })}
                    />
                    Hide from Reports
                  </label>
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                    <input
                      type="checkbox"
                      checked={ruleForm.set_is_transfer}
                      onChange={(e) => setRuleForm({ ...ruleForm, set_is_transfer: e.target.checked })}
                    />
                    ⇄ Mark Transfer
                  </label>
                </div>

                <div style={{ display: 'flex', gap: 8 }}>
                  {editingRuleId && (
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      onClick={() => {
                        setEditingRuleId(null);
                        setShowRuleForm(false);
                        setRuleTestResult(null);
                      }}
                    >
                      Cancel Edit
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      const bounds = amountBoundsFromCondition(ruleForm.amount_op, ruleForm.amount_val, ruleForm.amount_max);
                      api
                        .previewRule({
                          match_type: ruleForm.match_type || 'contains',
                          match_merchant_regex: ruleForm.match_merchant_regex || null,
                          exclude_merchant_contains: ruleForm.exclude_merchant_contains || null,
                          direction: ruleForm.direction || 'any',
                          match_account_id: ruleForm.match_account_id ? Number(ruleForm.match_account_id) : null,
                          ...bounds,
                        })
                        .then(setRuleTestResult)
                        .catch((err) => notify(err.message));
                    }}
                  >
                    Test Match
                  </button>
                  <button type="submit" className="btn btn-primary btn-sm">
                    {editingRuleId ? 'Update Rule' : 'Add Rule'}
                  </button>
                </div>
              </div>

              {ruleTestResult && (
                <div style={{ marginTop: 12 }}>
                  <RuleMatchPreviewList preview={ruleTestResult} />
                </div>
              )}
            </form>
          )}

          {rules.length === 0 ? (
            <div className="panel-body" style={{ textAlign: 'center', color: 'var(--ink-muted)', padding: 28 }}>
              No rules yet. Tap <strong>+ New Rule</strong> to automatically rename merchants or categorize recurring charges.
            </div>
          ) : (
            <div className="table-wrap">
              <table className="ledger-table">
                <thead>
                  <tr>
                    <th>Priority</th>
                    <th>Matches</th>
                    <th>Rename Merchant</th>
                    <th>Actions Applied</th>
                    <th className="right">Edit</th>
                  </tr>
                </thead>
                <tbody>
                  {rules.map((r) => {
                    const mt = r.match_type || 'regex';
                    const mtLabel = mt === 'contains' ? 'Contains' : mt === 'exact' ? 'Exact' : 'Regex';
                    const amtBadge = formatRuleAmountBadge(r.min_amount, r.max_amount);
                    return (
                    <tr key={r.id}>
                      <td className="num" style={{ fontWeight: 700 }}>#{r.priority}</td>
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap' }}>
                          {r.match_merchant_regex && (
                            <>
                              <span className="badge badge-neutral" style={{ fontSize: 10.5 }}>{mtLabel}</span>
                              <span className={mt === 'regex' ? 'mono' : ''} style={{ fontWeight: 600 }}>
                                {r.match_merchant_regex}
                              </span>
                            </>
                          )}
                          {r.exclude_merchant_contains && (
                            <span className="badge badge-neutral" style={{ fontSize: 10.5, color: 'var(--accent-danger)' }}>
                              Not: {r.exclude_merchant_contains}
                            </span>
                          )}
                          {amtBadge && (
                            <span className="badge badge-neutral" style={{ fontSize: 10.5 }}>
                              {amtBadge}
                            </span>
                          )}
                          {r.direction && r.direction !== 'any' && (
                            <span className="badge badge-neutral" style={{ fontSize: 10.5 }}>
                              {r.direction === 'income' ? 'Income (+)' : 'Expenses (-)'}
                            </span>
                          )}
                        </div>
                      </td>
                      <td style={{ fontWeight: 600 }}>{r.set_merchant || '—'}</td>
                      <td>
                        {r.set_transfer_account_name && <span className="badge badge-neutral">⇄ {r.set_transfer_account_name}</span>}{' '}
                        {r.set_category_name && <span className="badge badge-flex">{r.set_category_group_name} › {r.set_category_name}</span>}{' '}
                        {r.set_bill_name && <span className="badge badge-fixed">★ {r.set_bill_name}</span>}{' '}
                        {r.set_exclude_from_budget ? <span className="badge badge-neutral">No Budget</span> : null}{' '}
                        {r.set_exclude_from_reports ? <span className="badge badge-neutral">No Reports</span> : null}{' '}
                        {r.set_is_reviewed ? <span className="badge badge-income">✓ Auto-Review</span> : null}
                      </td>
                      <td className="right">
                        <div style={{ display: 'inline-flex', gap: 6 }}>
                          <button type="button" className="btn btn-subtle btn-sm" onClick={() => startEditRule(r)}>
                            Edit
                          </button>
                          <button
                            type="button"
                            className="btn btn-subtle btn-sm"
                            aria-label="Delete rule"
                            onClick={() => handleDeleteRule(r)}
                          >
                            ✕
                          </button>
                        </div>
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* SUBTAB 3: MERCHANTS DIRECTORY & BULK RENAMING */}
      {subTab === 'merchants' && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h2 className="panel-title">Merchants</h2>
              <p className="panel-subtitle">
                Rename or merge merchants across your entire history, and optionally save a rule for future syncs.
              </p>
            </div>
          </div>
          {merchants.length === 0 ? (
            <div className="panel-body" style={{ textAlign: 'center', color: 'var(--ink-muted)', padding: 28 }}>
              No merchants yet. Import a CSV or sync a bank account to populate your merchant directory.
            </div>
          ) : (
            <div className="table-wrap">
              <table className="ledger-table">
                <thead>
                  <tr>
                    <th>Merchant</th>
                    <th>Typical Category</th>
                    <th className="right">Transactions</th>
                    <th className="right">Total Spent</th>
                    <th className="right">Action</th>
                  </tr>
                </thead>
                <tbody>
                  {merchants.map((m) => (
                    <tr key={m.merchant}>
                      <td>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                          <MerchantLogoAvatar merchant={m} />
                          <span style={{ fontWeight: 700 }}>{m.merchant}</span>
                        </div>
                      </td>
                      <td style={{ color: 'var(--ink-secondary)' }}>{m.sample_category || '—'}</td>
                      <td className="right num">{m.tx_count}</td>
                      <td className="right num" style={{ fontWeight: 700 }}>{formatMoney(m.total_spent)}</td>
                      <td className="right">
                        <button
                          type="button"
                          className="btn btn-subtle btn-sm"
                          onClick={() =>
                            setRenamingMerchant({
                              old_merchant: m.merchant,
                              new_merchant: m.merchant,
                              create_rule: true,
                              default_category_id: '',
                            })
                          }
                        >
                          Rename / Merge
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* SUBTAB 4: EXPORTS & BACKUPS */}
      {subTab === 'backups' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <GoogleDriveBackupCard
            onDataChanged={async () => {
              await loadSettingsData();
              if (onDataChanged) await onDataChanged();
            }}
            notify={notify}
          />

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Family Financial Guide</h2>
                <p className="panel-subtitle">
                  Plain-English overview of every account and where it’s held, all recurring bills and subscriptions (autopay vs. manual), your budget categories, and step-by-step instructions to continue in Monarch Money or Quicken Simplifi. Included in every daily Google Drive backup.
                </p>
              </div>
            </div>
            <div className="panel-body" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <a className="btn btn-primary" href="./api/export/family-guide.html" target="_blank" rel="noreferrer" style={{ textDecoration: 'none' }}>
                Open Guide (View / Print PDF) ↗
              </a>
              <a className="btn btn-subtle" href="./api/export/family-guide.html?download=1" download style={{ textDecoration: 'none' }}>
                ⬇ Download Guide (.html)
              </a>
              <a className="btn btn-subtle" href="./api/export/accounts-directory.csv" download style={{ textDecoration: 'none' }}>
                ↓ Accounts Directory (.csv)
              </a>
              <a className="btn btn-subtle" href="./api/export/recurring.csv" download style={{ textDecoration: 'none' }}>
                ↓ Recurring Bills &amp; Subs (.csv)
              </a>
            </div>
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Monarch Money Export</h2>
                <p className="panel-subtitle">
                  Ready-to-import Monarch transaction and balance history CSVs (combined plus one file per account).
                </p>
              </div>
            </div>
            <div className="panel-body" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <a className="btn btn-primary" href="./api/export/monarch.zip" download style={{ textDecoration: 'none' }}>
                ⬇ Monarch Full Bundle (.zip)
              </a>
              <a className="btn btn-subtle" href="./api/export/monarch.csv" download style={{ textDecoration: 'none' }}>
                ↓ All Transactions (.csv)
              </a>
              <a className="btn btn-subtle" href="./api/export/monarch-balances.csv" download style={{ textDecoration: 'none' }}>
                ↓ All Balances (.csv)
              </a>
            </div>
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Quicken Simplifi Export</h2>
                <p className="panel-subtitle">
                  Matches Quicken Simplifi’s official import templates: per-account transactions (<code>Date,Payee,Amount,Category,Tags,Notes,Check_No</code>, <code>M/D/YY</code>) and per-account historical balances (<code>Date,Amount</code>).
                </p>
              </div>
            </div>
            <div className="panel-body" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
              <a className="btn btn-primary" href="./api/export/simplifi.zip" download style={{ textDecoration: 'none' }}>
                ⬇ Simplifi Full Bundle (.zip)
              </a>
              <a className="btn btn-subtle" href="./api/export/simplifi.csv" download style={{ textDecoration: 'none' }}>
                ↓ All Transactions (.csv)
              </a>
              <a className="btn btn-subtle" href="./api/export/simplifi-balances.csv" download style={{ textDecoration: 'none' }}>
                ↓ All Balances (.csv)
              </a>
            </div>
          </section>

          <section className="panel">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Local Backup &amp; Restore</h2>
                <p className="panel-subtitle">
                  Your database lives at <span className="mono">/data/budget.db</span> (automatically included in Home Assistant backups). Download a portable <span className="mono">.backup</span> archive or restore one here.
                </p>
              </div>
            </div>
            <div className="panel-body" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
                <a className="btn btn-primary" href="./api/export/full.backup" download style={{ textDecoration: 'none' }}>
                  ⬇ Full Sol Backup (.backup)
                </a>
                <button
                  type="button"
                  className="btn btn-subtle"
                  disabled={restoringLocal}
                  onClick={() => restoreInputRef.current?.click()}
                >
                  {restoringLocal ? 'Restoring…' : '⬆ Restore Backup'}
                </button>
                <input
                  ref={restoreInputRef}
                  type="file"
                  accept=".backup,.db,.sqlite,.sqlite3,.zip"
                  style={{ display: 'none' }}
                  onChange={handleRestoreLocalFile}
                />
                <a className="btn btn-subtle" href="./api/export/sol.zip" download style={{ textDecoration: 'none' }}>
                  ⬇ Sol CSV Bundle (.zip)
                </a>
                <a className="btn btn-subtle" href="./api/export/sqlite" download style={{ textDecoration: 'none' }}>
                  ⬇ Raw SQLite (.db)
                </a>
                <button
                  type="button"
                  className="btn btn-subtle"
                  onClick={async () => {
                    try {
                      const res = await api.syncTransfers();
                      notify(
                        `Synced transfers: ${res.backfilled_rows || 0} updated, ${res.linked_pairs || 0} newly linked`
                      );
                      await onDataChanged();
                    } catch (err) {
                      notify(err.message);
                    }
                  }}
                >
                  ⇄ Sync Transfers
                </button>
              </div>

              <button type="button" className="btn btn-danger btn-sm" onClick={handleResetAll}>
                Reset All Data…
              </button>
            </div>
          </section>
        </div>
      )}

      {/* SUBTAB 5: AI & MCP SERVER (GEMINI WEB) */}
      {subTab === 'mcp' && <McpServerCard notify={notify} />}

      {/* Attach Plaid Account -> Take Over Existing Manual or Plaid Account Modal */}
      {attachModal && (
        <SheetModal
          title="Take Over Existing Account"
          maxWidth={500}
          onClose={() => !attaching && setAttachModal(null)}
        >
          <form onSubmit={handleConfirmAttachPlaid} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ fontSize: 13, color: 'var(--ink-secondary)', lineHeight: 1.5 }}>
              The new Plaid connection will take over your existing account — keeping its <strong>name, order, type, transactions, balance history, and cutoff date</strong>, then removing the duplicate Plaid entry.
            </div>

            <div className="field">
              <label>Existing Account to Keep (Preserves History)</label>
              <select
                className="select"
                value={attachModal.manualId}
                onChange={(e) => {
                  const nextId = e.target.value;
                  const nextTarget = takeoverTargetAccounts.find((a) => String(a.id) === nextId);
                  const nextIsCrossPlaid = Boolean(
                    nextTarget &&
                      selectedAttachPlaid &&
                      nextTarget.institution_provider === 'plaid' &&
                      nextTarget.institution_id &&
                      nextTarget.institution_id !== selectedAttachPlaid.institution_id
                  );
                  setAttachModal({
                    ...attachModal,
                    manualId: nextId,
                    sync_start_date: nextTarget?.sync_start_date || '',
                    disconnect_old_institution: Boolean(nextIsCrossPlaid && slots.unlimited),
                  });
                }}
              >
                {takeoverTargetAccounts
                  .filter((m) => String(m.id) !== String(attachModal.plaidId))
                  .map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name}{m.mask ? ` ··${m.mask}` : ''} — {m.institution_provider === 'plaid' ? `Plaid · ${m.institution_name || 'Bank'}` : `Manual${m.institution_name ? ` · ${m.institution_name}` : ''}`}
                    </option>
                  ))}
              </select>
            </div>

            <div className="field">
              <label>New Plaid Account to Attach</label>
              <select
                className="select"
                value={attachModal.plaidId}
                onChange={(e) => {
                  const nextPlaidId = e.target.value;
                  const nextPlaid = plaidAccounts.find((p) => String(p.id) === nextPlaidId);
                  const nextIsCrossPlaid = Boolean(
                    selectedAttachManual &&
                      nextPlaid &&
                      selectedAttachManual.institution_provider === 'plaid' &&
                      selectedAttachManual.institution_id &&
                      selectedAttachManual.institution_id !== nextPlaid.institution_id
                  );
                  setAttachModal({
                    ...attachModal,
                    plaidId: nextPlaidId,
                    disconnect_old_institution: Boolean(nextIsCrossPlaid && slots.unlimited),
                  });
                }}
              >
                {plaidAccounts
                  .filter((p) => String(p.id) !== String(attachModal.manualId))
                  .map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}{p.mask ? ` ··${p.mask}` : ''}{p.institution_name ? ` (${p.institution_name})` : ''}
                    </option>
                  ))}
              </select>
            </div>

            {showDisconnectOldOption && (
              <label
                style={{
                  display: 'flex',
                  alignItems: 'flex-start',
                  gap: 8,
                  padding: '10px 12px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'var(--bg-canvas)',
                  border: '1px solid var(--border-hairline)',
                  fontSize: 12.5,
                  cursor: 'pointer',
                  lineHeight: 1.45,
                }}
              >
                <input
                  type="checkbox"
                  checked={Boolean(attachModal.disconnect_old_institution)}
                  onChange={(e) => setAttachModal({ ...attachModal, disconnect_old_institution: e.target.checked })}
                  style={{ marginTop: 2 }}
                />
                <span>
                  Disconnect old <strong>{selectedAttachManual.institution_name}</strong> Plaid login if no other accounts remain (stops monthly Plaid fee)
                </span>
              </label>
            )}

            {selectedAttachManual?.tracking_mode !== 'balance_only' && (
              <div className="field">
                <label>Ignore Plaid Before (Optional Cutoff)</label>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <input
                    type="date"
                    className="input mono"
                    style={{ flex: 1 }}
                    value={attachModal.sync_start_date}
                    onChange={(e) => setAttachModal({ ...attachModal, sync_start_date: e.target.value })}
                  />
                  {attachModal.sync_start_date && (
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      onClick={() => setAttachModal({ ...attachModal, sync_start_date: '' })}
                    >
                      Clear
                    </button>
                  )}
                </div>
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 4, lineHeight: 1.45 }}>
                  Any Plaid transactions before this date are ignored so your imported CSV history stays untouched. Overlapping transactions on or after this date are matched automatically without duplicates.
                </div>
              </div>
            )}

            {selectedAttachManual && selectedAttachPlaid && (
              <div
                style={{
                  padding: '10px 12px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'var(--bg-subtle)',
                  border: '1px solid var(--border-hairline)',
                  fontSize: 12,
                  color: 'var(--ink-secondary)',
                  lineHeight: 1.5,
                }}
              >
                <strong>Summary:</strong> <strong>{selectedAttachManual.name}</strong> will become synced via{' '}
                <strong>{selectedAttachPlaid.institution_name || 'Plaid'}</strong>, and the duplicate{' '}
                <strong>{selectedAttachPlaid.name}</strong> entry will be removed.
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, paddingTop: 4 }}>
              <button
                type="button"
                className="btn btn-subtle"
                disabled={attaching}
                onClick={() => setAttachModal(null)}
              >
                Cancel
              </button>
              <button type="submit" className="btn btn-primary" disabled={attaching}>
                {attaching ? 'Linking…' : 'Attach & Take Over'}
              </button>
            </div>
          </form>
        </SheetModal>
      )}

      {renamingMerchant && (
        <SheetModal title="Rename / Merge Merchant" maxWidth={480} onClose={() => setRenamingMerchant(null)}>
          <form onSubmit={handleSaveMerchantRename} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div className="field">
              <label>New Clean Merchant Name</label>
              <input
                className="input"
                value={renamingMerchant.new_merchant}
                onChange={(e) => setRenamingMerchant({ ...renamingMerchant, new_merchant: e.target.value })}
                required
              />
            </div>
            <div className="field">
              <label>Set Category on Matching Transactions (Optional)</label>
              <CategoryPicker
                categoriesTree={categoriesTree}
                accounts={accounts}
                categoryId={renamingMerchant.default_category_id ? String(renamingMerchant.default_category_id) : ''}
                placeholder="Keep existing categories"
                allowTransferAccounts={false}
                txContext={{ merchant_clean: renamingMerchant.new_merchant || renamingMerchant.old_merchant }}
                onChange={({ category_id }) =>
                  setRenamingMerchant({ ...renamingMerchant, default_category_id: category_id })
                }
              />
            </div>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 13 }}>
              <input
                type="checkbox"
                checked={renamingMerchant.create_rule}
                onChange={(e) => setRenamingMerchant({ ...renamingMerchant, create_rule: e.target.checked })}
              />
              Create renaming rule for future syncs
            </label>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle" onClick={() => setRenamingMerchant(null)}>Cancel</button>
              <button type="submit" className="btn btn-primary">Rename</button>
            </div>
          </form>
        </SheetModal>
      )}
      {showCsvAccountSetup && (
        <CsvAccountSetupModal
          onCreated={async () => {
            await loadSettingsData();
            if (onDataChanged) await onDataChanged();
          }}
          onClose={() => setShowCsvAccountSetup(false)}
          notify={notify}
        />
      )}
    </div>
  );
}
