import { useEffect, useMemo, useState } from 'react';
import { api, formatMoney } from '../api';
import { getCategoryIcon } from '../categoryMeta';
import AccountPicker from '../components/AccountPicker';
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

function localTodayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function emptyDraft() {
  const today = localTodayIso();
  return {
    id: null,
    name: '',
    expected_amount: '',
    frequency: 'monthly', // 'weekly' | 'monthly' | 'yearly' | 'custom_dates'
    interval_count: '1',
    due_day: String(new Date().getDate()),
    monthly_days: [new Date().getDate()],
    anchor_date: '',
    start_date: '',
    end_date: '',
    custom_dates: [],
    custom_dates_repeat: 'none', // 'none' | 'yearly' | 'monthly'
    pending_custom_date: today,
    is_subscription: 0,
    flow_type: 'expense', // 'expense' | 'income'
    category_id: '',
    account_id: '',
    transfer_account_id: '',
    match_merchant_regex: '',
    min_amount: '',
    max_amount: '',
    exclude_merchant_contains: '',
    auto_mark_reviewed: false,
    is_autopay: true,
    is_transfer: false,
    is_skipped: false,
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
  const [viewMode, setViewMode] = useState('list'); // 'list' | 'calendar'
  const [filter, setFilter] = useState('all'); // 'all' | 'this_month' | 'bills' | 'subs' | 'income'
  const [selectedDay, setSelectedDay] = useState('');
  const [draft, setDraft] = useState(null);
  const [saving, setSaving] = useState(false);
  const [suggestions, setSuggestions] = useState([]);
  const [showGuardrails, setShowGuardrails] = useState(false);
  const [collapsedGroups, setCollapsedGroups] = useState(() => new Set());

  function toggleGroupCollapse(billId, e) {
    if (e) e.stopPropagation();
    setCollapsedGroups((prev) => {
      const next = new Set(prev);
      if (next.has(billId)) next.delete(billId);
      else next.add(billId);
      return next;
    });
  }

  async function loadSuggestions() {
    try {
      const res = await api.getBillSuggestions();
      setSuggestions(Array.isArray(res?.suggestions) ? res.suggestions : []);
    } catch {
      setSuggestions([]);
    }
  }

  const allRecurring = budget?.bills_section?.all_recurring || budget?.bills_section?.items || [];
  const allRecurringTiles = budget?.bills_section?.all_recurring_tiles || [];
  const thisMonthItems = budget?.bills_section?.items || [];
  const wf = budget?.waterfall || {};
  const monthlyAvg = budget?.bills_section?.monthly_average_total ?? wf.planned_bills_total ?? 0;

  const tilesByBillId = useMemo(() => {
    const map = {};
    for (const tile of allRecurringTiles) {
      if (!map[tile.id]) map[tile.id] = [];
      map[tile.id].push(tile);
    }
    return map;
  }, [allRecurringTiles]);

  useEffect(() => {
    loadSuggestions();
  }, [allRecurring.length]);

  const visibleItems = allRecurring.filter((item) => {
    const isInc = (item.flow_type || 'expense') === 'income';
    if (filter === 'this_month') return item.occurs_this_month || item.matched_tx_count > 0;
    if (filter === 'bills') return !isInc && !item.is_subscription;
    if (filter === 'subs') return !isInc && Boolean(item.is_subscription);
    if (filter === 'income') return isInc;
    return true;
  });

  const paidCount = thisMonthItems.filter((b) => b.is_paid).length;

  // Build calendar cells for active YYYY-MM
  const calendarData = useMemo(() => {
    const [yStr, mStr] = String(month || localTodayIso().slice(0, 7)).split('-');
    const year = Number(yStr) || new Date().getFullYear();
    const monIdx = (Number(mStr) || 1) - 1;
    const firstDow = new Date(year, monIdx, 1).getDay();
    const daysInMonth = new Date(year, monIdx + 1, 0).getDate();
    const byDate = {};
    for (const item of visibleItems) {
      const occs = item.occurrences_in_month || [];
      for (const dt of occs) {
        const key = String(dt).slice(0, 10);
        if (!byDate[key]) byDate[key] = [];
        byDate[key].push(item);
      }
    }
    const cells = [];
    for (let i = 0; i < firstDow; i += 1) cells.push(null);
    for (let d = 1; d <= daysInMonth; d += 1) {
      const iso = `${year}-${String(monIdx + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
      cells.push({ day: d, iso, items: byDate[iso] || [] });
    }
    return { cells, byDate };
  }, [month, visibleItems]);

  const todayIso = localTodayIso();
  const activeDayIso = useMemo(() => {
    if (selectedDay && selectedDay.startsWith(month)) return selectedDay;
    if (todayIso.startsWith(month)) return todayIso;
    const firstWithItems = calendarData.cells.find((c) => c && c.items.length > 0);
    return firstWithItems ? firstWithItems.iso : `${month}-01`;
  }, [selectedDay, month, todayIso, calendarData.cells]);

  const selectedDayItems = calendarData.byDate[activeDayIso] || [];

  async function handleToggleSkip(item, e) {
    if (e) e.stopPropagation();
    const nextSkip = !item.is_skipped;
    try {
      await api.skipBillMonth(item.id, { month, skip: nextSkip });
      notify(nextSkip ? `Skipped "${item.name}" for ${month}` : `Restored "${item.name}" for ${month}`);
      if (draft && draft.id === item.id) {
        setDraft({ ...draft, is_skipped: nextSkip });
      }
      if (onRefresh) await onRefresh();
    } catch (err) {
      notify(err.message || 'Could not update skip status');
    }
  }

  function openEdit(item) {
    const today = localTodayIso();
    setDraft({
      id: item.id,
      name: item.name || '',
      expected_amount: String(item.expected_amount ?? ''),
      frequency: item.frequency || 'monthly',
      interval_count: String(item.interval_count || 1),
      due_day: String(item.due_day || 1),
      monthly_days:
        Array.isArray(item.monthly_days) && item.monthly_days.length > 0
          ? [...item.monthly_days]
          : [Number(item.due_day || 1)],
      anchor_date: item.anchor_date || '',
      start_date: item.start_date || '',
      end_date: item.end_date || '',
      custom_dates: Array.isArray(item.custom_dates) ? [...item.custom_dates] : [],
      custom_dates_repeat: item.custom_dates_repeat || 'none',
      pending_custom_date: today,
      is_subscription: item.is_subscription ? 1 : 0,
      flow_type: item.flow_type === 'income' ? 'income' : 'expense',
      category_id: item.category_id ? String(item.category_id) : '',
      account_id: item.account_id ? String(item.account_id) : '',
      transfer_account_id: item.transfer_account_id ? String(item.transfer_account_id) : '',
      match_merchant_regex: item.match_merchant_regex || '',
      min_amount:
        item.min_amount !== null && item.min_amount !== undefined
          ? String(Math.abs(Number(item.min_amount)))
          : '',
      max_amount:
        item.max_amount !== null && item.max_amount !== undefined
          ? String(Math.abs(Number(item.max_amount)))
          : '',
      exclude_merchant_contains: item.exclude_merchant_contains || '',
      auto_mark_reviewed: Boolean(item.auto_mark_reviewed),
      is_autopay: item.is_autopay !== undefined && item.is_autopay !== null ? Boolean(item.is_autopay) : true,
      is_transfer: Boolean(item.transfer_account_id || item.is_transfer_bill || item.include_transfer_in_budget || item.include_transfer_in_reports),
      is_skipped: Boolean(item.is_skipped),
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

    const sortedMonthlyDays =
      draft.frequency === 'monthly'
        ? Array.from(new Set((draft.monthly_days || []).map((d) => Number(d)).filter((d) => d >= 1 && d <= 31))).sort((a, b) => a - b)
        : [];
    if (draft.frequency === 'monthly' && sortedMonthlyDays.length === 0) {
      notify('Select at least one day of the month.');
      return;
    }

    const derivedDueDay =
      draft.frequency === 'monthly'
        ? sortedMonthlyDays[0] || Math.min(31, Math.max(1, Number(draft.due_day || 1)))
        : draft.anchor_date
          ? Number(draft.anchor_date.slice(8, 10)) || 1
          : Math.min(31, Math.max(1, Number(draft.due_day || 1)));

    const payload = {
      name: draft.name.trim(),
      expected_amount: amt,
      frequency: draft.frequency,
      interval_count: Math.max(1, Number(draft.interval_count || 1)),
      due_day: derivedDueDay,
      monthly_days: draft.frequency === 'monthly' ? sortedMonthlyDays : [],
      anchor_date: draft.frequency === 'custom_dates' ? null : (draft.anchor_date || null),
      start_date: draft.start_date || null,
      clear_start_date: !draft.start_date,
      end_date: draft.end_date || null,
      clear_end_date: !draft.end_date,
      custom_dates: draft.frequency === 'custom_dates' ? draft.custom_dates : [],
      custom_dates_repeat: draft.frequency === 'custom_dates' ? (draft.custom_dates_repeat || 'none') : 'none',
      is_subscription: draft.flow_type === 'income' ? 0 : Number(draft.is_subscription),
      flow_type: draft.flow_type === 'income' ? 'income' : 'expense',
      category_id: draft.category_id ? Number(draft.category_id) : null,
      clear_category: !draft.category_id,
      account_id: draft.account_id ? Number(draft.account_id) : null,
      clear_account: !draft.account_id,
      transfer_account_id: draft.transfer_account_id ? Number(draft.transfer_account_id) : null,
      clear_transfer_account: !draft.transfer_account_id,
      match_merchant_regex: draft.match_merchant_regex.trim() || null,
      min_amount: draft.min_amount !== '' ? Math.abs(Number(draft.min_amount)) : null,
      max_amount: draft.max_amount !== '' ? Math.abs(Number(draft.max_amount)) : null,
      clear_amount_bounds: draft.min_amount === '' && draft.max_amount === '',
      exclude_merchant_contains: (draft.exclude_merchant_contains || '').trim() || null,
      auto_mark_reviewed: draft.auto_mark_reviewed ? 1 : 0,
      is_autopay: draft.is_autopay ? 1 : 0,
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
      setShowGuardrails(false);
      await loadSuggestions();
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

      {/* Detected Recurring Suggestions ($0 Local Smart Pattern Discovery) */}
      {suggestions.length > 0 && (
        <section className="panel" style={{ padding: '12px 14px', display: 'flex', flexDirection: 'column', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
            <span style={{ fontSize: 12.5, fontWeight: 700, color: 'var(--ink-primary)' }}>
              Detected Recurring ({suggestions.length})
            </span>
            <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
              Auto-spotted from your transaction history
            </span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {suggestions.slice(0, 6).map((s) => {
              const detectedMonthlyDays =
                Array.isArray(s.monthly_days) && s.monthly_days.length > 0
                  ? s.monthly_days.map((d) => Number(d)).filter((d) => d >= 1 && d <= 31)
                  : [];
              const cadLabel =
                s.frequency === 'weekly'
                  ? s.interval_count === 2
                    ? 'Every 2 wks'
                    : 'Weekly'
                  : s.interval_count === 3
                    ? 'Quarterly'
                    : detectedMonthlyDays.length > 1
                      ? `Days ${detectedMonthlyDays.join(', ')}`
                      : `Day ${s.due_day}`;
              return (
                <div
                  key={s.suggestion_key}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 10,
                    padding: '8px 10px',
                    borderRadius: 10,
                    background: 'var(--bg-canvas)',
                    border: '1px solid var(--border-hairline)',
                    flexWrap: 'wrap',
                  }}
                >
                  <div style={{ minWidth: 0, flex: '1 1 180px' }}>
                    <div style={{ fontWeight: 600, fontSize: 13, color: 'var(--ink-primary)' }}>
                      {s.name}{' '}
                      <span className="num" style={{ color: s.flow_type === 'income' ? 'var(--accent-income)' : 'var(--ink-secondary)' }}>
                        {formatMoney(s.expected_amount)}
                      </span>
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                      {cadLabel} · {s.occurrence_count}x matches
                      {s.account_name ? ` · ${s.account_name}` : ''}
                      {s.category_name ? ` · ${s.category_name}` : ''}
                    </div>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        setShowGuardrails(false);
                        setDraft({
                          ...emptyDraft(),
                          name: s.name || '',
                          expected_amount: String(s.expected_amount || ''),
                          frequency: s.frequency || 'monthly',
                          interval_count: String(s.interval_count || 1),
                          due_day: String(detectedMonthlyDays[0] || s.due_day || 1),
                          monthly_days: detectedMonthlyDays.length > 0 ? detectedMonthlyDays : [Number(s.due_day || 1)],
                          anchor_date:
                            s.anchor_date ||
                            (s.frequency === 'weekly' || s.frequency === 'yearly' || Number(s.interval_count || 1) > 1
                              ? localTodayIso()
                              : ''),
                          is_subscription: s.is_subscription ? 1 : 0,
                          flow_type: s.flow_type === 'income' ? 'income' : 'expense',
                          category_id: s.category_id ? String(s.category_id) : '',
                          account_id: s.account_id ? String(s.account_id) : '',
                          match_merchant_regex: s.match_merchant_regex || '',
                        });
                      }}
                    >
                      + Add
                    </button>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      aria-label={`Dismiss ${s.name}`}
                      onClick={async () => {
                        try {
                          await api.dismissBillSuggestion(s.suggestion_key);
                          setSuggestions((prev) => prev.filter((x) => x.suggestion_key !== s.suggestion_key));
                        } catch (err) {
                          notify(err.message);
                        }
                      }}
                    >
                      ✕
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Filter Pill Rail + View Mode Toggle + Add Button */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div className="pill-rail">
          {[
            ['all', `All (${allRecurring.length})`],
            ['this_month', `This Month (${thisMonthItems.length})`],
            ['bills', 'Bills'],
            ['subs', 'Subscriptions'],
            ['income', 'Income'],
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

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
          <div
            style={{
              display: 'inline-flex',
              padding: 3,
              borderRadius: 999,
              border: '1px solid var(--border-hairline)',
              background: 'var(--bg-subtle)',
              gap: 2,
            }}
          >
            {[
              ['list', 'List'],
              ['calendar', 'Calendar'],
            ].map(([mode, lbl]) => (
              <button
                key={mode}
                type="button"
                onClick={() => setViewMode(mode)}
                style={{
                  border: 'none',
                  borderRadius: 999,
                  padding: '4px 10px',
                  fontSize: 12,
                  fontWeight: 700,
                  cursor: 'pointer',
                  background: viewMode === mode ? 'var(--bg-paper)' : 'transparent',
                  color: viewMode === mode ? 'var(--ink-primary)' : 'var(--ink-muted)',
                  boxShadow: viewMode === mode ? '0 1px 2px rgba(0,0,0,0.18)' : 'none',
                }}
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
      </div>

      {/* Calendar View */}
      {viewMode === 'calendar' ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <section className="panel">
            <div className="cal-weekdays">
              {['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].map((d) => (
                <div key={d}>{d}</div>
              ))}
            </div>
            <div className="cal-grid">
              {calendarData.cells.map((cell, idx) => {
                if (!cell) return <div key={`empty-${idx}`} className="cal-cell is-empty" />;
                const isToday = cell.iso === todayIso;
                const isSelected = cell.iso === activeDayIso;
                const activeDayTotal = cell.items
                  .filter((it) => !it.is_skipped)
                  .reduce((sum, it) => sum + Number(it.expected_amount || 0), 0);
                return (
                  <button
                    key={cell.iso}
                    type="button"
                    className={`cal-cell ${isToday ? 'is-today' : ''} ${isSelected ? 'is-selected' : ''}`}
                    onClick={() => setSelectedDay(cell.iso)}
                  >
                    <div className="cal-day-num">
                      <span>{cell.day}</span>
                      {cell.items.length > 0 && (
                        <span style={{ fontSize: 9.5, fontWeight: 700, color: 'var(--ink-muted)' }}>
                          {cell.items.length}
                        </span>
                      )}
                    </div>
                    {cell.items.length > 0 && (
                      <div className="cal-dots">
                        {cell.items.slice(0, 5).map((it) => (
                          <span
                            key={`${cell.iso}-${it.id}`}
                            className="cal-dot"
                            style={{
                              background: it.is_skipped
                                ? 'var(--ink-muted)'
                                : it.is_paid
                                  ? 'var(--accent-income)'
                                  : it.is_transfer_bill
                                    ? 'var(--accent-flex)'
                                    : 'var(--accent-sol)',
                              opacity: it.is_skipped ? 0.45 : 1,
                            }}
                          />
                        ))}
                      </div>
                    )}
                    {activeDayTotal > 0 && (
                      <div className="cal-amt num">
                        {formatMoney(activeDayTotal, { decimals: 0 })}
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          </section>

          {/* Selected Day Breakdown */}
          <section className="panel">
            <div className="panel-header" style={{ padding: '12px 16px' }}>
              <div>
                <h3 className="panel-title" style={{ fontSize: 14 }}>
                  {formatDateShort(activeDayIso)}
                </h3>
                <p className="panel-subtitle">
                  {selectedDayItems.length === 0
                    ? 'No recurring bills scheduled'
                    : `${selectedDayItems.length} scheduled item${selectedDayItems.length === 1 ? '' : 's'}`}
                </p>
              </div>
              <div style={{ display: 'flex', gap: 10, fontSize: 11, color: 'var(--ink-muted)', alignItems: 'center' }}>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span className="cal-dot" style={{ background: 'var(--accent-income)' }} /> Paid
                </span>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span className="cal-dot" style={{ background: 'var(--accent-sol)' }} /> Due
                </span>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                  <span className="cal-dot" style={{ background: 'var(--ink-muted)', opacity: 0.45 }} /> Skipped
                </span>
              </div>
            </div>
            {selectedDayItems.length > 0 && (
              <div>
                {selectedDayItems.map((item) => {
                  const icon = getCategoryIcon(item.category_name || item.name, item.category_group_name || '', item.category_icon);
                  return (
                    <div
                      key={`day-${item.id}`}
                      className="tx-feed-row"
                      style={{ padding: '11px 16px', opacity: item.is_skipped ? 0.6 : 1 }}
                      onClick={() => openEdit(item)}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flex: 1 }}>
                        <span
                          className="squircle-sm"
                          style={{
                            background: item.is_skipped
                              ? 'var(--bg-subtle)'
                              : item.is_paid
                                ? 'var(--accent-income-soft)'
                                : 'var(--accent-sol-soft)',
                            color: item.is_paid && !item.is_skipped ? 'var(--accent-income)' : undefined,
                            fontWeight: 800,
                          }}
                        >
                          {item.is_skipped ? '⏭' : item.is_paid ? '✓' : icon}
                        </span>
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                            <span style={{ fontWeight: 700, fontSize: 14, textDecoration: item.is_skipped ? 'line-through' : 'none' }}>
                              {item.name}
                            </span>
                            {item.is_skipped && (
                              <span className="badge badge-neutral" style={{ fontSize: 10.5 }}>Skipped</span>
                            )}
                          </div>
                          <div style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                            {item.transfer_account_name
                              ? `⇄ Transfer - ${item.transfer_account_name}`
                              : item.category_name || 'Uncategorized'}
                            {item.account_name ? ` · ${item.account_name}` : ''}
                          </div>
                        </div>
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                        {(!item.is_paid || item.is_skipped) && (
                          <button
                            type="button"
                            className="btn btn-subtle btn-sm"
                            style={{ padding: '4px 9px', fontSize: 11.5 }}
                            onClick={(e) => handleToggleSkip(item, e)}
                          >
                            {item.is_skipped ? 'Unskip' : 'Skip'}
                          </button>
                        )}
                        <div style={{ textAlign: 'right' }}>
                          <div
                            className={`num ${item.is_paid && !item.is_skipped ? 'amt-positive' : ''}`}
                            style={{ fontWeight: 750, fontSize: 14, textDecoration: item.is_skipped ? 'line-through' : 'none' }}
                          >
                            {formatMoney(item.expected_amount)}
                          </div>
                          <div style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                            {item.is_skipped ? 'Skipped' : item.is_paid ? 'Paid' : 'Due'}
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>
        </div>
      ) : (
        /* Recurring Items List */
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
              const subTiles = (tilesByBillId[item.id] || []).filter((t) => Boolean(t.occurrence_date));
              const hasMultiOccs = subTiles.length > 1;
              const isExpanded = hasMultiOccs && !collapsedGroups.has(item.id);
              const paidSubCount = subTiles.filter((t) => t.is_paid).length;
              const icon = getCategoryIcon(item.category_name || item.name, item.category_group_name || '', item.category_icon);
              return (
                <div key={item.id} style={{ borderBottom: '1px solid var(--border-hairline)' }}>
                  <div
                    className="tx-feed-row"
                    style={{ padding: '12px 16px', opacity: item.is_skipped ? 0.62 : 1, borderBottom: 'none' }}
                    onClick={() => openEdit(item)}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0, flex: 1 }}>
                      <span
                        className="squircle-sm"
                        style={{
                          background: item.is_skipped
                            ? 'var(--bg-subtle)'
                            : item.is_paid
                              ? 'var(--accent-income-soft)'
                              : item.occurs_this_month
                                ? 'var(--accent-sol-soft)'
                                : 'var(--bg-subtle)',
                          color: item.is_paid && !item.is_skipped ? 'var(--accent-income)' : undefined,
                          fontWeight: 800,
                        }}
                      >
                        {item.is_skipped ? '⏭' : item.is_paid ? '✓' : icon}
                      </span>
                      <div style={{ minWidth: 0, flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                          <span
                            style={{
                              fontWeight: 700,
                              fontSize: 14,
                              overflow: 'hidden',
                              textOverflow: 'ellipsis',
                              whiteSpace: 'nowrap',
                              textDecoration: item.is_skipped ? 'line-through' : 'none',
                            }}
                          >
                            {item.name}
                          </span>
                          <span className="badge badge-neutral" style={{ fontSize: 10.5, padding: '1.5px 7px' }}>
                            {item.occurrence_label || 'Monthly'}
                          </span>
                          {hasMultiOccs && (
                            <button
                              type="button"
                              aria-label={isExpanded ? `Collapse ${item.name} occurrences` : `Expand ${item.name} occurrences`}
                              onClick={(e) => toggleGroupCollapse(item.id, e)}
                              style={{
                                background: 'var(--bg-subtle)',
                                border: '1px solid var(--border-hairline)',
                                borderRadius: 999,
                                padding: '1px 7px',
                                fontSize: 11,
                                fontWeight: 700,
                                color: paidSubCount > 0 && !item.is_skipped ? 'var(--accent-income)' : 'var(--ink-secondary)',
                                cursor: 'pointer',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: 3,
                              }}
                            >
                              {paidSubCount}/{subTiles.length} paid {isExpanded ? '▾' : '▸'}
                            </button>
                          )}
                          {item.is_skipped && (
                            <span className="badge badge-neutral" style={{ fontSize: 10.5, padding: '1.5px 7px' }}>
                              Skipped ({month.slice(5)})
                            </span>
                          )}
                        </div>
                        <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 1 }}>
                          {occs.length > 0 ? (
                            <>
                              Due {occs.map(formatDateMonthDay).join(', ')}
                              {item.is_skipped ? ' · Skipped' : item.is_paid ? ' · Paid' : ''}
                            </>
                          ) : item.next_due_date ? (
                            <>Next: {formatDateShort(item.next_due_date)}</>
                          ) : (
                            <>No upcoming dates</>
                          )}
                          {item.transfer_account_name
                            ? ` · ⇄ Transfer - ${item.transfer_account_name}`
                            : item.category_name
                              ? ` · ${item.category_name}`
                              : ''}
                        </div>
                      </div>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                      {item.occurs_this_month && (!item.is_paid || item.is_skipped) && (
                        <button
                          type="button"
                          className="btn btn-subtle btn-sm"
                          style={{ padding: '4px 9px', fontSize: 11.5 }}
                          onClick={(e) => handleToggleSkip(item, e)}
                        >
                          {item.is_skipped ? 'Unskip' : 'Skip'}
                        </button>
                      )}
                      <div style={{ textAlign: 'right' }}>
                        <div
                          className={`num ${item.is_paid && !item.is_skipped ? 'amt-positive' : ''}`}
                          style={{
                            fontWeight: 750,
                            fontSize: 14.5,
                            textDecoration: item.is_skipped ? 'line-through' : 'none',
                          }}
                        >
                          {formatMoney(
                            hasMultiOccs
                              ? subTiles.reduce(
                                  (sum, t) =>
                                    sum +
                                    (t.is_paid && !item.is_skipped && Number(t.actual_paid || 0) > 0
                                      ? Number(t.actual_paid)
                                      : Number(t.planned_amount || item.expected_amount || 0)),
                                  0
                                )
                              : item.is_paid && !item.is_skipped && Number(item.actual_paid || 0) > 0
                                ? item.actual_paid
                                : item.expected_amount
                          )}
                        </div>
                        <div style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
                          {item.is_skipped
                            ? 'Skipped'
                            : occs.length > 1
                              ? `${occs.length}× ${formatMoney(item.expected_amount, { decimals: 0 })}`
                              : item.occurs_this_month
                                ? item.is_paid
                                  ? 'Paid'
                                  : 'Due'
                                : `${formatMoney(item.monthly_equivalent, { decimals: 0 })}/mo avg`}
                        </div>
                      </div>
                    </div>
                  </div>

                  {isExpanded && (
                    <div
                      style={{
                        margin: '0 16px 10px 38px',
                        paddingLeft: 12,
                        borderLeft: '2px solid var(--border-hairline)',
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 6,
                      }}
                    >
                      {subTiles.map((tile) => {
                        const tilePaid = Boolean(tile.is_paid) && !item.is_skipped;
                        const tileAmt = tilePaid && Number(tile.actual_paid || 0) > 0
                          ? tile.actual_paid
                          : (tile.planned_amount || item.expected_amount);
                        return (
                          <div
                            key={`${item.id}-${tile.occurrence_date}`}
                            role="button"
                            tabIndex={0}
                            onClick={() => openEdit(item)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter' || e.key === ' ') {
                                e.preventDefault();
                                openEdit(item);
                              }
                            }}
                            style={{
                              display: 'flex',
                              alignItems: 'center',
                              justifyContent: 'space-between',
                              gap: 10,
                              padding: '8px 12px',
                              borderRadius: 10,
                              background: 'var(--bg-canvas)',
                              border: '1px solid var(--border-hairline)',
                              cursor: 'pointer',
                              opacity: item.is_skipped ? 0.6 : 1,
                            }}
                          >
                            <div style={{ display: 'flex', alignItems: 'center', gap: 9, minWidth: 0 }}>
                              <span
                                style={{
                                  width: 22,
                                  height: 22,
                                  borderRadius: 7,
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  justifyContent: 'center',
                                  fontSize: 11.5,
                                  fontWeight: 800,
                                  flexShrink: 0,
                                  background: item.is_skipped
                                    ? 'var(--bg-subtle)'
                                    : tilePaid
                                      ? 'var(--accent-income-soft)'
                                      : 'var(--accent-sol-soft)',
                                  color: tilePaid ? 'var(--accent-income)' : 'var(--accent-sol)',
                                }}
                              >
                                {item.is_skipped ? '⏭' : tilePaid ? '✓' : '•'}
                              </span>
                              <div style={{ minWidth: 0 }}>
                                <div style={{ fontSize: 13, fontWeight: 650, color: 'var(--ink-primary)' }}>
                                  {formatDateMonthDay(tile.occurrence_date)}
                                  <span style={{ fontWeight: 500, color: tilePaid ? 'var(--accent-income)' : 'var(--ink-muted)', marginLeft: 7, fontSize: 12 }}>
                                    {item.is_skipped
                                      ? 'Skipped'
                                      : tilePaid
                                        ? (item.flow_type === 'income' ? 'Received' : 'Paid')
                                        : 'Upcoming'}
                                  </span>
                                </div>
                              </div>
                            </div>
                            <div style={{ textAlign: 'right', flexShrink: 0 }}>
                              <div
                                className={`num ${tilePaid ? 'amt-positive' : ''}`}
                                style={{
                                  fontWeight: 700,
                                  fontSize: 13.5,
                                  textDecoration: item.is_skipped ? 'line-through' : 'none',
                                }}
                              >
                                {formatMoney(tileAmt)}
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })
          )}
        </section>
      )}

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
                    onClick={() =>
                      setDraft({
                        ...draft,
                        frequency: val,
                        anchor_date:
                          !draft.id && !draft.anchor_date && (val === 'weekly' || val === 'yearly')
                            ? localTodayIso()
                            : draft.anchor_date,
                      })
                    }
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

                {draft.frequency === 'monthly' ? (
                  <div className="field" style={{ gridColumn: '1 / -1' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 8, flexWrap: 'wrap' }}>
                      <label>
                        Day(s) of Month ({(draft.monthly_days || []).length || 0}×/{Number(draft.interval_count) === 1 ? 'mo' : `${draft.interval_count} mo`})
                      </label>
                      <span style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                        {(draft.monthly_days || []).length > 0
                          ? `Days ${[...draft.monthly_days].sort((a, b) => a - b).join(', ')}`
                          : 'Tap days below'}
                      </span>
                    </div>
                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(7, minmax(0, 1fr))',
                        gap: 5,
                        marginTop: 4,
                      }}
                    >
                      {Array.from({ length: 31 }, (_, i) => i + 1).map((dayNum) => {
                        const selected = (draft.monthly_days || []).includes(dayNum);
                        return (
                          <button
                            key={dayNum}
                            type="button"
                            onClick={() => {
                              const cur = draft.monthly_days || [];
                              const next = selected
                                ? cur.filter((d) => d !== dayNum)
                                : [...cur, dayNum].sort((a, b) => a - b);
                              setDraft({
                                ...draft,
                                monthly_days: next,
                                due_day: String(next[0] || draft.due_day || 1),
                              });
                            }}
                            style={{
                              padding: '7px 0',
                              borderRadius: 8,
                              border: selected ? '1px solid var(--accent-sol)' : '1px solid var(--border-hairline)',
                              background: selected ? 'var(--accent-sol)' : 'var(--bg-canvas)',
                              color: selected ? '#fff' : 'var(--ink-primary)',
                              fontSize: 12.5,
                              fontWeight: selected ? 800 : 600,
                              cursor: 'pointer',
                              textAlign: 'center',
                            }}
                          >
                            {dayNum}
                          </button>
                        );
                      })}
                    </div>
                    <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                      Tap one or more days (e.g. 1 &amp; 16 for semi-monthly paychecks). Days past a month&rsquo;s end (like 30 in Feb) automatically snap to the last day of that month.
                    </div>
                  </div>
                ) : (
                  <div className="field">
                    <label>Starting / Next Due Date</label>
                    <input
                      type="date"
                      className="input mono"
                      value={draft.anchor_date}
                      onChange={(e) => setDraft({ ...draft, anchor_date: e.target.value })}
                      required={!draft.id}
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
                <div style={{ marginTop: 10 }}>
                  <label style={{ display: 'block', marginBottom: 5 }}>Repeat Picked Dates</label>
                  <div className="pill-rail">
                    {[
                      ['none', 'One-Time'],
                      ['yearly', 'Repeat Yearly'],
                      ['monthly', 'Repeat Monthly'],
                    ].map(([repVal, repLbl]) => (
                      <button
                        key={repVal}
                        type="button"
                        className={`filter-pill ${(draft.custom_dates_repeat || 'none') === repVal ? 'active' : ''}`}
                        onClick={() => setDraft({ ...draft, custom_dates_repeat: repVal })}
                      >
                        {repLbl}
                      </button>
                    ))}
                  </div>
                  <div style={{ fontSize: 11.5, color: 'var(--ink-muted)', marginTop: 4 }}>
                    {(draft.custom_dates_repeat || 'none') === 'yearly'
                      ? 'Repeats every year on the same month & day(s) (e.g. May 15 & Sep 15 — no need to add future years).'
                      : (draft.custom_dates_repeat || 'none') === 'monthly'
                        ? 'Repeats every month on the selected day(s). Days past a shorter month’s end (like the 31st in Feb or Apr) automatically slide back to the last day of that month.'
                        : 'Occurs only on the exact calendar dates picked below.'}
                  </div>
                </div>
                {draft.custom_dates.length > 0 ? (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 }}>
                    {draft.custom_dates.map((dt) => {
                      const rep = draft.custom_dates_repeat || 'none';
                      const chipLabel =
                        rep === 'yearly'
                          ? formatDateMonthDay(dt)
                          : rep === 'monthly'
                            ? `Day ${Number(dt.slice(8, 10))}`
                            : formatDateShort(dt);
                      return (
                        <button
                          key={dt}
                          type="button"
                          className="filter-pill active"
                          style={{ padding: '4px 10px', fontSize: 12 }}
                          onClick={() => removeCustomDate(dt)}
                          title={`Tap to remove ${formatDateShort(dt)}`}
                        >
                          {chipLabel} ✕
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div style={{ fontSize: 12, color: 'var(--ink-muted)', marginTop: 4 }}>
                    Pick dates above and tap &ldquo;+ Add Date&rdquo; (e.g. May 15 and Sep 15 with Repeat Yearly).
                  </div>
                )}
              </div>
            )}

            <div className="form-grid">
              <div className="field">
                <label>Type</label>
                <select
                  className="select"
                  value={draft.flow_type === 'income' ? 'income' : (draft.is_subscription ? 'sub' : 'bill')}
                  onChange={(e) => {
                    const v = e.target.value;
                    if (v === 'income') {
                      setDraft({ ...draft, flow_type: 'income', is_subscription: 0, is_transfer: false, transfer_account_id: '' });
                    } else if (v === 'sub') {
                      setDraft({ ...draft, flow_type: 'expense', is_subscription: 1 });
                    } else {
                      setDraft({ ...draft, flow_type: 'expense', is_subscription: 0 });
                    }
                  }}
                >
                  <option value="bill">Bill (Expense)</option>
                  <option value="sub">Subscription (Expense)</option>
                  <option value="income">Income (Paycheck / Deposit)</option>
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
                <AccountPicker
                  accounts={accounts}
                  value={draft.account_id}
                  placeholder="Any Account"
                  onChange={(val) => setDraft({ ...draft, account_id: val })}
                />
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

            {/* Collapsible Schedule Bounds & Matching Guardrails */}
            {(() => {
              const hasGuardrails = Boolean(
                draft.start_date ||
                draft.end_date ||
                draft.min_amount !== '' ||
                draft.max_amount !== '' ||
                draft.exclude_merchant_contains ||
                draft.auto_mark_reviewed
              );
              const expanded = showGuardrails || hasGuardrails;
              return (
                <div style={{ borderRadius: 12, background: 'var(--bg-canvas)', border: '1px solid var(--border-hairline)', padding: '10px 13px', display: 'flex', flexDirection: 'column', gap: 10 }}>
                  <button
                    type="button"
                    onClick={() => setShowGuardrails((v) => !v)}
                    style={{
                      background: 'none',
                      border: 'none',
                      padding: 0,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      width: '100%',
                      cursor: 'pointer',
                      color: 'var(--ink-secondary)',
                      fontSize: 12.5,
                      fontWeight: 600,
                    }}
                  >
                    <span>Schedule Bounds &amp; Guardrails {hasGuardrails ? '• Active' : '(Start/End Dates, Amount Range)'}</span>
                    <span>{expanded ? '▾' : '▸'}</span>
                  </button>
                  {expanded && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 10 }}>
                        <div className="field">
                          <label>Start Date (Optional)</label>
                          <input
                            type="date"
                            className="input mono"
                            value={draft.start_date || ''}
                            onChange={(e) => setDraft({ ...draft, start_date: e.target.value })}
                          />
                        </div>
                        <div className="field">
                          <label>End Date (Optional)</label>
                          <input
                            type="date"
                            className="input mono"
                            value={draft.end_date || ''}
                            onChange={(e) => setDraft({ ...draft, end_date: e.target.value })}
                          />
                        </div>
                      </div>
                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 10 }}>
                        <div className="field">
                          <label>Min Amount ($)</label>
                          <input
                            type="number"
                            step="0.01"
                            min="0"
                            className="input num"
                            placeholder="Optional floor"
                            value={draft.min_amount}
                            onChange={(e) => setDraft({ ...draft, min_amount: e.target.value })}
                          />
                        </div>
                        <div className="field">
                          <label>Max Amount ($)</label>
                          <input
                            type="number"
                            step="0.01"
                            min="0"
                            className="input num"
                            placeholder="Optional ceiling"
                            value={draft.max_amount}
                            onChange={(e) => setDraft({ ...draft, max_amount: e.target.value })}
                          />
                        </div>
                      </div>
                      <div className="field">
                        <label>Does Not Contain (comma-separated)</label>
                        <input
                          className="input"
                          placeholder="e.g. subscription, reservation, supercharger"
                          value={draft.exclude_merchant_contains}
                          onChange={(e) => setDraft({ ...draft, exclude_merchant_contains: e.target.value })}
                        />
                      </div>
                      <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, fontSize: 12.5, cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={Boolean(draft.auto_mark_reviewed)}
                          onChange={(e) => setDraft({ ...draft, auto_mark_reviewed: e.target.checked })}
                        />
                        Auto-mark matched transactions Reviewed
                      </label>
                    </div>
                  )}
                </div>
              );
            })()}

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
                {draft.flow_type !== 'income' && (
                  <label style={{ display: 'inline-flex', alignItems: 'center', gap: 7, cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={Boolean(draft.is_autopay)}
                      onChange={(e) => setDraft({ ...draft, is_autopay: e.target.checked })}
                    />
                    Autopay
                  </label>
                )}
              </div>
              {draft.is_transfer && (
                <div style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                  Transfers default to hidden — uncheck above to include in Budget or Reports.
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap', paddingTop: 6 }}>
              <div style={{ display: 'flex', gap: 8 }}>
                {draft.id && (
                  <>
                    <button type="button" className="btn btn-danger btn-sm" onClick={handleDelete}>
                      Delete
                    </button>
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      onClick={() => handleToggleSkip(draft)}
                    >
                      {draft.is_skipped ? `Unskip ${month}` : `Skip ${month}`}
                    </button>
                  </>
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
