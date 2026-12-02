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
    let settled = false;
    let loadTimer = null;

    const cleanupTimer = () => {
      if (loadTimer) {
        clearTimeout(loadTimer);
        loadTimer = null;
      }
    };

    const config = {
      token: linkToken,
      onLoad: () => {
        if (opened || settled) return;
        opened = true;
        cleanupTimer();
        try {
          handler.open();
          if (!settled) {
            settled = true;
            resolve();
          }
        } catch (err) {
          if (!settled) {
            settled = true;
            reject(err);
          }
        }
      },
      onSuccess: (publicToken, metadata) => {
        cleanupTimer();
        if (!settled) {
          settled = true;
          resolve();
        }
        if (onSuccess) onSuccess(publicToken, metadata);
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

    let handler;
    try {
      handler = Plaid.create(config);
    } catch (err) {
      reject(err);
      return;
    }

    loadTimer = setTimeout(() => {
      if (!opened && !settled) {
        settled = true;
        reject(new Error('Plaid Link timed out while initializing. Please try again.'));
      }
    }, 15000);
  });
}
