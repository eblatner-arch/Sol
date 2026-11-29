import { useEffect, useRef, useState } from 'react';

const DRAWER_WIDTH = 276;

/**
 * Interactive slide-out left navigation drawer gesture:
 * - Swipe right from the left edge (<= 38px) when closed to interactively pull out the menu
 * - Swipe left anywhere when open to smoothly dismiss the drawer
 */
export function useLeftDrawerSwipe({ isOpen, onOpen, onClose }) {
  const ref = useRef({ active: false, locked: false, mode: null, startX: 0, startY: 0, startTime: 0 });
  const [dragOffset, setDragOffset] = useState(null); // null = idle; number in [0, DRAWER_WIDTH] = current open px

  useEffect(() => {
    function onTouchStart(e) {
      if (e.touches.length !== 1) return;
      if (document.querySelector('.sheet-backdrop')) return;
      const t = e.touches[0];

      if (!isOpen && t.clientX > 38) return;

      ref.current = {
        active: true,
        locked: false,
        mode: isOpen ? 'closing' : 'opening',
        startX: t.clientX,
        startY: t.clientY,
        startTime: Date.now(),
      };
    }

    function onTouchMove(e) {
      const s = ref.current;
      if (!s.active || e.touches.length !== 1) return;
      const t = e.touches[0];
      const dx = t.clientX - s.startX;
      const dy = t.clientY - s.startY;

      if (!s.locked) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
        const validDir = (s.mode === 'opening' && dx > 8) || (s.mode === 'closing' && dx < -8);
        if (validDir && Math.abs(dx) > Math.abs(dy) * 1.25) {
          s.locked = true;
        } else {
          s.active = false;
          setDragOffset(null);
          return;
        }
      }

      if (s.mode === 'opening') {
        setDragOffset(Math.min(DRAWER_WIDTH, Math.max(0, dx)));
      } else {
        setDragOffset(Math.min(DRAWER_WIDTH, Math.max(0, DRAWER_WIDTH + dx)));
      }
    }

    function onTouchEnd() {
      const s = ref.current;
      if (!s.active) return;
      s.active = false;
      const elapsed = Math.max(1, Date.now() - s.startTime);

      setDragOffset((prev) => {
        if (prev === null) return null;
        if (s.mode === 'opening') {
          if (prev > DRAWER_WIDTH * 0.34 || (prev > 42 && prev / elapsed > 0.4)) {
            setTimeout(() => onOpen(), 0);
          }
        } else if (prev < DRAWER_WIDTH * 0.68 || (DRAWER_WIDTH - prev > 42 && (DRAWER_WIDTH - prev) / elapsed > 0.4)) {
          setTimeout(() => onClose(), 0);
        }
        return null;
      });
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
  }, [isOpen, onOpen, onClose]);

  return { dragOffset, drawerWidth: DRAWER_WIDTH };
}
