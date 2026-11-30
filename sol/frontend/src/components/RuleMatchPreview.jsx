import { formatMoney } from '../api';

export function amountBoundsFromCondition(amountOp, amountVal, amountMax) {
  const op = amountOp || 'any';
  const v1 = amountVal !== '' && amountVal !== null && amountVal !== undefined ? Number(amountVal) : null;
  const v2 = amountMax !== '' && amountMax !== null && amountMax !== undefined ? Number(amountMax) : null;
  if (op === 'eq' && v1 !== null && !Number.isNaN(v1)) {
    return { min_amount: v1, max_amount: v1 };
  }
  if (op === 'gt' && v1 !== null && !Number.isNaN(v1)) {
    return { min_amount: v1, max_amount: null };
  }
  if (op === 'lt' && v1 !== null && !Number.isNaN(v1)) {
    return { min_amount: null, max_amount: v1 };
  }
  if (op === 'between') {
    return {
      min_amount: v1 !== null && !Number.isNaN(v1) ? v1 : null,
      max_amount: v2 !== null && !Number.isNaN(v2) ? v2 : null,
    };
  }
  return { min_amount: null, max_amount: null };
}

export function amountConditionFromBounds(minAmount, maxAmount) {
  const hasMin = minAmount !== null && minAmount !== undefined && minAmount !== '';
  const hasMax = maxAmount !== null && maxAmount !== undefined && maxAmount !== '';
  if (!hasMin && !hasMax) {
    return { amount_op: 'any', amount_val: '', amount_max: '' };
  }
  if (hasMin && hasMax && Number(minAmount) === Number(maxAmount)) {
    return { amount_op: 'eq', amount_val: String(minAmount), amount_max: '' };
  }
  if (hasMin && !hasMax) {
    return { amount_op: 'gt', amount_val: String(minAmount), amount_max: '' };
  }
  if (!hasMin && hasMax) {
    return { amount_op: 'lt', amount_val: String(maxAmount), amount_max: '' };
  }
  return { amount_op: 'between', amount_val: String(minAmount), amount_max: String(maxAmount) };
}

export function formatRuleAmountBadge(minAmount, maxAmount) {
  const hasMin = minAmount !== null && minAmount !== undefined && minAmount !== '';
  const hasMax = maxAmount !== null && maxAmount !== undefined && maxAmount !== '';
  if (!hasMin && !hasMax) return null;
  if (hasMin && hasMax && Number(minAmount) === Number(maxAmount)) {
    return `= ${formatMoney(Number(minAmount))}`;
  }
  if (hasMin && !hasMax) {
    return `≥ ${formatMoney(Number(minAmount))}`;
  }
  if (!hasMin && hasMax) {
    return `≤ ${formatMoney(Number(maxAmount))}`;
  }
  return `${formatMoney(Number(minAmount))} – ${formatMoney(Number(maxAmount))}`;
}

export function RuleAmountFields({
  amountOp = 'any',
  amountVal = '',
  amountMax = '',
  onChange,
  onBlur,
}) {
  return (
    <div className="field">
      <label>Amount Condition (Optional)</label>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
        <select
          className="select"
          style={{ flex: '1 1 130px', minWidth: 120 }}
          value={amountOp}
          onChange={(e) => {
            const nextOp = e.target.value;
            onChange({
              amount_op: nextOp,
              amount_val: nextOp === 'any' ? '' : amountVal,
              amount_max: nextOp === 'between' ? amountMax : '',
            });
          }}
        >
          <option value="any">Any amount</option>
          <option value="eq">Equal to (=)</option>
          <option value="gt">Greater than (≥)</option>
          <option value="lt">Less than (≤)</option>
          <option value="between">Between</option>
        </select>
        {amountOp !== 'any' && (
          <input
            type="number"
            step="0.01"
            className="input num"
            style={{ flex: '1 1 90px', minWidth: 85 }}
            placeholder={amountOp === 'between' ? 'Min $' : 'Amount $'}
            value={amountVal}
            onChange={(e) => onChange({ amount_op: amountOp, amount_val: e.target.value, amount_max: amountMax })}
            onBlur={onBlur}
          />
        )}
        {amountOp === 'between' && (
          <input
            type="number"
            step="0.01"
            className="input num"
            style={{ flex: '1 1 90px', minWidth: 85 }}
            placeholder="Max $"
            value={amountMax}
            onChange={(e) => onChange({ amount_op: amountOp, amount_val: amountVal, amount_max: e.target.value })}
            onBlur={onBlur}
          />
        )}
      </div>
    </div>
  );
}

export function RuleMatchPreviewList({ preview }) {
  if (!preview) return null;
  const total = Number(preview.total_matches || 0);
  const samples = Array.isArray(preview.sample_matches) ? preview.sample_matches : [];

  return (
    <div
      style={{
        borderRadius: 12,
        border: '1px solid var(--border-hairline)',
        background: 'var(--bg-canvas)',
        overflow: 'hidden',
      }}
    >
      <div
        style={{
          padding: '9px 12px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 8,
          borderBottom: samples.length > 0 ? '1px solid var(--border-hairline)' : 'none',
          fontSize: 12.5,
        }}
      >
        <span>
          Matches <strong>{total}</strong> existing transaction{total === 1 ? '' : 's'}
        </span>
        {total > samples.length && (
          <span style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
            Showing latest {samples.length}
          </span>
        )}
      </div>

      {samples.length > 0 && (
        <div style={{ maxHeight: 210, overflowY: 'auto' }}>
          {samples.map((t) => {
            const amt = Number(t.amount || 0);
            return (
              <div
                key={t.id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 10,
                  padding: '8px 12px',
                  borderBottom: '1px solid var(--border-hairline)',
                  fontSize: 12.5,
                }}
              >
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {t.merchant_clean || t.merchant_raw}
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--ink-muted)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    <span className="mono">{t.tx_date}</span>
                    {t.account_name ? ` · ${t.account_name}` : ''}
                    {t.category_name ? ` · ${t.category_name}` : ''}
                  </div>
                </div>
                <span
                  className={`num ${amt > 0 ? 'amt-positive' : ''}`}
                  style={{ fontWeight: 750, flexShrink: 0 }}
                >
                  {formatMoney(amt, { signed: true })}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
