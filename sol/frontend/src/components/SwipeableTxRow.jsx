import { useRef, useState } from 'react';
import { formatMoney } from '../api';
import { getCategoryIcon, getMerchantAvatar } from '../categoryMeta';

export default function SwipeableTxRow({
  tx,
  selectable = false,
  selected = false,
  onToggleSelect,
  onOpenInspector,
  onToggleReviewed,
  onQuickHideBudget,
}) {
  const [offsetX, setOffsetX] = useState(0);
  const [swiping, setSwiping] = useState(false);
  const touchStartRef = useRef({ x: 0, y: 0, baseOffset: 0, lockedAxis: null });

  const avatar = getMerchantAvatar(tx);
  const catIcon = getCategoryIcon(tx.category_name || '', tx.category_group_name || '', tx.category_icon);
  const isReviewed = Boolean(tx.is_reviewed);
  const isBill = Boolean(tx.is_bill || tx.bill_id);
  const isLinkedTransfer = Boolean(tx.transfer_peer_tx_id);

  function handleTouchStart(e) {
    const t = e.touches?.[0];
    if (!t) return;
    touchStartRef.current = {
      x: t.clientX,
      y: t.clientY,
      baseOffset: offsetX,
      lockedAxis: null,
    };
    setSwiping(true);
  }

  function handleTouchMove(e) {
    const t = e.touches?.[0];
    if (!t) return;
    const dx = t.clientX - touchStartRef.current.x;
    const dy = t.clientY - touchStartRef.current.y;

    if (!touchStartRef.current.lockedAxis) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      touchStartRef.current.lockedAxis = Math.abs(dx) > Math.abs(dy) ? 'x' : 'y';
    }
    if (touchStartRef.current.lockedAxis !== 'x') return;

    const next = Math.max(-188, Math.min(108, touchStartRef.current.baseOffset + dx));
    setOffsetX(next);
  }

  function handleTouchEnd() {
    setSwiping(false);
    if (offsetX >= 68) {
      setOffsetX(0);
      if (onToggleReviewed) onToggleReviewed(tx);
      return;
    }
    if (offsetX <= -64) {
      setOffsetX(-176);
      return;
    }
    setOffsetX(0);
  }

  const tagList = (tx.tags || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);

  return (
    <div className="swipe-tx-row" style={{ position: 'relative', overflow: 'hidden', borderBottom: '1px solid var(--border-hairline)' }}>
      {/* Underneath Swipe Tray (Right = Review, Left = Categorize / Split / Hide Budget) */}
      <div
        aria-hidden={offsetX >= -40}
        style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'stretch',
          pointerEvents: offsetX < -40 ? 'auto' : 'none',
        }}
      >
        {/* Right-swipe green Review reveal */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            paddingLeft: 18,
            gap: 6,
            background: 'var(--accent-income)',
            color: '#ffffff',
            fontWeight: 700,
            fontSize: 12.5,
            width: '48%',
            opacity: offsetX > 6 ? 1 : 0,
          }}
        >
          <span>✓ {isReviewed ? 'Mark Unreviewed' : 'Reviewed'}</span>
        </div>

        {/* Left-swipe action buttons */}
        <div
          style={{
            display: 'flex',
            alignItems: 'stretch',
            marginLeft: 'auto',
            opacity: offsetX < -6 ? 1 : 0,
          }}
        >
          <button
            type="button"
            tabIndex={offsetX < -40 ? 0 : -1}
            style={{
              border: 'none',
              background: 'var(--accent-flex)',
              color: '#fff',
              padding: '0 13px',
              fontSize: 12,
              fontWeight: 700,
              cursor: 'pointer',
            }}
            onClick={(e) => {
              e.stopPropagation();
              setOffsetX(0);
              if (onOpenInspector) onOpenInspector(tx, 'details');
            }}
          >
            🏷️ Cat
          </button>
          <button
            type="button"
            tabIndex={offsetX < -40 ? 0 : -1}
            style={{
              border: 'none',
              background: 'var(--accent-fixed)',
              color: '#fff',
              padding: '0 13px',
              fontSize: 12,
              fontWeight: 700,
              cursor: 'pointer',
            }}
            onClick={(e) => {
              e.stopPropagation();
              setOffsetX(0);
              if (onOpenInspector) onOpenInspector(tx, 'split');
            }}
          >
            ✂️ Split
          </button>
          <button
            type="button"
            tabIndex={offsetX < -40 ? 0 : -1}
            style={{
              border: 'none',
              background: '#475569',
              color: '#fff',
              padding: '0 13px',
              fontSize: 12,
              fontWeight: 700,
              cursor: 'pointer',
            }}
            onClick={(e) => {
              e.stopPropagation();
              setOffsetX(0);
              if (onQuickHideBudget) onQuickHideBudget(tx);
            }}
          >
            🙈 {tx.exclude_from_budget ? 'Unhide' : 'Hide'}
          </button>
        </div>
      </div>

      {/* Foreground Row Surface */}
      <div
        role="button"
        tabIndex={0}
        className="tx-feed-row"
        style={{
          borderBottom: 'none',
          background: 'var(--bg-paper)',
          opacity: tx.is_hidden ? 0.52 : 1,
          transform: `translateX(${offsetX}px)`,
          transition: swiping ? 'none' : 'transform 0.22s var(--ease-out)',
          willChange: swiping ? 'transform' : 'auto',
        }}
        onTouchStart={handleTouchStart}
        onTouchMove={handleTouchMove}
        onTouchEnd={handleTouchEnd}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            if (onOpenInspector) onOpenInspector(tx, 'details');
          }
        }}
        onClick={() => {
          if (offsetX !== 0) {
            setOffsetX(0);
            return;
          }
          if (onOpenInspector) onOpenInspector(tx, 'details');
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0 }}>
          {selectable && (
            <input
              type="checkbox"
              checked={selected}
              onClick={(e) => e.stopPropagation()}
              onChange={() => onToggleSelect && onToggleSelect(tx.id)}
              style={{ width: 16, height: 16, cursor: 'pointer', flexShrink: 0 }}
              aria-label={`Select ${tx.merchant_clean || tx.merchant_raw}`}
            />
          )}

          {/* Brand Monogram Avatar + Corner Category Badge */}
          <div style={{ position: 'relative', flexShrink: 0 }}>
            <div
              style={{
                width: 38,
                height: 38,
                borderRadius: 12,
                background: avatar.color,
                color: '#ffffff',
                fontWeight: 800,
                fontSize: avatar.badge.length > 2 ? 10.5 : 12.5,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                letterSpacing: '-0.02em',
              }}
            >
              {avatar.badge}
            </div>
            <span
              style={{
                position: 'absolute',
                right: -5,
                bottom: -4,
                width: 19,
                height: 19,
                borderRadius: 99,
                background: 'var(--bg-paper)',
                border: '1px solid var(--border-hairline)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: 11,
              }}
            >
              {catIcon}
            </span>
          </div>

          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
              {!isReviewed && (
                <span
                  title="Needs Review (swipe right or click ✓)"
                  style={{
                    width: 8,
                    height: 8,
                    borderRadius: 99,
                    background: 'var(--accent-sol)',
                    display: 'inline-block',
                    flexShrink: 0,
                  }}
                />
              )}
              <span style={{ fontWeight: 700, fontSize: 14 }}>
                {tx.merchant_clean || tx.merchant_raw}
              </span>

              {isBill && (
                <span className="badge badge-fixed">
                  ★ {tx.bill_name || 'Top Bill'}
                </span>
              )}

              {isLinkedTransfer ? (
                <span className="badge badge-flex" title="Auto-linked transfer pair across accounts">
                  ⇄ Linked · {tx.peer_account_name || 'Peer'}
                </span>
              ) : tx.is_transfer === 1 ? (
                <span className="badge badge-neutral">⇄ Transfer</span>
              ) : null}

              {tx.split_parent_id && <span className="badge badge-neutral">✂️ Split</span>}
              {tx.exclude_from_budget === 1 && <span className="badge badge-neutral">No Budget</span>}
              {tx.exclude_from_reports === 1 && <span className="badge badge-neutral">No Reports</span>}
              {tx.is_pending === 1 && <span className="badge badge-neutral">Pending</span>}
              {!tx.category_id && !tx.is_transfer && (
                <span className="badge badge-danger">Uncategorized</span>
              )}

              {tagList.map((tg) => (
                <span key={tg} className="badge badge-neutral">#{tg}</span>
              ))}
            </div>

            <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 2 }}>
              {tx.category_name ? `${tx.category_group_name} › ${tx.category_name}` : 'Tap to categorize'} ·{' '}
              <span style={{ color: 'var(--ink-muted)' }}>
                {tx.account_name}{tx.account_mask ? ` ··${tx.account_mask}` : ''}
              </span>
              {tx.notes ? ` · "${tx.notes}"` : ''}
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
          <span className={`num ${tx.amount > 0 ? 'amt-positive' : ''}`} style={{ fontWeight: 700, fontSize: 14.5 }}>
            {formatMoney(tx.amount, { signed: tx.amount > 0 })}
          </span>

          {onToggleReviewed && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onToggleReviewed(tx);
              }}
              aria-label={isReviewed ? `Mark ${tx.merchant_clean || tx.merchant_raw} unreviewed` : `Mark ${tx.merchant_clean || tx.merchant_raw} reviewed`}
              aria-pressed={isReviewed}
              title={isReviewed ? 'Reviewed (click to mark Needs Review)' : 'Mark Reviewed'}
              style={{
                width: 26,
                height: 26,
                borderRadius: 99,
                border: isReviewed ? 'none' : '1.5px solid var(--border-strong)',
                background: isReviewed ? 'var(--accent-income-soft)' : 'transparent',
                color: isReviewed ? 'var(--accent-income)' : 'var(--ink-muted)',
                fontWeight: 800,
                fontSize: 12,
                cursor: 'pointer',
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              ✓
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
