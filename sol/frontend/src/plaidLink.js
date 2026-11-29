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

export async function openPlaidLinkModal({ linkToken, onSuccess, onExit }) {
  const Plaid = await loadPlaidScript();
  const handler = Plaid.create({
    token: linkToken,
    onSuccess: (publicToken, metadata) => {
      if (onSuccess) onSuccess(publicToken, metadata);
    },
    onExit: (err, metadata) => {
      if (onExit) onExit(err, metadata);
    },
  });
  handler.open();
}
