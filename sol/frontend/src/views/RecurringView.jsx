import { useState } from 'react';
import { api, formatMoney } from '../api';
import { getCategoryIcon } from '../categoryMeta';
import CategoryPicker from '../components/CategoryPicker';
import { useConfirm } from '../components/ConfirmDialog';
import SheetModal from '../components/SheetModal';

function formatDateShort(iso) {
  if (!iso) return '';
  const dt = new Date(`${iso.slice(0, 10)}T12:00:00`);
  return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatDateMonthDay(iso) {
  if (!iso) return '';
  const dt = new Date(`${iso.slice(0, 10)}T12:00:00`);
  return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

function emptyDraft() {
  const today = new Date().toISOString().slice(0, 10);
  return {
    id: null,
    name: '',
    expected_amount: '',
    frequency: 'monthly', // 'weekly' | 'monthly' | 'yearly' | 'custom_dates'
    interval_count: '1',
    due_day: String(new Date().getDate()),
    anchor_date: today,
    custom_dates: [],
    pending_custom_date: today,
    is_subscription: 0,
    category_id: '',
    account_id: '',
    transfer_account_id: '',
    match_merchant_regex: '',
    is_transfer: false,
    exclude_from_budget: false,
    exclude_from_reports: false,
    include_transfer_in_budget: false,
    include_transfer_in_reports: false,
  };
}

export default function RecurringView({
  month,
  budget,
  categoriesTree,
  accounts = [],
  onRefresh,
  onNavigate,
  notify,
}) {
  const confirm = useConfirm();
  const [filter, setFilter] = useState('all'); // 'all' | 'this_month' | 'bills' | 'subs'
  const [draft, setDraft] = useState(null);
  const [saving, setSaving] = useState(false);

  const allRecurring = budget?.bills_section?.all_recurring || budget?.bills_section?.items || [];
  const thisMonthItems = budget?.bills_section?.items || [];
  const wf = budget?.waterfall || {};
  const monthlyAvg = budget?.bills_section?.monthly_average_total ?? wf.planned_bills_total ?? 0;

  const visibleItems = allRecurring.filter((item) => {
    if (filter === 'this_month') return item.occurs_this_month || item.matched_tx_count > 0;
    if (filter === 'bills') return !item.is_subscription;
    if (filter === 'subs') return Boolean(item.is_subscription);
    return true;
  });

  const paidCount = thisMonthItems.filter((b) => b.is_paid).length;

  function openEdit(item) {
    const today = new Date().toISOString().slice(0, 10);
    setDraft({
      id: item.id,
      name: item.name || '',
      expected_amount: String(item.expected_amount ?? ''),
      frequency: item.frequency || 'monthly',
      interval_count: String(item.interval_count || 1),
      due_day: String(item.due_day || 1),
      anchor_date: item.anchor_date || today,
      custom_dates: Array.isArray(item.custom_dates) ? [...item.custom_dates] : [],
      pending_custom_date: today,
      is_subscription: item.is_subscription ? 1 : 0,
      category_id: item.category_id ? String(item.category_id) : '',
      account_id: item.account_id ? String(item.account_id) : '',
      transfer_account_id: item.transfer_account_id ? String(item.transfer_account_id) : '',
      match_merchant_regex: item.match_merchant_regex || '',
      is_transfer: Boolean(item.transfer_account_id || item.is_transfer_bill || item.include_transfer_in_budget || item.include_transfer_in_reports),
      exclude_from_budget: Boolean(item.exclude_from_budget),
      exclude_from_reports: Boolean(item.exclude_from_reports),
      include_transfer_in_budget: Boolean(item.include_transfer_in_budget),
      include_transfer_in_reports: Boolean(item.include_transfer_in_reports),
    });
  }

  function addCustomDate() {
    if (!draft?.pending_custom_date) return;
    const d = draft.pending_custom_date.slice(0, 10);
    if (!d) return;
    const next = Array.from(new Set([...(draft.custom_dates || []), d])).sort();
    setDraft({ ...draft, custom_dates: next });
  }

  function removeCustomDate(dt) {
    setDraft({ ...draft, custom_dates: (draft.custom_dates || []).filter((x) => x !== dt) });
  }

  async function handleSave(e) {
    e.preventDefault();
    if (!draft || !draft.name.trim()) return;
    const amt = parseFloat(draft.expected_amount || '0');
    if (Number.isNaN(amt) || amt <= 0) {
      notify('Enter an amount greater than $0.');
      return;
    }
    if (draft.frequency === 'custom_dates' && (!draft.custom_dates || draft.custom_dates.length === 0)) {
      notify('Add at least one occurrence date.');
      return;
    }

    const derivedDueDay =
      draft.frequency === 'monthly' && Number(draft.interval_count) === 1
        ? Math.min(31, Math.max(1, Number(draft.due_day || 1)))
        : draft.anchor_date
          ? Number(draft.anchor_date.slice(8, 10)) || 1
          : 1;

    const payload = {
      name: draft.name.trim(),
      expected_amount: amt,
      frequency: draft.frequency,
      interval_count: Math.max(1, Number(draft.interval_count || 1)),
      due_day: derivedDueDay,
      anchor_date: draft.frequency === 'custom_dates' ? null : draft.anchor_date || null,
      custom_dates: draft.frequency === 'custom_dates' ? draft.custom_dates : [],
      is_subscription: Number(draft.is_subscription),
      category_id: draft.category_id ? Number(draft.category_id) : null,
      clear_category: !draft.category_id,
      account_id: draft.account_id ? Number(draft.account_id) : null,
      clear_account: !draft.account_id,
      transfer_account_id: draft.transfer_account_id ? Number(draft.transfer_account_id) : null,
      clear_transfer_account: !draft.transfer_account_id,
      match_merchant_regex: draft.match_merchant_regex.trim() || null,
      exclude_from_budget: draft.exclude_from_budget ? 1 : 0,
      exclude_from_reports: draft.exclude_from_reports ? 1 : 0,
      include_transfer_in_budget: draft.include_transfer_in_budget ? 1 : 0,
      include_transfer_in_reports: draft.include_transfer_in_reports ? 1 : 0,
    };

    setSaving(true);
    try {
      if (draft.id) {
        await api.updateBill(draft.id, {
          ...payload,
          clear_category: !draft.category_id,
          clear_account: !draft.account_id,
        });
        notify(`Updated "${payload.name}"`);
      } else {
        await api.createBill({ ...payload, apply_retroactive: true });
        notify(`Added recurring "${payload.name}"`);
      }
      setDraft(null);
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete() {
    if (!draft?.id) return;
    const ok = await confirm({
      title: `Delete "${draft.name}"?`,
      message: 'This removes the recurring schedule. Past transactions remain in your ledger.',
      confirmLabel: 'Delete',
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteBill(draft.id);
      setDraft(null);
      notify(`Deleted "${draft.name}"`);
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Compact KPI Strip */}
      <div className="kpi-strip" style={{ gridTemplateColumns: 'repeat(3, minmax(0, 1fr))' }}>
        <div className="kpi-cell">
          <span className="kpi-label">Due ({month.slice(5)})</span>
          <span className="kpi-value num">{formatMoney(wf.effective_bills_total || 0, { decimals: 0 })}</span>
          <span className="kpi-meta">{paidCount}/{thisMonthItems.length} paid</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Remaining</span>
          <span className="kpi-value num">{formatMoney(wf.remaining_unpaid_bills || 0, { decimals: 0 })}</span>
          <span className="kpi-meta">Paid {formatMoney(wf.actual_bills_paid || 0, { decimals: 0 })}</span>
        </div>
        <div className="kpi-cell">
          <span className="kpi-label">Monthly Avg</span>
          <span className="kpi-value num">{formatMoney(monthlyAvg, { decimals: 0 })}</span>
          <span className="kpi-meta">{allRecurring.length} active</span>
        </div>
      </div>

      {/* Filter Pill Rail + Add Button */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
        <div className="pill-rail">
          {[
            ['all', `All (${allRecurring.length})`],
            ['this_month', `This Month (${thisMonthItems.length})`],
            ['bills', 'Bills'],
            ['subs', 'Subscriptions'],
          ].map(([k, lbl]) => (
            <button
              key={k}
              type="button"
              className={`filter-pill ${filter === k ? 'active' : ''}`}
              onClick={() => setFilter(k)}
            >
              {lbl}
            </button>
          ))}
        </div>

        <button
          type="button"
          className="btn btn-primary btn-sm"
          style={{ borderRadius: 999, flexShrink: 0 }}
          onClick={() => setDraft(emptyDraft())}
        >
          + Add
        </button>
      </div>

      {/* Recurring Items List */}
      <section className="panel">
        {visibleItems.length === 0 ? (
          <div className="panel-body" style={{ textAlign: 'center', padding: 36 }}>
            <div style={{ fontWeight: 700, fontSize: 15 }}>No recurring items here yet</div>
            <p style={{ fontSize: 13, color: 'var(--ink-secondary)', margin: '6px auto 14px', maxWidth: 360 }}>
              Track bills and subscriptions on any schedule — weekly, every few weeks, monthly, quarterly, yearly, or specific dates.
            </p>
            <button type="button" className="btn btn-primary btn-sm" onClick={() => setDraft(emptyDraft())}>
              + Add Recurring
            </button>
          </div>
        ) : (
          visibleItems.map((item) => {
            const occs = item.occurrences_in_month || [];
            const icon = getCategoryIcon(item.category_name || item.name, item.category_group_name || '', item.category_icon);
            return (
              <div
                key={item.id}
                className="tx-feed-row"
                style={{ padding: '12px 16px' }}
                onClick={() => openEdit(item)}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0, flex: 1 }}>
                  <span
                    className="squircle-sm"
                    style={{
                      background: item.is_paid
                        ? 'var(--accent-income-soft)'
                        : item.occurs_this_month
                          ? 'var(--accent-sol-soft)'
                          : 'var(--bg-subtle)',
                      color: item.is_paid ? 'var(--accent-income)' : undefined,
                      fontWeight: 800,
                    }}
                  >
                    {item.is_paid ? '✓' : icon}
                  </span>
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                      <span style={{ fontWeight: 700, fontSize: 14, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {item.name}
                      </span>
                      <span className="badge badge-neutral" style={{ fontSize: 10.5, padding: '1.5px 7px' }}>
                        {item.occurrence_label || 'Monthly'}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 1 }}>
                      {occs.length > 0 ? (
                        <>
                          Due {occs.map(formatDateMonthDay).join(', ')}
                          {item.is_paid ? ' · Paid' : ''}
                        </>
                      ) : item.next_due_date ? (
                        <>Next: {formatDateShort(item.next_due_date)}</>
                      ) : (
                        <>No upcoming dates</>
                      )}
                      {item.category_name ? ` · ${item.category_name}` : ''}
                    </div>
                  </div>
                </div>

                <div style={{ textAlign: 'right', flexShrink: 0 }}>
                  <div className={`num ${item.is_paid ? 'amt-positive' : ''}`} style={{ fontWeight: 750, fontSize: 14.5 }}>
                    {formatMoney(occs.length > 1 ? item.planned_amount : item.expected_amount)}
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                    {occs.length > 1
                      ? `${occs.length}× ${formatMoney(item.expected_amount, { decimals: 0 })}`
                      : item.occurs_this_month
                        ? item.is_paid
                          ? 'Paid'
                          : 'Due'
                        : `${formatMoney(item.monthly_equivalent, { decimals: 0 })}/mo avg`}
                  </div>
                </div>
              </div>
            );
          })
        )}
      </section>

      {onNavigate && (
        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <button
            type="button"
            className="btn btn-subtle btn-sm"
            onClick={() => onNavigate('transactions', { bucket: 'bills' })}
          >
            View Recurring Transactions →
          </button>
        </div>
      )}

      {/* Add / Edit Recurring Sheet with Full Occurrence Picker */}
      {draft && (
        <SheetModal
          title={draft.id ? 'Edit Recurring' : 'New Recurring'}
          maxWidth={520}
          onClose={() => setDraft(null)}
        >
          <form onSubmit={handleSave} className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div className="form-grid">
              <div className="field">
                <label>Name</label>
                <input
                  className="input"
                  placeholder="e.g. Mortgage, Car Insurance, Lawn Care"
                  value={draft.name}
                  onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                  required
                />
              </div>
              <div className="field">
                <label>Amount per Occurrence ($)</label>
                <input
                  type="number"
                  step="0.01"
                  className="input num"
                  placeholder="150.00"
                  value={draft.expected_amount}
                  onChange={(e) => setDraft({ ...draft, expected_amount: e.target.value })}
                  required
                />
              </div>
            </div>

            {/* Occurrence Frequency Picker */}
            <div className="field">
              <label>Occurrence</label>
              <div className="pill-rail">
                {[
                  ['weekly', 'Weeks'],
                  ['monthly', 'Months'],
                  ['yearly', 'Years'],
                  ['custom_dates', 'Pick Dates'],
                ].map(([val, lbl]) => (
                  <button
                    key={val}
                    type="button"
                    className={`filter-pill ${draft.frequency === val ? 'active' : ''}`}
                    onClick={() => setDraft({ ...draft, frequency: val })}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            </div>

            {draft.frequency !== 'custom_dates' ? (
              <div className="form-grid">
                <div className="field">
                  <label>
                    Every how many {draft.frequency === 'weekly' ? 'week(s)' : draft.frequency === 'yearly' ? 'year(s)' : 'month(s)'}?
                  </label>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>Every</span>
                    <input
                      type="number"
                      min="1"
                      max="60"
                      className="input num"
                      style={{ width: 76 }}
                      value={draft.interval_count}
                      onChange={(e) => setDraft({ ...draft, interval_count: e.target.value })}
                    />
                    <span style={{ fontSize: 13, color: 'var(--ink-secondary)' }}>
                      {draft.frequency === 'weekly'
                        ? Number(draft.interval_count) === 1 ? 'week' : 'weeks'
                        : draft.frequency === 'yearly'
                          ? Number(draft.interval_count) === 1 ? 'year' : 'years'
                          : Number(draft.interval_count) === 1 ? 'month' : 'months'}
                    </span>
                  </div>
                </div>

                {draft.frequency === 'monthly' && Number(draft.interval_count) === 1 ? (
                  <div className="field">
                    <label>Day of Month</label>
                    <input
                      type="number"
                      min="1"
                      max="31"
                      className="input num"
                      value={draft.due_day}
                      onChange={(e) => setDraft({ ...draft, due_day: e.target.value })}
                    />
                  </div>
                ) : (
                  <div className="field">
                    <label>Starting / Next Due Date</label>
                    <input
                      type="date"
                      className="input mono"
                      value={draft.anchor_date}
                      onChange={(e) => setDraft({ ...draft, anchor_date: e.target.value })}
                      required
                    />
                  </div>
                )}
              </div>
            ) : (
              <div className="field">
                <label>Pick Specific Dates</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    type="date"
                    className="input mono"
                    style={{ flex: 1 }}
                    value={draft.pending_custom_date}
                    onChange={(e) => setDraft({ ...draft, pending_custom_date: e.target.value })}
                  />
                  <button type="button" className="btn btn-sm" onClick={addCustomDate}>
                    + Add Date
                  </button>
                </div>
                {draft.custom_dates.length > 0 ? (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                    {draft.custom_dates.map((dt) => (
                      <button
                        key={dt}
                        type="button"
                        className="filter-pill active"
                        style={{ padding: '4px 10px', fontSize: 12 }}
                        onClick={() => removeCustomDate(dt)}
                        title="Tap to remove date"
                      >
                        {formatDateShort(dt)} ✕
                      </button>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 4 }}>
                    Pick dates above and tap &ldquo;+ Add Date&rdquo; (e.g. Apr 15 and Oct 15 for semi-annual property tax).
                  </div>
                )}
              </div>
            )}

            <div className="form-grid">
              <div className="field">
                <label>Type</label>
                <select
                  className="select"
                  value={draft.is_subscription}
                  onChange={(e) => setDraft({ ...draft, is_subscription: Number(e.target.value) })}
                >
                  <option value={0}>Bill</option>
                  <option value={1}>Subscription</option>
                </select>
              </div>
              <div className="field">
                <label>Category</label>
                <CategoryPicker
                  categoriesTree={categoriesTree}
                  accounts={accounts}
                  excludeAccountId={draft.account_id}
                  categoryId={draft.category_id}
                  transferAccountId={draft.transfer_account_id}
                  placeholder="None"
                  txContext={{
                    name: draft.name,
                    merchant_raw: draft.match_merchant_regex || draft.name,
                    amount: draft.expected_amount ? -Math.abs(Number(draft.expected_amount)) : undefined,
                    account_id: draft.account_id || undefined,
                  }}
                  onChange={({ category_id, transfer_account_id, is_transfer }) =>
                    setDraft({
                      ...draft,
                      category_id,
                      transfer_account_id,
                      is_transfer,
                      ...(is_transfer
                        ? { include_transfer_in_budget: false, include_transfer_in_reports: false, exclude_from_budget: false, exclude_from_reports: false }
                        : {}),
                    })
                  }
                />
              </div>
              <div className="field">
                <label>Account</label>
                <select
                  className="select"
                  value={draft.account_id}
                  onChange={(e) => setDraft({ ...draft, account_id: e.target.value })}
                >
                  <option value="">Any Account</option>
                  {accounts.map((a) => (
                    <option key={a.id} value={a.id}>{a.name}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label>Auto-Match Text / Regex</label>
                <input
                  className="input mono"
                  placeholder="e.g. NETFLIX|GEICO"
                  value={draft.match_merchant_regex}
                  onChange={(e) => setDraft({ ...draft, match_merchant_regex: e.target.value })}
                />
              </div>
            </div>

            {/* Budget & Reports Visibility (unified with Transaction Inspector: always Hide; transfers default to checked) */}
            <div style={{ padding: '11px 13px', borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', display: 'flex', flexDirection: 'column', gap: 8, fontSize: 12.5 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: '10px 12px' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={draft.is_transfer ? !draft.include_transfer_in_budget : Boolean(draft.exclude_from_budget)}
                    onChange={(e) => {
                      const hidden = e.target.checked;
                      if (draft.is_transfer) {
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
                    checked={draft.is_transfer ? !draft.include_transfer_in_reports : Boolean(draft.exclude_from_reports)}
                    onChange={(e) => {
                      const hidden = e.target.checked;
                      if (draft.is_transfer) {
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
                    checked={Boolean(draft.is_transfer)}
                    onChange={(e) => {
                      const checked = e.target.checked;
                      setDraft({
                        ...draft,
                        is_transfer: checked,
                        ...(checked ? { include_transfer_in_budget: false, include_transfer_in_reports: false, exclude_from_budget: false, exclude_from_reports: false } : {}),
                      });
                    }}
                  />
                  ⇄ Mark as Transfer
                </label>
              </div>
              {draft.is_transfer && (
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                  Transfers default to hidden — uncheck above to include in Budget or Reports.
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', paddingTop: 6 }}>
              <div>
                {draft.id && (
                  <button type="button" className="btn btn-danger btn-sm" onClick={handleDelete}>
                    Delete
                  </button>
                )}
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                <button type="button" className="btn btn-subtle" onClick={() => setDraft(null)}>Cancel</button>
                <button type="submit" className="btn btn-primary" disabled={saving}>
                  {saving ? 'Saving…' : draft.id ? 'Save' : 'Add Recurring'}
                </button>
              </div>
            </div>
          </form>
        </SheetModal>
      )}
    </div>
  );
}
