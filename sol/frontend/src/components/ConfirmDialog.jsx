import { createContext, useCallback, useContext, useRef, useState } from 'react';
import SheetModal from './SheetModal';

const ConfirmContext = createContext(null);

export function ConfirmProvider({ children }) {
  const [dialog, setDialog] = useState(null);
  const resolverRef = useRef(null);

  const confirm = useCallback((options) => {
    const opts = typeof options === 'string' ? { message: options } : options || {};
    return new Promise((resolve) => {
      resolverRef.current = resolve;
      setDialog({
        title: opts.title || 'Confirm Action',
        message: opts.message || '',
        confirmLabel: opts.confirmLabel || 'Confirm',
        cancelLabel: opts.cancelLabel || 'Cancel',
        danger: opts.danger !== undefined ? opts.danger : true,
      });
    });
  }, []);

  const handleResolve = useCallback((result) => {
    const fn = resolverRef.current;
    resolverRef.current = null;
    setDialog(null);
    if (fn) fn(result);
  }, []);

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {dialog && (
        <SheetModal
          title={dialog.title}
          maxWidth={420}
          zIndex={95}
          onClose={() => handleResolve(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
            <p style={{ fontSize: 14, color: 'var(--ink-secondary)', lineHeight: 1.55, whiteSpace: 'pre-line' }}>
              {dialog.message}
            </p>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10 }}>
              <button type="button" className="btn btn-subtle" onClick={() => handleResolve(false)}>
                {dialog.cancelLabel}
              </button>
              <button
                type="button"
                className={`btn ${dialog.danger ? 'btn-danger' : 'btn-primary'}`}
                style={dialog.danger ? { background: 'var(--accent-danger)', color: '#ffffff' } : undefined}
                onClick={() => handleResolve(true)}
                autoFocus
              >
                {dialog.confirmLabel}
              </button>
            </div>
          </div>
        </SheetModal>
      )}
    </ConfirmContext.Provider>
  );
}

export function useConfirm() {
  const ctx = useContext(ConfirmContext);
  return useCallback(
    (options) => {
      if (ctx) return ctx(options);
      return Promise.resolve(true);
    },
    [ctx]
  );
}
