import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

let openSheetLockCount = 0;

export function lockBodyScroll() {
  if (typeof document === 'undefined') return;
  if (openSheetLockCount === 0) {
    document.documentElement.style.overflow = 'hidden';
    document.body.style.overflow = 'hidden';
  }
  openSheetLockCount += 1;
}

export function unlockBodyScroll() {
  if (typeof document === 'undefined') return;
  openSheetLockCount = Math.max(0, openSheetLockCount - 1);
  if (openSheetLockCount === 0) {
    document.documentElement.style.overflow = '';
    document.body.style.overflow = '';
  }
}

/**
 * Native-feeling modal / bottom sheet with touch gestures & full dialog accessibility:
 * - Portaled to document.body so nested sheets (e.g. CategoryPicker inside Inspector) are never clipped
 * - Swipe down on the grab handle, header, or when scrolled to top to dismiss interactively
 * - Swipe right from the left edge of the sheet to dismiss
 * - Tap backdrop or press Escape to dismiss
 * - Traps keyboard focus while open and restores focus to the trigger on close
 */
export default function SheetModal({
  onClose,
  title,
  subtitle,
  maxWidth = 560,
  zIndex = 60,
  headerRight,
  children,
}) {
  const titleId = useId();
  const backdropRef = useRef(null);
  const cardRef = useRef(null);
  const bodyRef = useRef(null);
  const gestureRef = useRef({ active: false, mode: null, startX: 0, startY: 0, startTime: 0 });
  const [dragY, setDragY] = useState(0);
  const [dragX, setDragX] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [vvBox, setVvBox] = useState(() => {
    if (typeof window !== 'undefined' && window.visualViewport) {
      return {
        height: window.visualViewport.height,
        top: window.visualViewport.offsetTop,
      };
    }
    return null;
  });
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (typeof window === 'undefined' || !window.visualViewport) return;
    const vv = window.visualViewport;
    const syncViewport = () => {
      setVvBox({ height: vv.height, top: vv.offsetTop });
    };
    syncViewport();
    vv.addEventListener('resize', syncViewport);
    vv.addEventListener('scroll', syncViewport);
    return () => {
      vv.removeEventListener('resize', syncViewport);
      vv.removeEventListener('scroll', syncViewport);
    };
  }, []);

  useLayoutEffect(() => {
    lockBodyScroll();
    return () => {
      unlockBodyScroll();
    };
  }, []);

  useEffect(() => {
    const backdropEl = backdropRef.current;
    if (!backdropEl) return undefined;
    let lastTouchY = 0;

    function onNativeTouchStart(e) {
      if (e.touches.length === 1) {
        lastTouchY = e.touches[0].clientY;
      }
    }

    function onNativeTouchMove(e) {
      const g = gestureRef.current;
      const inBody = Boolean(e.target?.closest?.('.sheet-body'));
      if (!inBody) {
        if (e.cancelable) e.preventDefault();
        return;
      }
      if (g.mode === 'down' || g.mode === 'right') {
        if (e.cancelable) e.preventDefault();
        return;
      }
      const bodyEl = bodyRef.current;
      if (!bodyEl || e.touches.length !== 1) return;
      const curY = e.touches[0].clientY;
      const dy = curY - lastTouchY;
      lastTouchY = curY;
      const canScroll = bodyEl.scrollHeight > bodyEl.clientHeight + 1;
      if (!canScroll) {
        if (e.cancelable) e.preventDefault();
        return;
      }
      const atTop = bodyEl.scrollTop <= 0;
      const atBottom = bodyEl.scrollTop + bodyEl.clientHeight >= bodyEl.scrollHeight - 1;
      if ((atTop && dy > 0) || (atBottom && dy < 0)) {
        if (e.cancelable) e.preventDefault();
      }
    }

    backdropEl.addEventListener('touchstart', onNativeTouchStart, { passive: true });
    backdropEl.addEventListener('touchmove', onNativeTouchMove, { passive: false });
    return () => {
      backdropEl.removeEventListener('touchstart', onNativeTouchStart);
      backdropEl.removeEventListener('touchmove', onNativeTouchMove);
    };
  }, []);

  useEffect(() => {
    const prevFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;

    // Move focus inside dialog on initial mount only
    const cardEl = cardRef.current;
    if (cardEl && !cardEl.contains(document.activeElement)) {
      const autoEl = cardEl.querySelector('[autofocus]');
      if (autoEl instanceof HTMLElement) {
        autoEl.focus();
      } else {
        cardEl.focus();
      }
    }

    function onKey(e) {
      if (e.key === 'Escape') {
        const sheets = document.querySelectorAll('.sheet-backdrop');
        if (sheets.length > 0 && sheets[sheets.length - 1] !== backdropRef.current) return;
        onCloseRef.current?.();
        return;
      }
      if (e.key === 'Tab' && cardRef.current) {
        const focusables = Array.from(cardRef.current.querySelectorAll(FOCUSABLE_SELECTOR)).filter(
          (el) => el instanceof HTMLElement && el.offsetParent !== null
        );
        if (focusables.length === 0) {
          e.preventDefault();
          cardRef.current.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey) {
          if (document.activeElement === first || document.activeElement === cardRef.current) {
            e.preventDefault();
            last.focus();
          }
        } else if (document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      if (prevFocused && document.contains(prevFocused)) {
        prevFocused.focus();
      }
    };
  }, []);

  function handleTouchStart(e) {
    if (e.touches.length !== 1) return;
    const t = e.touches[0];
    const scrollTop = bodyRef.current ? bodyRef.current.scrollTop : 0;
    const inHeader = Boolean(e.target.closest?.('.sheet-drag-zone'));
    const fromLeftEdge = t.clientX <= 34;

    if (!inHeader && !fromLeftEdge && scrollTop > 2) return;

    gestureRef.current = {
      active: true,
      mode: null,
      startX: t.clientX,
      startY: t.clientY,
      startTime: Date.now(),
      inHeader,
      fromLeftEdge,
    };
  }

  function handleTouchMove(e) {
    const g = gestureRef.current;
    if (!g.active || e.touches.length !== 1) return;
    const t = e.touches[0];
    const dx = t.clientX - g.startX;
    const dy = t.clientY - g.startY;

    if (!g.mode) {
      if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
      if (g.fromLeftEdge && dx > 10 && Math.abs(dx) > Math.abs(dy) * 1.25) {
        g.mode = 'right';
        setDragging(true);
      } else if (dy > 8 && Math.abs(dy) >= Math.abs(dx) * 1.1) {
        const scrollTop = bodyRef.current ? bodyRef.current.scrollTop : 0;
        if (g.inHeader || scrollTop <= 2) {
          g.mode = 'down';
          setDragging(true);
        } else {
          g.active = false;
          return;
        }
      } else {
        g.active = false;
        return;
      }
    }

    if (g.mode === 'down') {
      const clamped = Math.max(0, dy);
      setDragY(clamped);
    } else if (g.mode === 'right') {
      const clamped = Math.max(0, dx);
      setDragX(clamped);
    }
  }

  function handleTouchEnd() {
    const g = gestureRef.current;
    if (!g.active) return;
    const elapsed = Math.max(1, Date.now() - g.startTime);
    const shouldCloseDown = g.mode === 'down' && (dragY > 92 || (dragY > 38 && dragY / elapsed > 0.45));
    const shouldCloseRight = g.mode === 'right' && (dragX > 92 || (dragX > 42 && dragX / elapsed > 0.45));

    gestureRef.current.active = false;
    setDragging(false);

    if (shouldCloseDown || shouldCloseRight) {
      onClose();
    } else {
      setDragY(0);
      setDragX(0);
    }
  }

  const progress = Math.min(1, Math.max(dragY, dragX) / 260);
  const transformStyle =
    dragY > 0
      ? `translate3d(0, ${dragY}px, 0)`
      : dragX > 0
        ? `translate3d(${dragX}px, 0, 0)`
        : 'translate3d(0, 0, 0)';

  const keyboardOpen =
    vvBox !== null && typeof window !== 'undefined' && window.innerHeight - vvBox.height > 100;

  const modalContent = (
    <div
      ref={backdropRef}
      className="modal-backdrop sheet-backdrop"
      style={{
        zIndex,
        backgroundColor: `rgba(8, 11, 18, ${(0.56 * (1 - progress * 0.7)).toFixed(3)})`,
        ...(vvBox
          ? {
              top: `${Math.max(0, Math.round(vvBox.top))}px`,
              height: `${Math.round(vvBox.height)}px`,
              bottom: 'auto',
            }
          : {}),
      }}
      onClick={onClose}
    >
      <div
        ref={cardRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        aria-label={title ? undefined : 'Dialog'}
        tabIndex={-1}
        className="modal-card sheet-card"
        style={{
          maxWidth,
          ...(vvBox && keyboardOpen
            ? {
                maxHeight: `${Math.max(220, Math.round(vvBox.height - 12))}px`,
                paddingBottom: 0,
              }
            : {}),
          transform: transformStyle,
          transition: dragging ? 'none' : 'transform 0.24s var(--ease-drawer)',
          willChange: dragging ? 'transform' : 'auto',
        }}
        onClick={(e) => e.stopPropagation()}
        onTouchStart={handleTouchStart}
        onTouchMove={handleTouchMove}
        onTouchEnd={handleTouchEnd}
        onTouchCancel={handleTouchEnd}
      >
        <div className="sheet-drag-zone">
          <div className="sheet-handle-wrap" aria-hidden="true">
            <div className="sheet-handle" />
          </div>
          {(title || headerRight) && (
            <div className="sheet-header">
              <div style={{ minWidth: 0, flex: 1 }}>
                {title && <h2 id={titleId} className="panel-title">{title}</h2>}
                {subtitle && <p className="panel-subtitle">{subtitle}</p>}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexShrink: 0 }}>
                {headerRight}
                <button
                  type="button"
                  className="icon-close-btn"
                  onClick={onClose}
                  aria-label="Close"
                >
                  <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round">
                    <path d="M18 6L6 18M6 6l12 12" />
                  </svg>
                </button>
              </div>
            </div>
          )}
        </div>

        <div ref={bodyRef} className="sheet-body">
          {children}
        </div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(modalContent, document.body) : modalContent;
}
