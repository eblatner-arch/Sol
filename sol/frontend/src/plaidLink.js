let plaidScriptPromise = null;

function loadPlaidScript() {
  if (typeof window !== 'undefined' && window.Plaid) {
    return Promise.resolve(window.Plaid);
  }
  if (plaidScriptPromise) return plaidScriptPromise;

  plaidScriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = 'https://cdn.plaid.com/link/v2/stable/link-initialize.js';
    script.async = true;
    script.onload = () => {
      if (window.Plaid) resolve(window.Plaid);
      else reject(new Error('Plaid Link loaded without window.Plaid'));
    };
    script.onerror = () => {
      plaidScriptPromise = null;
      reject(new Error('Failed to load Plaid Link script from cdn.plaid.com'));
    };
    document.head.appendChild(script);
  });
  return plaidScriptPromise;
}

export async function openPlaidLinkModal({ linkToken, receivedRedirectUri, onSuccess, onExit }) {
  const Plaid = await loadPlaidScript();
  return new Promise((resolve, reject) => {
    let opened = false;
    let openedAt = 0;
    let settled = false;
    let loadTimer = null;
    let handler = null;

    const cleanupTimer = () => {
      if (loadTimer) {
        clearTimeout(loadTimer);
        loadTimer = null;
      }
    };

    const safeDestroy = () => {
      try {
        if (handler && typeof handler.destroy === 'function') {
          handler.destroy();
        }
      } catch {
        // ignore destroy errors
      }
    };

    const config = {
      token: linkToken,
      onLoad: () => {
        if (opened || settled) return;
        opened = true;
        openedAt = Date.now();
        cleanupTimer();
        try {
          handler.open();
          if (!settled) {
            settled = true;
            resolve();
          }
        } catch (err) {
          safeDestroy();
          if (!settled) {
            settled = true;
            reject(err);
          }
        }
      },
      onSuccess: (publicToken, metadata) => {
        cleanupTimer();
        const elapsedMs = openedAt ? Date.now() - openedAt : 0;
        safeDestroy();
        if (!settled) {
          settled = true;
          resolve();
        }
        if (onSuccess) onSuccess(publicToken, metadata, { elapsedMs });
      },
      onExit: (err, metadata) => {
        cleanupTimer();
        if (err) {
          console.error(
            '[Sol Plaid Link] onExit error:',
            err,
            'link_session_id:',
            metadata?.link_session_id || null
          );
        }
        safeDestroy();
        if (!settled) {
          settled = true;
          resolve();
        }
        if (onExit) onExit(err, metadata);
      },
    };
    if (receivedRedirectUri) {
      config.receivedRedirectUri = receivedRedirectUri;
    }

    try {
      handler = Plaid.create(config);
    } catch (err) {
      reject(err);
      return;
    }

    loadTimer = setTimeout(() => {
      if (!opened && !settled) {
        settled = true;
        safeDestroy();
        reject(new Error('Plaid Link timed out while initializing. Please try again.'));
      }
    }, 15000);
  });
}
