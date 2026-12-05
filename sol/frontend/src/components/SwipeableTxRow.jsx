import { useEffect, useRef, useState } from 'react';
import { formatMoney } from '../api';
import { getCategoryIcon, getMerchantAvatar } from '../categoryMeta';

const ACTION_BTN_WIDTH = 68;
const OPEN_LEFT = -(ACTION_BTN_WIDTH * 3); // -204px exact tray width
const MAX_LEFT = OPEN_LEFT - 14;
const MAX_RIGHT = 104;
const REVIEW_THRESHOLD = 68;
const OPEN_THRESHOLD = -56;

function formatShortTxDate(isoDate) {
  if (!isoDate) return '';
  return new Date(`${isoDate}T12:00:00`).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
  });
}

export default function SwipeableTxRow({
  tx,
  showShortDate = false,
  selectable = false,
  selected = false,
  onToggleSelect,
  onOpenInspector,
  onQuickCategorize,
  onToggleReviewed,
  onQuickHideBudget,
}) {
  const [offsetX, setOffsetX] = useState(0);
  const [swiping, setSwiping] = useState(false);
  const [imgFailed, setImgFailed] = useState(false);
  const rowRef = useRef(null);
  const offsetRef = useRef(0);
  const onToggleReviewedRef = useRef(onToggleReviewed);
  const txRef = useRef(tx);

  useEffect(() => {
    setImgFailed(false);
  }, [tx.merchant_logo_url]);

  useEffect(() => {
    onToggleReviewedRef.current = onToggleReviewed;
    txRef.current = tx;
  }, [onToggleReviewed, tx]);

  const avatar = getMerchantAvatar(tx);
  const catIcon = getCategoryIcon(tx.category_name || '', tx.category_group_name || '', tx.category_icon);
  const isReviewed = Boolean(tx.is_reviewed);
  const isBill = Boolean(tx.is_bill || tx.bill_id);
  const isLinkedTransfer = Boolean(tx.transfer_peer_tx_id);
  const isSplitGroup = Boolean(tx.is_split_group || (Array.isArray(tx.split_children) && tx.split_children.length > 1));
  const splitCount = Array.isArray(tx.split_children) ? tx.split_children.length : 0;
  const splitCatNames = isSplitGroup
    ? Array.from(new Set(tx.split_children.map((c) => c.category_name).filter(Boolean)))
    : [];
  const hasAnyCategory = isSplitGroup
    ? tx.split_children.some((c) => Boolean(c.category_id))
    : Boolean(tx.category_id);

  function setOffset(next) {
    offsetRef.current = next;
    setOffsetX(next);
  }

  // Use native non-passive touchmove so horizontal row swipes lock cleanly
  // without vertical scroll jitter or stale React state closures on fast flicks.
  useEffect(() => {
    const el = rowRef.current;
    if (!el) return undefined;

    const gesture = {
      active: false,
      x: 0,
      y: 0,
      baseOffset: 0,
      lockedAxis: null,
    };

    function onTouchStart(e) {
      if (e.touches.length !== 1) return;
      const t = e.touches[0];
      gesture.active = true;
      gesture.x = t.clientX;
      gesture.y = t.clientY;
      gesture.baseOffset = offsetRef.current;
      gesture.lockedAxis = null;
    }

    function onTouchMove(e) {
      if (!gesture.active || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = t.clientX - gesture.x;
      const dy = t.clientY - gesture.y;

      if (!gesture.lockedAxis) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        if (Math.abs(dx) > Math.abs(dy) * 1.15) {
          gesture.lockedAxis = 'x';
          setSwiping(true);
        } else {
          gesture.lockedAxis = 'y';
          gesture.active = false;
          return;
        }
      }

      if (gesture.lockedAxis !== 'x') return;
      if (e.cancelable) e.preventDefault();

      const next = Math.max(MAX_LEFT, Math.min(MAX_RIGHT, gesture.baseOffset + dx));
      offsetRef.current = next;
      setOffsetX(next);
    }

    function onTouchEnd() {
      if (!gesture.active) return;
      gesture.active = false;
      const wasHorizontal = gesture.lockedAxis === 'x';
      gesture.lockedAxis = null;
      if (!wasHorizontal) return;

      setSwiping(false);
      const cur = offsetRef.current;
      if (cur >= REVIEW_THRESHOLD) {
        offsetRef.current = 0;
        setOffsetX(0);
        if (onToggleReviewedRef.current) onToggleReviewedRef.current(txRef.current);
        return;
      }
      if (cur <= OPEN_THRESHOLD) {
        offsetRef.current = OPEN_LEFT;
        setOffsetX(OPEN_LEFT);
        return;
      }
      offsetRef.current = 0;
      setOffsetX(0);
    }

    el.addEventListener('touchstart', onTouchStart, { passive: true });
    el.addEventListener('touchmove', onTouchMove, { passive: false });
    el.addEventListener('touchend', onTouchEnd, { passive: true });
    el.addEventListener('touchcancel', onTouchEnd, { passive: true });
    return () => {
      el.removeEventListener('touchstart', onTouchStart);
      el.removeEventListener('touchmove', onTouchMove);
      el.removeEventListener('touchend', onTouchEnd);
      el.removeEventListener('touchcancel', onTouchEnd);
    };
  }, []);

  const tagList = (tx.tags || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);

  const trayOpen = offsetX <= OPEN_THRESHOLD;

  return (
    <div
      className="swipe-tx-row"
      style={{
        position: 'relative',
        overflow: 'hidden',
        background: 'var(--bg-paper)',
        borderBottom: '1px solid var(--border-hairline)',
      }}
    >
      {/* Right-swipe green Review reveal */}
      {offsetX > 4 && (
        <div
          aria-hidden="true"
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            paddingLeft: 18,
            gap: 6,
            background: 'var(--accent-income)',
            color: '#ffffff',
            fontWeight: 700,
            fontSize: 12.5,
            pointerEvents: 'none',
          }}
        >
          <span>✓ {isReviewed ? 'Mark Unreviewed' : 'Reviewed'}</span>
        </div>
      )}

      {/* Left-swipe exact 204px (3 x 68px) action tray */}
      {offsetX < -4 && (
        <div
          aria-hidden={!trayOpen}
          style={{
            position: 'absolute',
            top: 0,
            right: 0,
            bottom: 0,
            width: Math.abs(OPEN_LEFT),
            display: 'grid',
            gridTemplateColumns: 'repeat(3, 68px)',
            alignItems: 'stretch',
            pointerEvents: trayOpen ? 'auto' : 'none',
          }}
        >
          <button
            type="button"
            className="swipe-action-btn"
            tabIndex={trayOpen ? 0 : -1}
            style={{ background: 'var(--accent-flex)' }}
            onClick={(e) => {
              e.stopPropagation();
              setOffset(0);
              if (onQuickCategorize) onQuickCategorize(tx);
              else if (onOpenInspector) onOpenInspector(tx, 'details');
            }}
          >
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
              <path d="M20.59 13.41l-7.17 7.17a2 2 0 01-2.83 0L2 12V2h10l8.59 8.59a2 2 0 010 2.82z" />
              <line x1="7" y1="7" x2="7.01" y2="7" />
            </svg>
            <span>Cat</span>
          </button>
          <button
            type="button"
            className="swipe-action-btn"
            tabIndex={trayOpen ? 0 : -1}
            style={{ background: 'var(--accent-fixed)' }}
            onClick={(e) => {
              e.stopPropagation();
              setOffset(0);
              if (onOpenInspector) onOpenInspector(tx, 'split');
            }}
          >
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="6" cy="6" r="3" />
              <circle cx="6" cy="18" r="3" />
              <line x1="20" y1="4" x2="8.12" y2="15.88" />
              <line x1="14.47" y1="14.48" x2="20" y2="20" />
              <line x1="8.12" y1="8.12" x2="12" y2="12" />
            </svg>
            <span>Split</span>
          </button>
          <button
            type="button"
            className="swipe-action-btn"
            tabIndex={trayOpen ? 0 : -1}
            style={{ background: '#475569' }}
            onClick={(e) => {
              e.stopPropagation();
              setOffset(0);
              if (onQuickHideBudget) onQuickHideBudget(tx);
            }}
          >
            <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
              <path d="M17.94 17.94A10.07 10.07 0 0112 20c-7 0-11-8-11-8a18.45 18.45 0 015.06-5.94" />
              <path d="M9.9 4.24A9.12 9.12 0 0112 4c7 0 11 8 11 8a18.5 18.5 0 01-2.16 3.19" />
              <line x1="1" y1="1" x2="23" y2="23" />
            </svg>
            <span>{tx.exclude_from_budget ? 'Unhide' : 'Hide'}</span>
          </button>
        </div>
      )}

      {/* Foreground Row Surface */}
      <div
        ref={rowRef}
        role="button"
        tabIndex={0}
        className="tx-feed-row"
        style={{
          position: 'relative',
          zIndex: 1,
          borderBottom: 'none',
          background: 'var(--bg-paper)',
          opacity: tx.is_hidden ? 0.52 : 1,
          touchAction: 'pan-y',
          transform: `translate3d(${offsetX}px, 0, 0)`,
          transition: swiping ? 'none' : 'transform 0.22s var(--ease-out)',
          willChange: swiping ? 'transform' : 'auto',
        }}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            if (onOpenInspector) onOpenInspector(tx, 'details');
          }
        }}
        onClick={() => {
          if (offsetRef.current !== 0) {
            setOffset(0);
            return;
          }
          if (onOpenInspector) onOpenInspector(tx, 'details');
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 11, minWidth: 0, flex: 1 }}>
          {selectable && (
            <input
              type="checkbox"
              checked={selected}
              onClick={(e) => e.stopPropagation()}
              onChange={() => onToggleSelect && onToggleSelect(tx.id, tx)}
              style={{ width: 16, height: 16, cursor: 'pointer', flexShrink: 0 }}
              aria-label={`Select ${tx.merchant_clean || tx.merchant_raw}`}
            />
          )}

          {/* Brand Logo or Monogram Avatar + Corner Category Badge */}
          <div style={{ position: 'relative', flexShrink: 0 }}>
            {tx.merchant_logo_url && !imgFailed ? (
              <img
                src={tx.merchant_logo_url}
                alt={tx.merchant_clean || tx.merchant_raw || 'Merchant'}
                loading="lazy"
                onError={() => setImgFailed(true)}
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: 12,
                  background: '#ffffff',
                  objectFit: 'contain',
                  padding: 3,
                  border: '1px solid var(--border-hairline)',
                  display: 'block',
                }}
              />
            ) : (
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
            )}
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

              {isSplitGroup ? (
                <span className="badge badge-flex">✂️ Split ({splitCount})</span>
              ) : tx.split_parent_id ? (
                <span className="badge badge-neutral">✂️ Split</span>
              ) : null}
              {tx.exclude_from_budget === 1 && <span className="badge badge-neutral">No Budget</span>}
              {tx.exclude_from_reports === 1 && <span className="badge badge-neutral">No Reports</span>}
              {tx.is_pending === 1 && <span className="badge badge-neutral">Pending</span>}
              {!hasAnyCategory && !tx.is_transfer && (
                <span className="badge badge-danger">Uncategorized</span>
              )}

              {tagList.map((tg) => (
                <span key={tg} className="badge badge-neutral">#{tg}</span>
              ))}
            </div>

            <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', marginTop: 2 }}>
              {showShortDate && tx.tx_date && (
                <>
                  <span className="num" style={{ color: 'var(--ink-muted)' }}>{formatShortTxDate(tx.tx_date)}</span>
                  {' · '}
                </>
              )}
              {isSplitGroup
                ? (splitCatNames.length > 0 ? splitCatNames.join(', ') : `Split (${splitCount} parts)`)
                : (tx.transfer_account_name || tx.peer_account_name)
                  ? `Transfer - ${tx.transfer_account_name || tx.peer_account_name}`
                  : tx.category_name
                    ? `${tx.category_group_name} › ${tx.category_name}`
                    : tx.is_transfer
                      ? 'Transfer'
                      : 'Tap to categorize'}{' '}
              ·{' '}
              <span style={{ color: 'var(--ink-muted)' }}>
                {tx.account_name}{tx.account_mask ? ` ··${tx.account_mask}` : ''}
              </span>
              {tx.counterparty_name && !tx.is_transfer && !tx.transfer_peer_tx_id && !tx.transfer_account_id && (
                <span style={{ color: 'var(--ink-muted)' }}> · via {tx.counterparty_name}</span>
              )}
              {!isSplitGroup && tx.notes ? ` · "${tx.notes}"` : ''}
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
