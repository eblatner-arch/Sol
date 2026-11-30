import { useEffect, useRef, useState } from 'react';

/**
 * Enables native-feeling swipe-right-from-left-edge to go back in the app.
 * Returns { pullProgress, pulling } so the UI can render a subtle back-chevron indicator.
 */
export function useEdgeSwipeBack({ enabled, onBack }) {
  const stateRef = useRef({ active: false, locked: false, startX: 0, startY: 0, pullPx: 0 });
  const [pullPx, setPullPx] = useState(0);

  useEffect(() => {
    if (!enabled) return undefined;

    function onTouchStart(e) {
      if (e.touches.length !== 1) return;
      // Don't hijack swipe when a modal/sheet is open (the sheet handles its own swipe!)
      if (document.querySelector('.sheet-backdrop')) return;
      const t = e.touches[0];
      // Start within 36px of left edge (slightly wider than iOS edge to work inside HAOS webview too)
      if (t.clientX > 36) return;
      stateRef.current = { active: true, locked: false, startX: t.clientX, startY: t.clientY, pullPx: 0 };
    }

    function onTouchMove(e) {
      const s = stateRef.current;
      if (!s.active || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = t.clientX - s.startX;
      const dy = t.clientY - s.startY;
      if (!s.locked) {
        if (Math.abs(dx) < 10 && Math.abs(dy) < 10) return;
        if (dx > 10 && Math.abs(dx) > Math.abs(dy) * 1.35) {
          s.locked = true;
        } else {
          s.active = false;
          s.pullPx = 0;
          setPullPx(0);
          return;
        }
      }
      const next = Math.min(120, Math.max(0, dx));
      s.pullPx = next;
      setPullPx(next);
    }

    function onTouchEnd() {
      const s = stateRef.current;
      if (!s.active) return;
      s.active = false;
      const pulled = s.pullPx;
      s.pullPx = 0;
      setPullPx(0);
      if (pulled >= 68) {
        onBack();
      }
    }

    window.addEventListener('touchstart', onTouchStart, { passive: true });
    window.addEventListener('touchmove', onTouchMove, { passive: true });
    window.addEventListener('touchend', onTouchEnd, { passive: true });
    window.addEventListener('touchcancel', onTouchEnd, { passive: true });
    return () => {
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
    };
  }, [enabled, onBack]);

  return { pullPx, ready: pullPx >= 68 };
}
