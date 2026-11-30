import { useEffect, useRef, useState } from 'react';

const DRAWER_WIDTH = 276;
const MOBILE_BREAKPOINT = 780;
const EDGE_GUARD_PX = 24;

function isHorizontallyScrollable(el) {
  let node = el;
  while (node && node !== document.body) {
    if (node.classList?.contains('pill-rail') || node.classList?.contains('segmented') || node.classList?.contains('table-wrap')) {
      if (node.scrollWidth > node.clientWidth + 4) return true;
    }
    node = node.parentElement;
  }
  return false;
}

function isInteractiveElement(el) {
  return Boolean(
    el?.closest?.('button, a, input, textarea, select, label, [role="button"], [contenteditable="true"]')
  );
}

/**
 * Safari/PWA-safe slide-out left navigation drawer gesture:
 * - Blocks accidental iOS PWA left-edge swipe-back navigation via a non-passive touchstart
 *   edge guard (without interfering with taps on interactive controls, scrolling, or row swipes).
 * - Only activates on mobile viewports (<= 780px) so the mobile drawer never overlaps the desktop sidebar.
 * - Immediately cancels any in-flight drag whenever navigation occurs (`resetKey`) or `isOpen` changes.
 */
export function useLeftDrawerSwipe({ isOpen, onOpen, onClose, resetKey }) {
  const ref = useRef({ active: false, locked: false, mode: null, startX: 0, startY: 0, startTime: 0, offset: null });
  const [dragOffset, setDragOffset] = useState(null);

  useEffect(() => {
    ref.current.active = false;
    ref.current.locked = false;
    ref.current.offset = null;
    setDragOffset(null);
  }, [isOpen, resetKey]);

  useEffect(() => {
    function onTouchStart(e) {
      if (e.touches.length !== 1) return;
      const t = e.touches[0];
      const target = e.target;
      const hasSheet = Boolean(document.querySelector('.sheet-backdrop'));
      const inSwipeRow = Boolean(
        target?.closest?.('.swipe-tx-row, [data-no-drawer-swipe="true"], [data-no-drawer-swipe]')
      );

      // Guard iOS PWA left-edge bezel so native swipe-to-go-back cannot trigger or overlap drawers
      if (
        t.clientX <= EDGE_GUARD_PX &&
        !hasSheet &&
        !inSwipeRow &&
        !isInteractiveElement(target) &&
        e.cancelable
      ) {
        e.preventDefault();
      }

      if (window.innerWidth > MOBILE_BREAKPOINT) return;
      if (hasSheet) return;

      if (!isOpen) {
        const inTopbar = Boolean(target?.closest?.('.topbar'));
        if (!inTopbar) {
          if (inSwipeRow) return;
          if (target?.closest?.('input, textarea, select, [contenteditable="true"]')) return;
          if (isHorizontallyScrollable(target)) return;
          if (t.clientX > Math.max(220, window.innerWidth * 0.72)) return;
        }
      }

      ref.current = {
        active: true,
        locked: false,
        mode: isOpen ? 'closing' : 'opening',
        startX: t.clientX,
        startY: t.clientY,
        startTime: Date.now(),
        offset: null,
      };
    }

    function onTouchMove(e) {
      const s = ref.current;
      if (!s.active || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = t.clientX - s.startX;
      const dy = t.clientY - s.startY;

      if (!s.locked) {
        if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
        const validDir = (s.mode === 'opening' && dx > 10) || (s.mode === 'closing' && dx < -10);
        if (validDir && Math.abs(dx) > Math.abs(dy) * 1.45) {
          s.locked = true;
        } else {
          s.active = false;
          s.offset = null;
          setDragOffset(null);
          return;
        }
      }

      if (e.cancelable) e.preventDefault();

      const nextOffset =
        s.mode === 'opening'
          ? Math.min(DRAWER_WIDTH, Math.max(0, dx))
          : Math.min(DRAWER_WIDTH, Math.max(0, DRAWER_WIDTH + dx));
      s.offset = nextOffset;
      setDragOffset(nextOffset);
    }

    function onTouchEnd() {
      const s = ref.current;
      if (!s.active) return;
      s.active = false;
      const prev = s.offset;
      s.offset = null;
      const elapsed = Math.max(1, Date.now() - s.startTime);

      setDragOffset(null);
      if (prev === null) return;
      if (s.mode === 'opening') {
        if (prev > DRAWER_WIDTH * 0.3 || (prev > 44 && prev / elapsed > 0.38)) {
          onOpen();
        }
      } else if (prev < DRAWER_WIDTH * 0.7 || (DRAWER_WIDTH - prev > 44 && (DRAWER_WIDTH - prev) / elapsed > 0.38)) {
        onClose();
      }
    }

    window.addEventListener('touchstart', onTouchStart, { passive: false });
    window.addEventListener('touchmove', onTouchMove, { passive: false });
    window.addEventListener('touchend', onTouchEnd, { passive: true });
    window.addEventListener('touchcancel', onTouchEnd, { passive: true });
    return () => {
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
    };
  }, [isOpen, onOpen, onClose]);

  return { dragOffset, drawerWidth: DRAWER_WIDTH };
}
