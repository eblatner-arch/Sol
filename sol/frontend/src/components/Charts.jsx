import { useState } from 'react';
import { formatMoney } from '../api';
import { BALANCE_SERIES_COLORS, getGroupVisual } from '../categoryMeta';

export function PaceProgressBar({ spent = 0, planned = 0, color = 'var(--accent-sol)', pacePct = null, height = 7 }) {
  const pct =
    planned > 0
      ? Math.min(100, Math.round((spent / planned) * 100))
      : spent > 0
        ? 100
        : 0;
  const isOver = spent > planned && spent > 0;

  return (
    <div className="progress-track" style={{ height }}>
      <div
        className="progress-fill"
        style={{
          transform: `scaleX(${(pct / 100).toFixed(4)})`,
          background: isOver ? 'var(--accent-danger)' : color,
        }}
      />
      {planned > 0 && pacePct !== null && pacePct > 0 && pacePct < 100 && (
        <div
          className="pace-tick"
          style={{ left: `${pacePct}%` }}
          title={`Today (${pacePct}% through month)`}
        />
      )}
    </div>
  );
}

function parseIsoDateLocal(isoDate) {
  if (!isoDate || !isoDate.includes('-')) return null;
  const [y, m, d] = isoDate.slice(0, 10).split('-').map(Number);
  if (!y || !m || !d) return null;
  return new Date(y, m - 1, d);
}

function subtractCalendarMonths(dt, months) {
  const targetMonthIndex = dt.getMonth() - months;
  const year = dt.getFullYear() + Math.floor(targetMonthIndex / 12);
  const month = ((targetMonthIndex % 12) + 12) % 12;
  const lastDay = new Date(year, month + 1, 0).getDate();
  return new Date(year, month, Math.min(dt.getDate(), lastDay));
}

function formatShortDateLabel(isoDate) {
  const dt = parseIsoDateLocal(isoDate);
  if (!dt) return isoDate || '';
  return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function formatAxisDate(isoDate, spanDays) {
  const dt = parseIsoDateLocal(isoDate);
  if (!dt) return isoDate || '';
  if (spanDays <= 120) {
    return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  }
  return dt.toLocaleDateString('en-US', { month: 'short', year: '2-digit' });
}

function formatCompactMoney(val) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  const sign = num < 0 ? '-' : '';
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(abs >= 10_000_000 ? 1 : 2)}M`;
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(abs >= 100_000 ? 0 : 1)}k`;
  return `${sign}$${Math.round(abs)}`;
}

function filterPointsByRange(points, range) {
  if (!points || points.length === 0 || range === 'ALL') return points || [];
  const latestDt = parseIsoDateLocal(points[points.length - 1].date);
  if (!latestDt) return points;
  let cutoffDt;
  if (range === '1M') {
    cutoffDt = subtractCalendarMonths(latestDt, 1);
  } else if (range === '3M') {
    cutoffDt = subtractCalendarMonths(latestDt, 3);
  } else if (range === '6M') {
    cutoffDt = subtractCalendarMonths(latestDt, 6);
  } else if (range === 'YTD') {
    cutoffDt = new Date(latestDt.getFullYear(), 0, 1);
  } else if (range === '1Y') {
    cutoffDt = subtractCalendarMonths(latestDt, 12);
  } else {
    return points;
  }
  const cutoffIso = `${cutoffDt.getFullYear()}-${String(cutoffDt.getMonth() + 1).padStart(2, '0')}-${String(cutoffDt.getDate()).padStart(2, '0')}`;
  const filtered = points.filter((p) => p.date >= cutoffIso);
  return filtered.length > 0 ? filtered : points.slice(-1);
}

function downsampleNetWorthPoints(points, range) {
  if (!points || points.length <= 2) return points || [];
  const firstDt = parseIsoDateLocal(points[0].date);
  const lastDt = parseIsoDateLocal(points[points.length - 1].date);
  const spanDays =
    firstDt && lastDt ? Math.max(1, Math.round((lastDt - firstDt) / 86400000)) : points.length;

  let mode = null;
  if (range === 'ALL' && spanDays > 400 && points.length > 36) {
    mode = 'month';
  } else if ((range === 'ALL' || range === '1Y' || range === '6M') && points.length > 48) {
    mode = 'week';
  }
  if (!mode) return points;

  const buckets = new Map();
  for (const pt of points) {
    let key;
    if (mode === 'month') {
      key = pt.date.slice(0, 7);
    } else {
      const dt = parseIsoDateLocal(pt.date);
      const dayOffset = dt && firstDt ? Math.floor((dt - firstDt) / 86400000) : 0;
      key = `w${Math.floor(dayOffset / 7)}`;
    }
    // Keep the latest snapshot within each bucket
    buckets.set(key, pt);
  }

  const sampled = Array.from(buckets.values());
  const firstPt = points[0];
  const lastPt = points[points.length - 1];
  if (sampled[0]?.date !== firstPt.date) {
    sampled.unshift(firstPt);
  }
  if (sampled[sampled.length - 1]?.date !== lastPt.date) {
    sampled.push(lastPt);
  } else {
    sampled[sampled.length - 1] = lastPt;
  }
  return sampled;
}

/**
 * Fritsch-Carlson monotone cubic Hermite spline converted to SVG cubic Bezier segments.
 * Produces smooth curves without horizontal stair-stepping or overshoot at peaks/valleys.
 */
function buildSmoothMonotonePath(pts) {
  const n = pts.length;
  if (n === 0) return '';
  if (n === 1) return `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  if (n === 2) {
    return `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)} L ${pts[1].x.toFixed(1)} ${pts[1].y.toFixed(1)}`;
  }

  const dx = new Array(n - 1);
  const s = new Array(n - 1);
  for (let i = 0; i < n - 1; i += 1) {
    dx[i] = pts[i + 1].x - pts[i].x;
    s[i] = dx[i] > 0 ? (pts[i + 1].y - pts[i].y) / dx[i] : 0;
  }

  const m = new Array(n);
  m[0] = s[0];
  m[n - 1] = s[n - 2];
  for (let i = 1; i < n - 1; i += 1) {
    if (s[i - 1] * s[i] <= 0) {
      m[i] = 0;
    } else {
      m[i] = (s[i - 1] + s[i]) / 2;
    }
  }

  for (let i = 0; i < n - 1; i += 1) {
    if (s[i] === 0) {
      m[i] = 0;
      m[i + 1] = 0;
    } else {
      const a = m[i] / s[i];
      const b = m[i + 1] / s[i];
      const mag = a * a + b * b;
      if (mag > 9) {
        const tau = 3 / Math.sqrt(mag);
        m[i] = tau * a * s[i];
        m[i + 1] = tau * b * s[i];
      }
    }
  }

  let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
  for (let i = 0; i < n - 1; i += 1) {
    const p0 = pts[i];
    const p1 = pts[i + 1];
    const step = dx[i] / 3;
    const c1x = p0.x + step;
    const c1y = p0.y + m[i] * step;
    const c2x = p1.x - step;
    const c2y = p1.y - m[i + 1] * step;
    d += ` C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}`;
  }
  return d;
}

export function NetWorthChart({ points = [] }) {
  const [hoverIdx, setHoverIdx] = useState(null);
  const [range, setRange] = useState('ALL');

  if (!points || points.length === 0) {
    return (
      <div style={{ padding: '36px 16px', textAlign: 'center', color: 'var(--ink-muted)', fontSize: '13px' }}>
        No balance snapshots yet. Tap <strong>Check-In &amp; CSV</strong> to log balances and start your Net Worth curve.
      </div>
    );
  }

  const filtered = filterPointsByRange(points, range);
  const visible = downsampleNetWorthPoints(filtered, range);

  const width = 620;
  const height = 205;
  const padL = 12;
  const padR = 12;
  const padT = 20;
  const padB = 28;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const values = visible.map((p) => Number(p.net_worth || 0));
  const minVal = Math.min(...values);
  const maxVal = Math.max(...values);
  const span = maxVal - minVal || Math.max(Math.abs(maxVal) * 0.08, 1000);
  const yMin = minVal - span * 0.16;
  const yMax = maxVal + span * 0.14;

  const firstDt = parseIsoDateLocal(visible[0].date);
  const lastDt = parseIsoDateLocal(visible[visible.length - 1].date);
  const firstTs = firstDt ? firstDt.getTime() : 0;
  const lastTs = lastDt ? lastDt.getTime() : 0;
  const timeSpanMs = lastTs - firstTs;
  const spanDays =
    firstDt && lastDt ? Math.max(1, Math.round(timeSpanMs / 86400000)) : Math.max(1, visible.length);

  const getX = (dateStr, i) => {
    if (visible.length === 1) return padL + plotW / 2;
    if (timeSpanMs > 0) {
      const dt = parseIsoDateLocal(dateStr);
      if (dt) {
        return padL + ((dt.getTime() - firstTs) / timeSpanMs) * plotW;
      }
    }
    return padL + (i / (visible.length - 1)) * plotW;
  };
  const getY = (val) => padT + plotH - ((val - yMin) / (yMax - yMin)) * plotH;

  const coords = visible.map((p, i) => ({ x: getX(p.date, i), y: getY(Number(p.net_worth || 0)), data: p }));

  const bezierPath = buildSmoothMonotonePath(coords);
  const areaPath =
    coords.length > 1
      ? `${bezierPath} L ${coords[coords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${coords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`
      : '';

  const activeIdx = hoverIdx !== null && coords[hoverIdx] ? hoverIdx : coords.length - 1;
  const activePoint = coords[activeIdx];
  const firstVal = Number(visible[0]?.net_worth || 0);
  const activeVal = Number(activePoint.data.net_worth || 0);
  const delta = activeVal - firstVal;
  const deltaPct = firstVal !== 0 ? ((delta / Math.abs(firstVal)) * 100).toFixed(1) : '0.0';

  const showAllDots = coords.length <= 16;

  function updateScrubFromClientX(clientX, svgEl) {
    if (!svgEl || coords.length <= 1) return;
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width) return;
    const relX = ((clientX - rect.left) / rect.width) * width;
    let bestIdx = 0;
    let bestDist = Infinity;
    for (let i = 0; i < coords.length; i += 1) {
      const dist = Math.abs(coords[i].x - relX);
      if (dist < bestDist) {
        bestDist = dist;
        bestIdx = i;
      }
    }
    setHoverIdx(bestIdx);
  }

  // Pick up to 4 non-overlapping x-axis labels
  const labelIndices = [];
  if (coords.length <= 4) {
    for (let i = 0; i < coords.length; i += 1) labelIndices.push(i);
  } else {
    const candidates = [0, Math.round((coords.length - 1) / 3), Math.round(((coords.length - 1) * 2) / 3), coords.length - 1];
    let lastX = -Infinity;
    for (const idx of candidates) {
      const x = coords[idx].x;
      if (idx === 0 || idx === coords.length - 1 || x - lastX >= 110) {
        if (idx === coords.length - 1 && labelIndices.length > 1 && x - coords[labelIndices[labelIndices.length - 1]].x < 80) {
          labelIndices.pop();
        }
        labelIndices.push(idx);
        lastX = x;
      }
    }
  }

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 10, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <div className="num" style={{ fontSize: 28, fontWeight: 800, letterSpacing: '-0.03em', lineHeight: 1.1 }}>
            {formatMoney(activeVal, { decimals: 0 })}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 6, flexWrap: 'wrap' }}>
            {visible.length > 1 && (
              <span className={`badge ${delta >= 0 ? 'badge-income' : 'badge-danger'}`}>
                {delta >= 0 ? '↗' : '↘'} {formatMoney(delta, { signed: true, decimals: 0 })} ({delta >= 0 ? '+' : ''}{deltaPct}%)
              </span>
            )}
            <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              {formatShortDateLabel(activePoint.data.date)}
            </span>
          </div>
        </div>

        <div className="segmented" role="group" aria-label="Net worth time range">
          {['3M', '6M', '1Y', 'ALL'].map((r) => (
            <button
              key={r}
              type="button"
              className={range === r ? 'active' : ''}
              onClick={() => {
                setRange(r);
                setHoverIdx(null);
              }}
            >
              {r}
            </button>
          ))}
        </div>
      </div>

      <div data-no-drawer-swipe="true" style={{ position: 'relative' }}>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          style={{ width: '100%', height: 'auto', display: 'block', overflow: 'visible', touchAction: 'none', cursor: coords.length > 1 ? 'crosshair' : 'default', userSelect: 'none', WebkitUserSelect: 'none' }}
          onMouseMove={(e) => updateScrubFromClientX(e.clientX, e.currentTarget)}
          onMouseLeave={() => setHoverIdx(null)}
          onTouchStart={(e) => {
            if (e.touches?.[0]) updateScrubFromClientX(e.touches[0].clientX, e.currentTarget);
          }}
          onTouchMove={(e) => {
            if (e.touches?.[0]) updateScrubFromClientX(e.touches[0].clientX, e.currentTarget);
          }}
          onTouchEnd={() => setHoverIdx(null)}
          onTouchCancel={() => setHoverIdx(null)}
        >
        <defs>
          <linearGradient id="solNwFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--accent-sol)" stopOpacity="0.26" />
            <stop offset="100%" stopColor="var(--accent-sol)" stopOpacity="0.0" />
          </linearGradient>
        </defs>

        {[0.2, 0.55, 0.9].map((ratio, idx) => {
          const y = padT + plotH * ratio;
          return (
            <line
              key={idx}
              x1={padL}
              x2={width - padR}
              y1={y}
              y2={y}
              stroke="var(--border-hairline)"
              strokeDasharray="3 4"
            />
          );
        })}

        {hoverIdx !== null && coords.length > 1 && (
          <line
            x1={activePoint.x}
            x2={activePoint.x}
            y1={padT}
            y2={padT + plotH}
            stroke="var(--border-strong)"
            strokeDasharray="3 3"
            strokeWidth="1.2"
          />
        )}

        {areaPath && <path d={areaPath} fill="url(#solNwFill)" />}
        {coords.length > 1 && (
          <path
            d={bezierPath}
            fill="none"
            stroke="var(--accent-sol)"
            strokeWidth="2.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        )}

        {showAllDots &&
          coords.map((c, idx) => {
            if (idx === activeIdx) return null;
            return (
              <circle
                key={c.data.date}
                cx={c.x}
                cy={c.y}
                r={2.8}
                fill="var(--bg-paper)"
                stroke="var(--accent-sol)"
                strokeWidth="2"
              />
            );
          })}

        <circle cx={activePoint.x} cy={activePoint.y} r={10} fill="var(--accent-sol)" fillOpacity="0.18" />
        <circle
          cx={activePoint.x}
          cy={activePoint.y}
          r={4.8}
          fill="var(--accent-sol)"
          stroke="var(--bg-paper)"
          strokeWidth="2.2"
        />

        {labelIndices.map((idx) => {
          const c = coords[idx];
          return (
            <text
              key={`lbl-${idx}-${c.data.date}`}
              x={c.x}
              y={height - 6}
              textAnchor={idx === 0 ? 'start' : idx === coords.length - 1 ? 'end' : 'middle'}
              fill="var(--ink-muted)"
              fontSize="11.5"
              fontFamily="var(--font-mono)"
            >
              {formatAxisDate(c.data.date, spanDays)}
            </text>
          );
        })}
        </svg>
      </div>
    </div>
  );
}

export function CategoryDonutChart({ groups = [], totalSpending = 0, selectedGroup, onSelectGroup }) {
  if (!groups.length || totalSpending <= 0) return null;

  const size = 204;
  const cx = 102;
  const cy = 102;
  const radius = 74;
  const circumference = 2 * Math.PI * radius;
  const active = groups.find((g) => g.group_name === selectedGroup) || null;

  const slices = groups.reduce((acc, g, idx) => {
    const prevEnd = acc.length > 0 ? acc[acc.length - 1].nextOffset : 0;
    const frac = g.total_spent / totalSpending;
    const segLen = Math.max(0, frac * circumference - 2.5);
    acc.push({
      group: g,
      vis: getGroupVisual(g.group_name, idx),
      segLen,
      dashOffset: -prevEnd,
      nextOffset: prevEnd + frac * circumference,
    });
    return acc;
  }, []);

  return (
    <div style={{ position: 'relative', width: size, height: size, flexShrink: 0, margin: '0 auto' }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`}>
        <circle
          cx={cx}
          cy={cy}
          r={radius}
          fill="none"
          stroke="var(--bg-subtle)"
          strokeWidth="20"
        />
        {slices.map(({ group: g, vis, segLen, dashOffset }) => {
          const dimmed = active && active.group_name !== g.group_name;

          return (
            <circle
              key={g.group_name}
              cx={cx}
              cy={cy}
              r={radius}
              fill="none"
              stroke={vis.color}
              strokeWidth={active && active.group_name === g.group_name ? 24 : 19}
              strokeDasharray={`${segLen.toFixed(1)} ${circumference.toFixed(1)}`}
              strokeDashoffset={dashOffset.toFixed(1)}
              transform={`rotate(-90 ${cx} ${cy})`}
              style={{
                opacity: dimmed ? 0.3 : 1,
                cursor: 'pointer',
                transition: 'opacity 0.18s ease, stroke-width 0.18s var(--ease-out)',
              }}
              onClick={() => onSelectGroup && onSelectGroup(active?.group_name === g.group_name ? null : g.group_name)}
            />
          );
        })}
      </svg>

      <div
        style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'center',
          justifyContent: 'center',
          textAlign: 'center',
          pointerEvents: 'none',
          padding: '0 26px',
        }}
      >
        <span style={{ fontSize: 11.5, fontWeight: 600, color: 'var(--ink-secondary)' }}>
          {active ? active.group_name : 'Total Spending'}
        </span>
        <span className="num" style={{ fontSize: 20, fontWeight: 800, marginTop: 2 }}>
          {formatMoney(active ? active.total_spent : totalSpending, { decimals: 0 })}
        </span>
        <span className="mono" style={{ fontSize: 11, color: 'var(--ink-muted)' }}>
          {active ? `${active.share_pct}% of total` : 'Tap slice'}
        </span>
      </div>
    </div>
  );
}

export function CashFlowBarChart({ months = [] }) {
  if (!months || months.length === 0) {
    return (
      <div style={{ padding: '30px 16px', textAlign: 'center', color: 'var(--ink-muted)', fontSize: '13px' }}>
        No monthly cash-flow history yet.
      </div>
    );
  }

  const maxVal = Math.max(
    100,
    ...months.flatMap((m) => [Number(m.income || 0), Number(m.expenses || 0)])
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div style={{ display: 'flex', gap: 16, fontSize: 12, color: 'var(--ink-secondary)', flexWrap: 'wrap' }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-income)' }} />
          Income
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-fixed)' }} />
          Top Bills &amp; Subs
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
          <span style={{ width: 10, height: 10, borderRadius: 99, background: 'var(--accent-flex)' }} />
          Category Spending
        </span>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: `repeat(${months.length}, minmax(44px, 1fr))`, gap: 10, alignItems: 'end', height: 175, paddingTop: 12 }}>
        {months.map((m) => {
          const incPct = Math.min(100, (m.income / maxVal) * 100);
          const billsPct = Math.min(100, (m.bills / maxVal) * 100);
          const catPct = Math.min(100 - billsPct, ((m.fixed_categories + m.flex_categories) / maxVal) * 100);

          return (
            <div
              key={m.month}
              title={`${m.month}\nIncome: ${formatMoney(m.income)}\nBills/Subs: ${formatMoney(m.bills)}\nCategories: ${formatMoney(m.fixed_categories + m.flex_categories)}\nNet: ${formatMoney(m.net, { signed: true })}`}
              style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', height: '100%', justifyContent: 'flex-end', gap: 6 }}
            >
              <div style={{ display: 'flex', gap: 5, alignItems: 'flex-end', height: '138px', width: '100%', justifyContent: 'center' }}>
                <div
                  style={{
                    width: '34%',
                    maxWidth: 16,
                    height: `${Math.max(incPct, m.income > 0 ? 4 : 0)}%`,
                    background: 'var(--accent-income)',
                    borderRadius: '6px 6px 2px 2px',
                  }}
                />
                <div
                  style={{
                    width: '34%',
                    maxWidth: 16,
                    height: `${Math.max(billsPct + catPct, m.expenses > 0 ? 4 : 0)}%`,
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'flex-end',
                    borderRadius: '6px 6px 2px 2px',
                    overflow: 'hidden',
                  }}
                >
                  <div style={{ flexGrow: catPct, background: 'var(--accent-flex)' }} />
                  <div style={{ flexGrow: billsPct, background: 'var(--accent-fixed)' }} />
                </div>
              </div>
              <span className="mono" style={{ fontSize: 11.5, color: 'var(--ink-muted)' }}>
                {m.month.slice(5)}/{m.month.slice(2, 4)}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function BalanceHistoryChart({
  points = [],
  accounts = [],
  accentColor = 'var(--accent-sol)',
  wholeDollars = false,
  emptyMessage = 'No historical balance snapshots recorded yet.',
  onActiveDateChange,
}) {
  const [hoverIdx, setHoverIdx] = useState(null);
  const [range, setRange] = useState('ALL');
  const [chartMode, setChartMode] = useState('total'); // 'total' | 'compare'

  if (!points || points.length === 0) {
    return (
      <div style={{ padding: '36px 16px', textAlign: 'center', color: 'var(--ink-muted)', fontSize: 13 }}>
        {emptyMessage}
      </div>
    );
  }

  const isMulti = accounts.length > 1;
  const effectiveMode = isMulti ? chartMode : 'total';
  const visible = filterPointsByRange(points, range);

  const width = 640;
  const height = 236;
  const padL = 54;
  const padR = 14;
  const padT = 18;
  const padB = 30;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const allSeriesValues =
    effectiveMode === 'compare'
      ? visible.flatMap((p) =>
          accounts
            .map((a) => p.by_account?.[String(a.id)])
            .filter((v) => v !== undefined && v !== null)
            .map(Number)
        )
      : visible.map((p) => Number(p.total || 0));

  const safeVals = allSeriesValues.length > 0 ? allSeriesValues : [0];
  const minVal = Math.min(...safeVals);
  const maxVal = Math.max(...safeVals);
  const span = maxVal - minVal || Math.max(Math.abs(maxVal) * 0.06, 500);
  const yMin = minVal - span * 0.14;
  const yMax = maxVal + span * 0.14;

  const getX = (i) =>
    visible.length === 1 ? padL + plotW / 2 : padL + (i / (visible.length - 1)) * plotW;
  const getY = (val) => padT + plotH - ((val - yMin) / (yMax - yMin)) * plotH;

  const buildPath = (pts) => {
    if (!pts.length) return '';
    if (pts.length === 1) return `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
    // Use crisp straight segments when there are many daily points so peaks stay faithful
    if (pts.length > 24) {
      return pts.map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(' ');
    }
    let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i += 1) {
      const p0 = pts[i];
      const p1 = pts[i + 1];
      const cx = ((p0.x + p1.x) / 2).toFixed(1);
      d += ` C ${cx} ${p0.y.toFixed(1)}, ${cx} ${p1.y.toFixed(1)}, ${p1.x.toFixed(1)} ${p1.y.toFixed(1)}`;
    }
    return d;
  };

  const totalCoords = visible.map((p, i) => ({
    x: getX(i),
    y: getY(Number(p.total || 0)),
    data: p,
  }));

  const totalLinePath = buildPath(totalCoords);
  const totalAreaPath =
    totalCoords.length > 1
      ? `${totalLinePath} L ${totalCoords[totalCoords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${totalCoords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`
      : '';

  const perAccountSeries =
    effectiveMode === 'compare'
      ? accounts.map((acct, idx) => {
          const color = BALANCE_SERIES_COLORS[idx % BALANCE_SERIES_COLORS.length];
          const coords = [];
          visible.forEach((p, i) => {
            const raw = p.by_account?.[String(acct.id)];
            if (raw !== undefined && raw !== null) {
              coords.push({ x: getX(i), y: getY(Number(raw)), idx: i, val: Number(raw) });
            }
          });
          return { acct, color, coords, path: buildPath(coords) };
        })
      : [];

  const activeIdx = hoverIdx !== null && hoverIdx < visible.length ? hoverIdx : visible.length - 1;
  const activePoint = totalCoords[activeIdx] || totalCoords[totalCoords.length - 1];
  const firstVal = Number(visible[0]?.total || 0);
  const activeVal = Number(activePoint.data.total || 0);
  const delta = activeVal - firstVal;
  const deltaPct = firstVal !== 0 ? ((delta / Math.abs(firstVal)) * 100).toFixed(2) : '0.00';

  const firstDt = new Date(visible[0].date);
  const lastDt = new Date(visible[visible.length - 1].date);
  const spanDays = Math.max(1, Math.round((lastDt - firstDt) / 86400000));

  const yTicks = [yMax - (yMax - yMin) * 0.1, (yMax + yMin) / 2, yMin + (yMax - yMin) * 0.1];
  const gradId = `balGrad_${accounts.map((a) => a.id).join('_') || 'all'}`;

  function updateScrubFromClientX(clientX, svgEl) {
    if (!svgEl || visible.length <= 1) return;
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width) return;
    const relX = ((clientX - rect.left) / rect.width) * width;
    const frac = Math.max(0, Math.min(1, (relX - padL) / plotW));
    const idx = Math.round(frac * (visible.length - 1));
    setHoverIdx(idx);
    if (onActiveDateChange) onActiveDateChange(visible[idx]);
  }

  function clearScrub() {
    setHoverIdx(null);
    if (onActiveDateChange) onActiveDateChange(null);
  }

  const displayDecimals = wholeDollars ? 0 : Math.abs(activeVal - Math.round(activeVal)) < 0.005 ? 0 : 2;
  const deltaDecimals = wholeDollars ? 0 : Math.abs(delta - Math.round(delta)) < 0.005 ? 0 : 2;

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 12, flexWrap: 'wrap', gap: 10 }}>
        <div>
          <div className="num" style={{ fontSize: 30, fontWeight: 800, letterSpacing: '-0.03em', lineHeight: 1.08 }}>
            {formatMoney(activeVal, { decimals: displayDecimals })}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 6, flexWrap: 'wrap' }}>
            {visible.length > 1 && (
              <span className={`badge ${delta >= 0 ? 'badge-income' : 'badge-danger'}`}>
                {delta >= 0 ? '↗' : '↘'} {formatMoney(delta, { signed: true, decimals: deltaDecimals })} ({delta >= 0 ? '+' : ''}{deltaPct}%)
              </span>
            )}
            <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
              {formatShortDateLabel(activePoint.data.date)}
            </span>
          </div>
        </div>

        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          {isMulti && (
            <div className="segmented" role="group" aria-label="Chart series mode">
              <button
                type="button"
                className={effectiveMode === 'total' ? 'active' : ''}
                onClick={() => setChartMode('total')}
              >
                Combined
              </button>
              <button
                type="button"
                className={effectiveMode === 'compare' ? 'active' : ''}
                onClick={() => setChartMode('compare')}
              >
                By Account
              </button>
            </div>
          )}
          <div className="segmented" role="group" aria-label="Time range">
            {['1M', '3M', '6M', 'YTD', '1Y', 'ALL'].map((r) => (
              <button
                key={r}
                type="button"
                className={range === r ? 'active' : ''}
                onClick={() => {
                  setRange(r);
                  clearScrub();
                }}
              >
                {r}
              </button>
            ))}
          </div>
        </div>
      </div>

      <div data-no-drawer-swipe="true" style={{ position: 'relative' }}>
        <svg
          viewBox={`0 0 ${width} ${height}`}
          style={{ width: '100%', height: 'auto', display: 'block', overflow: 'visible', touchAction: 'none', cursor: 'crosshair', userSelect: 'none', WebkitUserSelect: 'none' }}
          onMouseMove={(e) => updateScrubFromClientX(e.clientX, e.currentTarget)}
          onMouseLeave={clearScrub}
          onTouchStart={(e) => {
            if (e.touches?.[0]) updateScrubFromClientX(e.touches[0].clientX, e.currentTarget);
          }}
          onTouchMove={(e) => {
            if (e.touches?.[0]) updateScrubFromClientX(e.touches[0].clientX, e.currentTarget);
          }}
          onTouchEnd={clearScrub}
          onTouchCancel={clearScrub}
          role="img"
          aria-label="Historical balance line chart"
        >
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={accentColor} stopOpacity="0.24" />
            <stop offset="100%" stopColor={accentColor} stopOpacity="0.0" />
          </linearGradient>
        </defs>

        {yTicks.map((val, idx) => {
          const y = getY(val);
          return (
            <g key={idx}>
              <line
                x1={padL}
                x2={width - padR}
                y1={y}
                y2={y}
                stroke="var(--border-hairline)"
                strokeDasharray="3 4"
              />
              <text
                x={padL - 8}
                y={y + 4}
                textAnchor="end"
                fill="var(--ink-muted)"
                fontSize="11"
                fontFamily="var(--font-mono)"
              >
                {formatCompactMoney(val)}
              </text>
            </g>
          );
        })}

        {/* Vertical scrub guide line */}
        {visible.length > 1 && (
          <line
            x1={activePoint.x}
            x2={activePoint.x}
            y1={padT}
            y2={padT + plotH}
            stroke="var(--border-strong)"
            strokeDasharray="3 3"
            strokeWidth="1.2"
          />
        )}

        {effectiveMode === 'total' ? (
          <>
            {totalAreaPath && <path d={totalAreaPath} fill={`url(#${gradId})`} />}
            {totalCoords.length > 1 && (
              <path
                d={totalLinePath}
                fill="none"
                stroke={accentColor}
                strokeWidth="2.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            )}
            {totalCoords.length <= 24 &&
              totalCoords.map((c, idx) => {
                const isSelected = idx === activeIdx;
                return (
                  <circle
                    key={c.data.date}
                    cx={c.x}
                    cy={c.y}
                    r={isSelected ? 4.8 : 2.8}
                    fill={isSelected ? accentColor : 'var(--bg-paper)'}
                    stroke={accentColor}
                    strokeWidth="2"
                  />
                );
              })}
            <circle cx={activePoint.x} cy={activePoint.y} r={10} fill={accentColor} fillOpacity="0.18" />
            <circle cx={activePoint.x} cy={activePoint.y} r={4.8} fill={accentColor} stroke="var(--bg-paper)" strokeWidth="2" />
          </>
        ) : (
          perAccountSeries.map(({ acct, color, coords, path }) => {
            const activePt = coords.find((c) => c.idx === activeIdx) || coords[coords.length - 1];
            return (
              <g key={acct.id}>
                {coords.length > 1 && (
                  <path
                    d={path}
                    fill="none"
                    stroke={color}
                    strokeWidth="2.4"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                )}
                {activePt && (
                  <>
                    <circle cx={activePt.x} cy={activePt.y} r={8} fill={color} fillOpacity="0.18" />
                    <circle cx={activePt.x} cy={activePt.y} r={4.2} fill={color} stroke="var(--bg-paper)" strokeWidth="1.8" />
                  </>
                )}
              </g>
            );
          })
        )}

        {totalCoords.map((c, idx) => {
          const showLabel =
            totalCoords.length <= 5 ||
            idx === 0 ||
            idx === totalCoords.length - 1 ||
            idx === Math.floor(totalCoords.length / 2);
          if (!showLabel) return null;
          return (
            <text
              key={`lbl-${c.data.date}`}
              x={c.x}
              y={height - 6}
              textAnchor={idx === 0 ? 'start' : idx === totalCoords.length - 1 ? 'end' : 'middle'}
              fill="var(--ink-muted)"
              fontSize="11"
              fontFamily="var(--font-mono)"
            >
              {formatAxisDate(c.data.date, spanDays)}
            </text>
          );
        })}
        </svg>
      </div>

      {effectiveMode === 'compare' && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 14px', marginTop: 12, paddingTop: 10, borderTop: '1px solid var(--border-hairline)', fontSize: 12 }}>
          {perAccountSeries.map(({ acct, color }) => {
            const val = activePoint.data.by_account?.[String(acct.id)];
            return (
              <span key={acct.id} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <span style={{ width: 9, height: 9, borderRadius: 99, background: color, flexShrink: 0 }} />
                <span style={{ fontWeight: 650, color: 'var(--ink-primary)' }}>{acct.name}</span>
                <span className="num" style={{ color: 'var(--ink-secondary)' }}>
                  {val !== undefined && val !== null ? formatMoney(val, { decimals: 0 }) : '—'}
                </span>
              </span>
            );
          })}
        </div>
      )}
    </div>
  );
}
