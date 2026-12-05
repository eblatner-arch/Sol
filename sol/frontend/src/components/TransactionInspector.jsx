import { useEffect, useState } from 'react';
import { api, formatMoney } from '../api';
import { getMerchantAvatar } from '../categoryMeta';
import AccountPicker from './AccountPicker';
import CategoryPicker from './CategoryPicker';
import { useConfirm } from './ConfirmDialog';
import { amountBoundsFromCondition, RuleAmountFields, RuleMatchPreviewList } from './RuleMatchPreview';
import SheetModal from './SheetModal';

function escapeRegexLiteral(text) {
  return (text || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&').trim();
}

export default function TransactionInspector({
  tx,
  initialMode = 'details', // 'details' | 'split' | 'rule'
  accounts = [],
  categoriesTree,
  bills = [],
  onClose,
  onSaved,
  onFilterReportsByMerchant,
  notify,
}) {
  const confirm = useConfirm();
  const [mode, setMode] = useState(initialMode);
  const [merchantSummary, setMerchantSummary] = useState(null);
  const [transferCandidates, setTransferCandidates] = useState([]);
  const [imgFailed, setImgFailed] = useState(false);

  const splitParentId = tx.is_split_group ? tx.split_parent_id : (tx.split_parent_id || null);
  const isSplitTx = Boolean(splitParentId);
  const [splitRows, setSplitRows] = useState(() => (Array.isArray(tx.split_children) ? tx.split_children : []));
  const [splitParent, setSplitParent] = useState(null);

  const parentTotal = isSplitTx
    ? splitParent?.amount != null
      ? Number(splitParent.amount)
      : splitRows.length > 0
        ? Number(splitRows.reduce((s, r) => s + Number(r.amount || 0), 0).toFixed(2))
        : Number(tx.amount || 0)
    : Number(tx.amount || 0);

  useEffect(() => {
    setImgFailed(false);
  }, [tx.merchant_logo_url]);

  const avatar = getMerchantAvatar(tx);
  const channelLabel =
    tx.payment_channel === 'in store'
      ? 'In Store'
      : tx.payment_channel === 'online'
        ? 'Online'
        : tx.payment_channel === 'other'
          ? 'Other'
          : null;

  const origClean = tx.merchant_clean || tx.merchant_raw || '';
  const [draft, setDraft] = useState({
    account_id: tx.account_id,
    tx_date: tx.tx_date,
    amount: tx.amount,
    merchant_clean: origClean,
    rename_all_matching: false,
    create_rename_rule: false,
    category_id: tx.category_id || '',
    transfer_account_id: tx.transfer_account_id ? String(tx.transfer_account_id) : '',
    bill_mode: tx.bill_id ? `bill:${tx.bill_id}` : tx.is_bill ? 'adhoc' : 'none',
    is_pending: Boolean(tx.is_pending),
    is_reviewed: Boolean(tx.is_reviewed ?? 1),
    is_transfer: Boolean(tx.is_transfer),
    exclude_from_budget: Boolean(tx.exclude_from_budget),
    exclude_from_reports: Boolean(tx.exclude_from_reports),
    include_transfer_in_budget: Boolean(tx.include_transfer_in_budget),
    include_transfer_in_reports: Boolean(tx.include_transfer_in_reports),
    is_hidden: Boolean(tx.is_hidden),
    tags: tx.tags || '',
    notes: tx.notes || '',
  });

  // Split state (pre-populated from existing split rows when editing a split tx)
  const [splits, setSplits] = useState(() => {
    if (isSplitTx && Array.isArray(tx.split_children) && tx.split_children.length > 0) {
      return tx.split_children.map((r, idx) => ({
        id: `sp-${r.id || idx + 1}`,
        amount: String(r.amount),
        category_id: r.category_id ? String(r.category_id) : '',
        merchant_clean: r.merchant_clean || origClean,
        notes: r.notes || '',
        is_bill: r.is_bill ? 1 : 0,
      }));
    }
    const half1 = Number((tx.amount / 2).toFixed(2));
    const half2 = Number((tx.amount - half1).toFixed(2));
    return [
      { id: 'sp-1', amount: String(half1), category_id: tx.category_id || '', merchant_clean: origClean, notes: '', is_bill: 0 },
      { id: 'sp-2', amount: String(half2), category_id: '', merchant_clean: origClean, notes: '', is_bill: 0 },
    ];
  });

  // Rule draft state
  const baseToken = (tx.merchant_raw || origClean).split(/\s+#|\s+\d{3,}/)[0].trim();
  const [ruleDraft, setRuleDraft] = useState({
    priority: 25,
    match_type: 'contains',
    match_merchant_regex: baseToken || origClean,
    exclude_merchant_contains: '',
    direction: 'any',
    match_account_id: '',
    amount_op: 'any',
    amount_val: '',
    amount_max: '',
    set_merchant: origClean,
    set_category_id: tx.category_id ? String(tx.category_id) : '',
    set_bill_id: tx.bill_id || '',
    set_is_bill: Boolean(tx.is_bill),
    set_exclude_from_budget: Boolean(tx.exclude_from_budget),
    set_exclude_from_reports: Boolean(tx.exclude_from_reports),
    set_is_reviewed: true,
    apply_now: true,
  });
  const [rulePreview, setRulePreview] = useState(null);

  function refreshRulePreview(draftObj) {
    const bounds = amountBoundsFromCondition(draftObj.amount_op, draftObj.amount_val, draftObj.amount_max);
    api
      .previewRule({
        match_type: draftObj.match_type || 'contains',
        match_merchant_regex: draftObj.match_merchant_regex || null,
        exclude_merchant_contains: draftObj.exclude_merchant_contains || null,
        direction: draftObj.direction || 'any',
        match_account_id: draftObj.match_account_id ? Number(draftObj.match_account_id) : null,
        ...bounds,
      })
      .then(setRulePreview)
      .catch(() => {});
  }

  useEffect(() => {
    let active = true;
    Promise.all([
      api.getMerchantSummary(tx.id).catch(() => null),
      api.getTransferCandidates(tx.id).catch(() => ({ candidates: [] })),
    ]).then(([mSum, tCands]) => {
      if (!active) return;
      setMerchantSummary(mSum);
      setTransferCandidates(tCands?.candidates || []);
    });
    return () => {
      active = false;
    };
  }, [tx.id]);

  useEffect(() => {
    if (!isSplitTx || !splitParentId) return undefined;
    let active = true;
    api
      .getTransactionSplits(splitParentId)
      .then((res) => {
        if (!active) return;
        const rows = res?.splits || [];
        setSplitParent(res?.parent || null);
        setSplitRows(rows);
        if (rows.length > 0) {
          setSplits(
            rows.map((r, idx) => ({
              id: `sp-${r.id || idx + 1}`,
              amount: String(r.amount),
              category_id: r.category_id ? String(r.category_id) : '',
              merchant_clean: r.merchant_clean || origClean,
              notes: r.notes || '',
              is_bill: r.is_bill ? 1 : 0,
            }))
          );
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [isSplitTx, splitParentId, origClean]);
  const allCatsFlat = categoriesTree?.categories || [];
  const selectedCatObj = allCatsFlat.find((c) => String(c.id) === String(draft.category_id));
  const isTransferTx =
    Boolean(draft.is_transfer) ||
    Boolean(draft.transfer_account_id) ||
    String(selectedCatObj?.budget_bucket || '').toLowerCase() === 'transfer';
  const merchantChanged = draft.merchant_clean.trim() !== origClean;

  async function handleSaveDetails(e) {
    e.preventDefault();
    if (tx.is_split_group && splitParentId) {
      const childIds = splitRows.length > 0 ? splitRows.map((r) => r.id) : (tx.split_child_ids || []);
      const sharedChildPatch = {
        account_id: Number(draft.account_id),
        tx_date: draft.tx_date,
        merchant_clean: draft.merchant_clean.trim() || origClean,
        is_pending: draft.is_pending ? 1 : 0,
        is_reviewed: draft.is_reviewed ? 1 : 0,
        exclude_from_budget: draft.exclude_from_budget ? 1 : 0,
        exclude_from_reports: draft.exclude_from_reports ? 1 : 0,
        is_hidden: draft.is_hidden ? 1 : 0,
        tags: draft.tags,
      };
      try {
        await api.updateTransaction(splitParentId, {
          account_id: Number(draft.account_id),
          tx_date: draft.tx_date,
          merchant_clean: draft.merchant_clean.trim() || origClean,
          rename_all_matching: draft.rename_all_matching,
          create_rename_rule: draft.create_rename_rule,
          is_pending: draft.is_pending ? 1 : 0,
          is_reviewed: draft.is_reviewed ? 1 : 0,
        });
        await Promise.all(childIds.map((cid) => api.updateTransaction(cid, sharedChildPatch)));
        notify('Updated split transaction');
        if (onSaved) await onSaved();
        onClose();
      } catch (err) {
        notify(err.message);
      }
      return;
    }

    const patch = {
      account_id: Number(draft.account_id),
      tx_date: draft.tx_date,
      amount: Number(draft.amount),
      merchant_clean: draft.merchant_clean.trim() || origClean,
      rename_all_matching: draft.rename_all_matching,
      create_rename_rule: draft.create_rename_rule,
      is_pending: draft.is_pending ? 1 : 0,
      is_reviewed: draft.is_reviewed ? 1 : 0,
      is_transfer: draft.is_transfer || Boolean(draft.transfer_account_id) ? 1 : 0,
      exclude_from_budget: draft.exclude_from_budget ? 1 : 0,
      exclude_from_reports: draft.exclude_from_reports ? 1 : 0,
      include_transfer_in_budget: draft.include_transfer_in_budget ? 1 : 0,
      include_transfer_in_reports: draft.include_transfer_in_reports ? 1 : 0,
      is_hidden: draft.is_hidden ? 1 : 0,
      tags: draft.tags,
      notes: draft.notes,
    };
    if (draft.transfer_account_id) {
      patch.transfer_account_id = Number(draft.transfer_account_id);
    } else if (tx.transfer_account_id) {
      patch.clear_transfer_account = true;
    }

    if (draft.category_id === '' && !draft.transfer_account_id) patch.clear_category = true;
    else if (draft.category_id !== '') patch.category_id = Number(draft.category_id);

    if (draft.bill_mode === 'none') patch.clear_bill = true;
    else if (draft.bill_mode === 'adhoc') patch.is_bill = 1;
    else if (draft.bill_mode.startsWith('bill:')) {
      patch.bill_id = Number(draft.bill_mode.slice(5));
      patch.is_bill = 1;
    }

    try {
      const res = await api.updateTransaction(tx.id, patch);
      if (res.transfer?.created) {
        notify('Transfer saved & matching transaction created in other account');
      } else if (res.transfer?.action === 'linked') {
        notify('Transfer saved & linked to matching transaction');
      } else {
        notify(
          res.renamed_count > 1
            ? `Saved & renamed ${res.renamed_count} matching merchant transactions`
            : 'Transaction updated'
        );
      }
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCreateRecurringBillFromTx() {
    try {
      const dueDay = Math.min(28, Math.max(1, Number(tx.tx_date.slice(8, 10)) || 1));
      const res = await api.createBill({
        name: draft.merchant_clean.trim() || origClean,
        expected_amount: Math.abs(Number(draft.amount)),
        due_day: dueDay,
        category_id: draft.category_id ? Number(draft.category_id) : null,
        account_id: Number(draft.account_id),
        match_merchant_regex: escapeRegexLiteral(baseToken || origClean),
        is_subscription: 1,
        apply_retroactive: true,
      });
      await api.updateTransaction(tx.id, { bill_id: res.id, is_bill: 1, is_reviewed: 1 });
      notify(`Created recurring Top Bill "${draft.merchant_clean}" & linked matching rows`);
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleUnlinkTransfer() {
    try {
      await api.unlinkTransfer(tx.id);
      notify('Transfer unlinked (both sides restored as regular transactions & locked from auto-relinking)');
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleLinkTransfer(peerId) {
    try {
      await api.linkTransfer(tx.id, peerId);
      notify('Linked transfer pair across accounts');
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleCommitSplit(e) {
    e.preventDefault();
    try {
      const targetId = isSplitTx ? splitParentId : tx.id;
      await api.splitTransaction(targetId, {
        splits: splits.map((s) => ({
          amount: Number(s.amount),
          category_id: s.category_id ? Number(s.category_id) : null,
          merchant_clean: s.merchant_clean || origClean,
          is_bill: s.is_bill ? 1 : 0,
          notes: s.notes || '',
        })),
      });
      notify(isSplitTx ? `Updated ${splits.length} split parts` : `Split into ${splits.length} categorized rows`);
      onClose();
      if (onSaved) onSaved();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleUnsplit() {
    try {
      await api.unsplitTransaction(splitParentId || tx.id);
      notify('Restored original unsplit transaction');
      onClose();
      if (onSaved) onSaved();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleSaveRule(e) {
    e.preventDefault();
    try {
      const bounds = amountBoundsFromCondition(ruleDraft.amount_op, ruleDraft.amount_val, ruleDraft.amount_max);
      const res = await api.createRule({
        priority: Number(ruleDraft.priority || 50),
        match_type: ruleDraft.match_type || 'contains',
        match_merchant_regex: ruleDraft.match_merchant_regex || null,
        exclude_merchant_contains: ruleDraft.exclude_merchant_contains || null,
        direction: ruleDraft.direction || 'any',
        match_account_id: ruleDraft.match_account_id ? Number(ruleDraft.match_account_id) : null,
        ...bounds,
        set_merchant: ruleDraft.set_merchant || null,
        set_category_id: ruleDraft.set_category_id ? Number(ruleDraft.set_category_id) : null,
        set_bill_id: ruleDraft.set_bill_id ? Number(ruleDraft.set_bill_id) : null,
        set_is_bill: ruleDraft.set_is_bill || ruleDraft.set_bill_id ? 1 : null,
        set_exclude_from_budget: ruleDraft.set_exclude_from_budget ? 1 : null,
        set_exclude_from_reports: ruleDraft.set_exclude_from_reports ? 1 : null,
        set_is_reviewed: ruleDraft.set_is_reviewed ? 1 : null,
        apply_now: Boolean(ruleDraft.apply_now),
      });
      notify(`Rule saved · Updated ${res.applied?.updated || 0} transaction(s)`);
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  async function handleDelete() {
    const ok = await confirm({
      title: isSplitTx ? 'Delete Split Transaction?' : 'Delete Transaction?',
      message: `Delete "${origClean}" (${formatMoney(parentTotal)})? If synced from Plaid, it won't be re-imported.`,
      confirmLabel: 'Delete',
      danger: true,
    });
    if (!ok) return;
    try {
      if (isSplitTx && splitParentId) {
        const childIds = splitRows.length > 0 ? splitRows.map((r) => r.id) : (tx.split_child_ids || []);
        if (childIds.length > 0) {
          await api.bulkUpdateTransactions({ tx_ids: childIds, action: 'delete' });
        }
        await api.deleteTransaction(splitParentId);
      } else {
        await api.deleteTransaction(tx.id);
      }
      notify('Transaction deleted');
      if (onSaved) await onSaved();
      onClose();
    } catch (err) {
      notify(err.message);
    }
  }

  const splitSum = splits.reduce((acc, s) => acc + (parseFloat(s.amount) || 0), 0);
  const splitDiff = Number((parentTotal - splitSum).toFixed(2));

  return (
    <SheetModal
      onClose={onClose}
      maxWidth={560}
      title={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          {tx.merchant_logo_url && !imgFailed ? (
            <img
              src={tx.merchant_logo_url}
              alt={origClean || 'Merchant'}
              onError={() => setImgFailed(true)}
              style={{
                width: 34,
                height: 34,
                borderRadius: 10,
                background: '#ffffff',
                objectFit: 'contain',
                padding: 3,
                border: '1px solid var(--border-hairline)',
                flexShrink: 0,
              }}
            />
          ) : (
            <span
              style={{
                width: 34,
                height: 34,
                borderRadius: 10,
                background: avatar.color,
                color: '#ffffff',
                fontWeight: 800,
                fontSize: avatar.badge.length > 2 ? 10 : 12,
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              {avatar.badge}
            </span>
          )}
          <span className={`num ${parentTotal > 0 ? 'amt-positive' : ''}`} style={{ fontSize: 22, fontWeight: 800 }}>
            {formatMoney(parentTotal, { signed: parentTotal > 0 })}
          </span>
          {isSplitTx && <span className="badge badge-flex">✂️ Split ({splitRows.length || splits.length})</span>}
          {draft.is_pending && <span className="badge badge-neutral">Pending</span>}
          {tx.transfer_peer_tx_id && <span className="badge badge-flex">⇄ Transfer</span>}
          {tx.counterparty_name && !isTransferTx && !tx.transfer_peer_tx_id && <span className="badge badge-neutral">via {tx.counterparty_name}</span>}
          {channelLabel && <span className="badge badge-neutral">{channelLabel}</span>}
        </span>
      }
      subtitle={`${tx.tx_date} · ${tx.account_name}${tx.merchant_raw ? ` · ${tx.merchant_raw}` : ''}`}
    >

        {/* Mode Sub-Tabs */}
        <div style={{ padding: '10px 20px 0', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div className="segmented">
            <button type="button" className={mode === 'details' ? 'active' : ''} onClick={() => setMode('details')}>
              Details &amp; Links
            </button>
            <button type="button" className={mode === 'split' ? 'active' : ''} onClick={() => setMode('split')}>
              Split
            </button>
            <button
              type="button"
              className={mode === 'rule' ? 'active' : ''}
              onClick={() => {
                setMode('rule');
                refreshRulePreview(ruleDraft);
              }}
            >
              Rule
            </button>
          </div>

          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12.5, fontWeight: 700, color: 'var(--accent-income)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={draft.is_reviewed}
              onChange={(e) => setDraft({ ...draft, is_reviewed: e.target.checked })}
            />
            Reviewed
          </label>
        </div>

        {/* TAB 1: DETAILS, MERCHANT RENAMING, TRANSFER MATCHING, GRANULAR HIDE */}
        {mode === 'details' && (
          <form onSubmit={handleSaveDetails} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 13 }}>
            {/* Split Breakdown Card */}
            {isSplitTx && (
              <div style={{ padding: '12px 14px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <div style={{ fontWeight: 700, fontSize: 13 }}>
                    ✂️ Split Breakdown ({splitRows.length || splits.length} parts)
                  </div>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => setMode('split')}>
                      Edit Splits
                    </button>
                    <button type="button" className="btn btn-subtle btn-sm" onClick={handleUnsplit}>
                      Unsplit
                    </button>
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                  {(splitRows.length > 0 ? splitRows : splits).map((part, idx) => {
                    const catObj = part.category_name
                      ? { name: part.category_name }
                      : allCatsFlat.find((c) => String(c.id) === String(part.category_id));
                    return (
                      <div
                        key={part.id || idx}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          gap: 10,
                          fontSize: 12.5,
                          padding: '5px 0',
                          borderTop: idx === 0 ? '1px solid var(--border-hairline)' : 'none',
                          borderBottom: '1px solid var(--border-hairline)',
                        }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <span style={{ fontWeight: 600 }}>{catObj?.name || 'Uncategorized'}</span>
                          {part.notes && (
                            <span style={{ color: 'var(--ink-muted)' }}> · {part.notes}</span>
                          )}
                        </div>
                        <span className="num" style={{ fontWeight: 700, flexShrink: 0 }}>
                          {formatMoney(part.amount, { signed: Number(part.amount) > 0 })}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Linked Transfer Banner or Candidates */}
            {tx.transfer_peer_tx_id ? (
              <div style={{ padding: '12px 14px', borderRadius: 12, background: 'var(--accent-flex-soft)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <div style={{ fontSize: 12.5 }}>
                  <div style={{ fontWeight: 700, color: 'var(--accent-flex)' }}>
                    ⇄ Linked Transfer Pair
                  </div>
                  <div style={{ color: 'var(--ink-secondary)', marginTop: 2 }}>
                    Paired with <strong>{tx.peer_account_name}</strong> ({formatMoney(tx.peer_amount, { signed: true })} on {tx.peer_tx_date})
                  </div>
                </div>
                <button type="button" className="btn btn-sm" onClick={handleUnlinkTransfer}>
                  Unlink Pair
                </button>
              </div>
            ) : transferCandidates.length > 0 ? (
              <div style={{ padding: '11px 14px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', fontSize: 12.5 }}>
                <div style={{ fontWeight: 700, marginBottom: 6 }}>⇄ Matching Opposite-Sign Transfer Candidate(s):</div>
                {transferCandidates.slice(0, 2).map((cand) => (
                  <div key={cand.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, padding: '4px 0', flexWrap: 'wrap' }}>
                    <span>
                      <strong>{cand.account_name}</strong> · {cand.tx_date} · <span className="num">{formatMoney(cand.amount, { signed: true })}</span>
                    </span>
                    <button type="button" className="btn btn-sm" onClick={() => handleLinkTransfer(cand.id)}>
                      Link Transfer
                    </button>
                  </div>
                ))}
              </div>
            ) : null}

            <div className="form-grid">
              <div className="field">
                <label>Merchant Display Name</label>
                <input
                  className="input"
                  value={draft.merchant_clean}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      merchant_clean: e.target.value,
                      rename_all_matching: true,
                    })
                  }
                />
              </div>

              {!tx.is_split_group && (
                <div className="field">
                  <label>Category</label>
                  <CategoryPicker
                    categoriesTree={categoriesTree}
                    accounts={accounts}
                    excludeAccountId={draft.account_id}
                    categoryId={draft.category_id}
                    transferAccountId={draft.transfer_account_id}
                    placeholder="— Uncategorized —"
                    txContext={{
                      id: tx.id,
                      merchant_raw: tx.merchant_raw,
                      merchant_clean: draft.merchant_clean || tx.merchant_clean,
                      amount: draft.amount,
                      account_id: draft.account_id,
                      tx_date: draft.tx_date,
                    }}
                    onChange={({ category_id, transfer_account_id, is_transfer }) =>
                      setDraft({
                        ...draft,
                        category_id,
                        transfer_account_id,
                        is_transfer,
                        ...(is_transfer
                          ? { include_transfer_in_budget: false, include_transfer_in_reports: false }
                          : {}),
                      })
                    }
                  />
                </div>
              )}
            </div>

            {/* Monarch-Style Bulk Merchant Rename Checkboxes when Merchant Name Edited */}
            {merchantChanged && (
              <div style={{ padding: '10px 12px', borderRadius: 10, background: 'var(--accent-sol-soft)', display: 'flex', flexDirection: 'column', gap: 6, fontSize: 12.5 }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontWeight: 600 }}>
                  <input
                    type="checkbox"
                    checked={draft.rename_all_matching}
                    onChange={(e) => setDraft({ ...draft, rename_all_matching: e.target.checked })}
                  />
                  Rename all existing &ldquo;{origClean}&rdquo; transactions to &ldquo;{draft.merchant_clean}&rdquo;
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                  <input
                    type="checkbox"
                    checked={draft.create_rename_rule}
                    onChange={(e) => setDraft({ ...draft, create_rename_rule: e.target.checked })}
                  />
                  Also save a Merchant Renaming Rule for future imports &amp; Plaid syncs
                </label>
              </div>
            )}

            <div className="form-grid-2">
              <div className="field">
                <label>Date</label>
                <input
                  type="date"
                  className="input mono"
                  value={draft.tx_date}
                  onChange={(e) => setDraft({ ...draft, tx_date: e.target.value })}
                />
              </div>
              <div className="field">
                <label>{tx.is_split_group ? 'Total Amount ($)' : 'Signed Amount ($)'}</label>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  value={tx.is_split_group ? parentTotal : draft.amount}
                  disabled={Boolean(tx.is_split_group)}
                  onChange={(e) => setDraft({ ...draft, amount: e.target.value })}
                />
              </div>
            </div>

            <div className="field">
              <label>Account</label>
              <AccountPicker
                accounts={accounts}
                value={draft.account_id ? String(draft.account_id) : ''}
                allowClear={false}
                placeholder="Select Account"
                onChange={(val) => setDraft({ ...draft, account_id: val })}
              />
            </div>

            <div className="field">
              <label>Top Bill / Subscription Link</label>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <select
                  className="select"
                  style={{ flex: 1, minWidth: 0 }}
                  value={draft.bill_mode}
                  onChange={(e) => setDraft({ ...draft, bill_mode: e.target.value })}
                >
                  <option value="none">Everyday Category Transaction</option>
                  <option value="adhoc">★ One-off Top Bill / Sub</option>
                  {bills.length > 0 && (
                    <optgroup label="Link Recurring Bill / Sub">
                      {bills.map((b) => (
                        <option key={b.id} value={`bill:${b.id}`}>★ {b.name}</option>
                      ))}
                    </optgroup>
                  )}
                </select>
                {tx.amount < 0 && draft.bill_mode === 'none' && (
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    style={{ flexShrink: 0 }}
                    onClick={handleCreateRecurringBillFromTx}
                    title="Create a recurring monthly Top Bill from this transaction"
                  >
                    + Recurring
                  </button>
                )}
              </div>
            </div>

            <div className="form-grid">
              <div className="field">
                <label>Tags (Comma-separated)</label>
                <input
                  className="input"
                  placeholder="e.g. vacation, reimbursable"
                  value={draft.tags}
                  onChange={(e) => setDraft({ ...draft, tags: e.target.value })}
                />
              </div>

              <div className="field">
                <label>Notes</label>
                <input
                  className="input"
                  placeholder="Household memo…"
                  value={draft.notes}
                  onChange={(e) => setDraft({ ...draft, notes: e.target.value })}
                />
              </div>
            </div>

            {/* Granular Hide & Transfer Controls (always Hide; transfers default to checked) */}
            <div style={{ padding: '11px 13px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12.5 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: '10px 12px' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={isTransferTx ? !draft.include_transfer_in_budget : draft.exclude_from_budget}
                    onChange={(e) => {
                      const hidden = e.target.checked;
                      if (isTransferTx) {
                        setDraft({ ...draft, include_transfer_in_budget: !hidden, exclude_from_budget: false });
                      } else {
                        setDraft({ ...draft, exclude_from_budget: hidden });
                      }
                    }}
                  />
                  Hide from Budget
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={isTransferTx ? !draft.include_transfer_in_reports : draft.exclude_from_reports}
                    onChange={(e) => {
                      const hidden = e.target.checked;
                      if (isTransferTx) {
                        setDraft({ ...draft, include_transfer_in_reports: !hidden, exclude_from_reports: false });
                      } else {
                        setDraft({ ...draft, exclude_from_reports: hidden });
                      }
                    }}
                  />
                  Hide from Reports
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={draft.is_transfer}
                    onChange={(e) => {
                      const checked = e.target.checked;
                      let nextCatId = draft.category_id;
                      if (checked) {
                        const allCats = categoriesTree?.categories || [];
                        const curCat = allCats.find((c) => String(c.id) === String(draft.category_id));
                        const isTransferCat = curCat && String(curCat.budget_bucket || '').toLowerCase() === 'transfer';
                        if (!isTransferCat) {
                          const defaultXfer =
                            allCats.find((c) => String(c.name || '').trim().toLowerCase() === 'transfer') ||
                            allCats.find((c) => String(c.budget_bucket || '').toLowerCase() === 'transfer');
                          if (defaultXfer) nextCatId = String(defaultXfer.id);
                        }
                      }
                      setDraft({
                        ...draft,
                        is_transfer: checked,
                        category_id: nextCatId,
                        ...(checked ? { include_transfer_in_budget: false, include_transfer_in_reports: false } : {}),
                      });
                    }}
                  />
                  ⇄ Mark as Transfer
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={draft.is_hidden}
                    onChange={(e) => setDraft({ ...draft, is_hidden: e.target.checked })}
                  />
                  Hide Completely
                </label>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={draft.is_pending}
                    onChange={(e) => setDraft({ ...draft, is_pending: e.target.checked })}
                  />
                  Pending (Unposted)
                </label>
              </div>
              {isTransferTx && (
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                  Transfers default to hidden — uncheck above to include in Budget or Reports.
                </div>
              )}
            </div>

            {/* Monarch Merchant History Card */}
            {merchantSummary && merchantSummary.tx_count > 0 && (
              <div style={{ padding: '10px 14px', borderRadius: 12, background: 'var(--bg-subtle)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, fontSize: 12.5 }}>
                <div>
                  <strong>History with {merchantSummary.merchant}:</strong>{' '}
                  <span className="num">{merchantSummary.tx_count}</span> tx ·{' '}
                  <span className="num">{formatMoney(Math.abs(merchantSummary.net_total))}</span> total (avg{' '}
                  <span className="num">{formatMoney(Math.abs(merchantSummary.avg_amount))}</span>)
                </div>
                {onFilterReportsByMerchant && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      onClose();
                      onFilterReportsByMerchant(merchantSummary.merchant);
                    }}
                  >
                    In Reports →
                  </button>
                )}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: 4 }}>
              <button type="button" className="btn btn-danger btn-sm" onClick={handleDelete}>
                Delete
              </button>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" onClick={onClose}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary">
                  Save Changes
                </button>
              </div>
            </div>
          </form>
        )}

        {/* TAB 2: SPLIT TRANSACTION */}
        {mode === 'split' && (
          <form onSubmit={handleCommitSplit} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <p style={{ fontSize: 12.5, color: 'var(--ink-secondary)' }}>
              Divide <strong className="num">{formatMoney(parentTotal)}</strong> across multiple categories (e.g., Groceries + Household Essentials). Original bank ID remains locked so Plaid/CSV never re-imports duplicates.
            </p>

            {splits.map((sp, idx) => (
              <div key={sp.id} style={{ padding: 12, borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'grid', gridTemplateColumns: '110px 1fr 1fr auto', gap: 8, alignItems: 'center' }}>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  value={sp.amount}
                  onChange={(e) => {
                    const next = [...splits];
                    next[idx] = { ...next[idx], amount: e.target.value };
                    setSplits(next);
                  }}
                  required
                />
                <CategoryPicker
                  categoriesTree={categoriesTree}
                  accounts={accounts}
                  categoryId={sp.category_id ? String(sp.category_id) : ''}
                  placeholder="Category…"
                  allowTransferAccounts={false}
                  showSuggestions={false}
                  onChange={({ category_id }) => {
                    const next = [...splits];
                    next[idx] = { ...next[idx], category_id };
                    setSplits(next);
                  }}
                />
                <input
                  className="input"
                  placeholder="Memo / item"
                  value={sp.notes}
                  onChange={(e) => {
                    const next = [...splits];
                    next[idx] = { ...next[idx], notes: e.target.value };
                    setSplits(next);
                  }}
                />
                {splits.length > 2 && (
                  <button
                    type="button"
                    className="btn btn-subtle btn-sm"
                    aria-label="Remove split line"
                    onClick={() => setSplits(splits.filter((item) => item.id !== sp.id))}
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 13 }}>
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() =>
                  setSplits([
                    ...splits,
                    { id: `sp-${Date.now()}-${splits.length + 1}`, amount: String(splitDiff), category_id: '', merchant_clean: origClean, notes: '', is_bill: 0 },
                  ])
                }
              >
                + Add Split Line
              </button>
              <span className={`num ${Math.abs(splitDiff) <= 0.02 ? 'amt-positive' : 'amt-over'}`} style={{ fontWeight: 700 }}>
                {Math.abs(splitDiff) <= 0.02 ? '✓ Balanced ($0.00 left)' : `Remaining: ${formatMoney(splitDiff)}`}
              </span>
            </div>

            <div style={{ display: 'flex', justifyContent: isSplitTx ? 'space-between' : 'flex-end', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              {isSplitTx && (
                <button type="button" className="btn btn-danger btn-sm" onClick={handleUnsplit}>
                  Unsplit &amp; Restore Original
                </button>
              )}
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" onClick={onClose}>Cancel</button>
                <button type="submit" className="btn btn-primary" disabled={Math.abs(splitDiff) > 0.02}>
                  {isSplitTx ? 'Save Splits' : 'Confirm Split'}
                </button>
              </div>
            </div>
          </form>
        )}

        {/* TAB 3: CREATE AUTOMATION & RENAMING RULE */}
        {mode === 'rule' && (
          <form onSubmit={handleSaveRule} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="form-grid">
              <div className="field">
                <label>Match Type</label>
                <select
                  className="select"
                  value={ruleDraft.match_type}
                  onChange={(e) => {
                    const nextType = e.target.value;
                    const next = { ...ruleDraft, match_type: nextType };
                    setRuleDraft(next);
                    refreshRulePreview(next);
                  }}
                >
                  <option value="contains">Contains</option>
                  <option value="exact">Exact Match</option>
                  <option value="regex">Regex (Advanced)</option>
                </select>
              </div>
              <div className="field">
                <label>
                  {ruleDraft.match_type === 'exact'
                    ? 'Merchant Equals'
                    : ruleDraft.match_type === 'regex'
                      ? 'Merchant Regex'
                      : 'Merchant Contains'}
                </label>
                <input
                  className={`input ${ruleDraft.match_type === 'regex' ? 'mono' : ''}`}
                  placeholder={ruleDraft.match_type === 'contains' ? 'e.g. starbucks, dunkin (comma-separated)' : undefined}
                  value={ruleDraft.match_merchant_regex}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, match_merchant_regex: e.target.value })}
                  onBlur={() => refreshRulePreview(ruleDraft)}
                  required
                />
              </div>
              <div className="field">
                <label>Direction</label>
                <select
                  className="select"
                  value={ruleDraft.direction || 'any'}
                  onChange={(e) => {
                    const next = { ...ruleDraft, direction: e.target.value };
                    setRuleDraft(next);
                    refreshRulePreview(next);
                  }}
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
                  value={ruleDraft.exclude_merchant_contains}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, exclude_merchant_contains: e.target.value })}
                  onBlur={() => refreshRulePreview(ruleDraft)}
                />
              </div>
              <div className="field">
                <label>Match Account (Optional)</label>
                <AccountPicker
                  accounts={accounts}
                  value={ruleDraft.match_account_id}
                  placeholder="Any Account"
                  onChange={(val) => {
                    const next = { ...ruleDraft, match_account_id: val };
                    setRuleDraft(next);
                    refreshRulePreview(next);
                  }}
                />
              </div>
              <RuleAmountFields
                amountOp={ruleDraft.amount_op}
                amountVal={ruleDraft.amount_val}
                amountMax={ruleDraft.amount_max}
                onChange={(patch) => {
                  const next = { ...ruleDraft, ...patch };
                  setRuleDraft(next);
                  refreshRulePreview(next);
                }}
                onBlur={() => refreshRulePreview(ruleDraft)}
              />
              <div className="field">
                <label>Rename Merchant To</label>
                <input
                  className="input"
                  value={ruleDraft.set_merchant}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, set_merchant: e.target.value })}
                />
              </div>
              <div className="field">
                <label>Set Category</label>
                <CategoryPicker
                  categoriesTree={categoriesTree}
                  accounts={accounts}
                  categoryId={ruleDraft.set_category_id ? String(ruleDraft.set_category_id) : ''}
                  placeholder="Leave unchanged"
                  allowTransferAccounts={false}
                  txContext={{
                    id: tx.id,
                    merchant_raw: tx.merchant_raw,
                    merchant_clean: ruleDraft.set_merchant || origClean,
                    amount: tx.amount,
                    account_id: tx.account_id,
                  }}
                  onChange={({ category_id }) =>
                    setRuleDraft({ ...ruleDraft, set_category_id: category_id })
                  }
                />
              </div>
              <div className="field">
                <label>Link Recurring Bill / Sub</label>
                <select
                  className="select"
                  value={ruleDraft.set_bill_id}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, set_bill_id: e.target.value })}
                >
                  <option value="">None</option>
                  {bills.map((b) => (
                    <option key={b.id} value={b.id}>{b.name}</option>
                  ))}
                </select>
              </div>
            </div>

            <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', fontSize: 12.5 }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <input
                  type="checkbox"
                  checked={ruleDraft.set_is_reviewed}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, set_is_reviewed: e.target.checked })}
                />
                Auto-mark Reviewed
              </label>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <input
                  type="checkbox"
                  checked={ruleDraft.set_exclude_from_budget}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, set_exclude_from_budget: e.target.checked })}
                />
                Hide from Budget
              </label>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <input
                  type="checkbox"
                  checked={ruleDraft.set_exclude_from_reports}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, set_exclude_from_reports: e.target.checked })}
                />
                Hide from Reports
              </label>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <input
                  type="checkbox"
                  checked={ruleDraft.apply_now}
                  onChange={(e) => setRuleDraft({ ...ruleDraft, apply_now: e.target.checked })}
                />
                Apply to existing rows now
              </label>
            </div>

            <RuleMatchPreviewList preview={rulePreview} />

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" className="btn btn-subtle" onClick={onClose}>Cancel</button>
              <button type="submit" className="btn btn-primary">Save Rule</button>
            </div>
          </form>
        )}
    </SheetModal>
  );
}
