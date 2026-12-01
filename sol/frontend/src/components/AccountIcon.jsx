import { useState } from 'react';

const KNOWN_BRANDS = [
  { test: /\b(bank of america|bofa|\bboa\b)\b/i, label: 'BA', bg: '#012169', fg: '#ffffff' },
  { test: /\b(merrill|\bml\b)\b/i, label: 'ML', bg: '#012169', fg: '#ffffff' },
  { test: /\bally\b/i, label: 'a', bg: '#501850', fg: '#ffffff', boldLower: true },
  { test: /\bchase\b/i, label: 'CH', bg: '#117ACA', fg: '#ffffff' },
  { test: /\bfidelity\b/i, label: 'F', bg: '#4E8A3E', fg: '#ffffff' },
  { test: /\b(charles schwab|schwab)\b/i, label: 'CS', bg: '#00A0DF', fg: '#ffffff' },
  { test: /\bvanguard\b/i, label: 'V', bg: '#96151D', fg: '#ffffff' },
  { test: /\b(american express|amex)\b/i, label: 'AX', bg: '#006FCF', fg: '#ffffff' },
  { test: /\bcapital one\b/i, label: 'C1', bg: '#D03027', fg: '#ffffff' },
  { test: /\b(citibank|citi)\b/i, label: 'citi', bg: '#003B70', fg: '#ffffff', boldLower: true },
  { test: /\bwells fargo\b/i, label: 'WF', bg: '#D71E28', fg: '#ffffff' },
  { test: /\bdiscover\b/i, label: 'D', bg: '#E55C20', fg: '#ffffff' },
  { test: /\bmarcus\b/i, label: 'M', bg: '#1D2939', fg: '#ffffff' },
  { test: /\bsofi\b/i, label: 'SF', bg: '#00A2C7', fg: '#ffffff' },
  { test: /\brobinhood\b/i, label: 'RH', bg: '#00C805', fg: '#0b0e14' },
  { test: /\bapple\b/i, label: 'AP', bg: '#1C1C1E', fg: '#ffffff' },
  { test: /\bpaypal\b/i, label: 'PP', bg: '#003087', fg: '#ffffff' },
  { test: /\bvenmo\b/i, label: 'V', bg: '#008CFF', fg: '#ffffff' },
  { test: /\bwealthfront\b/i, label: 'WF', bg: '#4840BB', fg: '#ffffff' },
  { test: /\bbetterment\b/i, label: 'B', bg: '#0047BB', fg: '#ffffff' },
  { test: /\busaa\b/i, label: 'US', bg: '#003366', fg: '#ffffff' },
  { test: /\bnavy federal\b/i, label: 'NF', bg: '#003865', fg: '#ffffff' },
  { test: /\bpnc\b/i, label: 'PNC', bg: '#F58025', fg: '#ffffff' },
  { test: /\btd bank\b/i, label: 'TD', bg: '#008A00', fg: '#ffffff' },
  { test: /\bu\.?s\.?\s*bank\b/i, label: 'USB', bg: '#0C2074', fg: '#ffffff' },
  { test: /\bbilt\b/i, label: 'B', bg: '#111827', fg: '#ffffff' },
  { test: /\bsynchrony\b/i, label: 'SY', bg: '#1B365D', fg: '#ffffff' },
  { test: /\brocket\b/i, label: 'RK', bg: '#D62B1F', fg: '#ffffff' },
  { test: /\btreasury\b/i, label: 'TD', bg: '#1E3A5F', fg: '#ffffff' },
  { test: /\bcoinbase\b/i, label: 'CB', bg: '#0052FF', fg: '#ffffff' },
  { test: /\be\*?trade\b/i, label: 'ET', bg: '#6633CC', fg: '#ffffff' },
  { test: /\bempower\b/i, label: 'EM', bg: '#0033A0', fg: '#ffffff' },
  { test: /\btiaa\b/i, label: 'TI', bg: '#0066A4', fg: '#ffffff' },
  { test: /\bprincipal\b/i, label: 'PR', bg: '#0063A3', fg: '#ffffff' },
  { test: /\bbarclays\b/i, label: 'BC', bg: '#00AEEF', fg: '#ffffff' },
  { test: /\bhsbc\b/i, label: 'HS', bg: '#DB0011', fg: '#ffffff' },
  { test: /\bgoldman\b/i, label: 'GS', bg: '#1E3A5F', fg: '#ffffff' },
  { test: /\bmorgan stanley\b/i, label: 'MS', bg: '#002B5C', fg: '#ffffff' },
];

function matchBrand(instName, acctName) {
  const hay = `${instName || ''} ${acctName || ''}`.trim();
  if (!hay) return null;
  for (const b of KNOWN_BRANDS) {
    if (b.test.test(hay)) return b;
  }
  return null;
}

function getInitials(text) {
  const clean = String(text || '')
    .replace(/[^a-zA-Z0-9\s]/g, ' ')
    .trim();
  if (!clean) return '';
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase();
}

function ZillowSvg({ size }) {
  const iconPx = Math.round(size * 0.56);
  return (
    <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M12 3.2L3 10.4v2.1l9-7.1 9 7.1v-2.1L12 3.2z"
        fill="#ffffff"
      />
      <path
        d="M6.2 11.8h11.6v2l-6.4 4.8h6.6v2.2H6v-2l6.4-4.8H6.2v-2.2z"
        fill="#ffffff"
      />
    </svg>
  );
}

function ChaseSvg({ size }) {
  const iconPx = Math.round(size * 0.6);
  const wedge = 'M8.5 3.8H15.5L18.2 6.5V7.9H8.5Z';
  return (
    <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d={wedge} fill="#ffffff" />
      <path d={wedge} fill="#ffffff" transform="rotate(90 12 12)" />
      <path d={wedge} fill="#ffffff" transform="rotate(180 12 12)" />
      <path d={wedge} fill="#ffffff" transform="rotate(270 12 12)" />
    </svg>
  );
}

function AccountTypeSvg({ accountType, size }) {
  const iconPx = Math.round(size * 0.5);
  const t = (accountType || '').toLowerCase();
  if (t === 'credit') {
    return (
      <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <rect x="2" y="5" width="20" height="14" rx="2.5" />
        <line x1="2" y1="10" x2="22" y2="10" />
      </svg>
    );
  }
  if (t === 'investment') {
    return (
      <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polyline points="22 7 13.5 15.5 8.5 10.5 2 17" />
        <polyline points="16 7 22 7 22 13" />
      </svg>
    );
  }
  if (t === 'asset') {
    return (
      <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 10.5L12 3l9 7.5" />
        <path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5" />
      </svg>
    );
  }
  if (t === 'loan') {
    return (
      <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 21h18" />
        <path d="M5 21V7l7-4 7 4v14" />
        <path d="M9 21v-6h6v6" />
      </svg>
    );
  }
  // checking / savings / default bank
  return (
    <svg width={iconPx} height={iconPx} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 10h18" />
      <path d="M4 10V8l8-5 8 5v2" />
      <path d="M6 10v8M10 10v8M14 10v8M18 10v8" />
      <path d="M3 18h18" />
    </svg>
  );
}

/**
 * Circular Monarch-style institution / account logo avatar.
 * Renders official Plaid 152x152 PNG logos when cached, crisp Zillow SVG for Zillow
 * properties, recognizable brand circles for major banks, or clean account-type icons.
 */
export default function AccountIcon({
  account = null,
  institution = null,
  size = 36,
  className = '',
}) {
  const [imgFailed, setImgFailed] = useState(false);

  const logoBase64 = (
    account?.institution_logo ||
    institution?.logo_base64 ||
    ''
  ).trim();
  const primaryColor = (
    account?.institution_color ||
    institution?.primary_color ||
    ''
  ).trim();
  const instName = (
    account?.institution_name ||
    institution?.name ||
    ''
  ).trim();
  const acctName = (account?.name || '').trim();
  const acctType = (account?.account_type || '').toLowerCase();
  const isZillow =
    Boolean((account?.zillow_zpid || '').trim()) ||
    instName.toLowerCase() === 'zillow';
  const isChase = !isZillow && /\b(chase|jpmorgan chase)\b/i.test(`${instName} ${acctName}`);

  const baseStyle = {
    width: size,
    height: size,
    borderRadius: '50%',
    flexShrink: 0,
    display: 'inline-flex',
    alignItems: 'center',
    justifyContent: 'center',
    overflow: 'hidden',
    userSelect: 'none',
  };

  if (isZillow) {
    return (
      <span
        className={`account-icon-circle ${className}`}
        style={{
          ...baseStyle,
          background: '#006AFF',
          border: '1px solid rgba(255, 255, 255, 0.14)',
        }}
        aria-hidden="true"
      >
        <ZillowSvg size={size} />
      </span>
    );
  }

  if (isChase) {
    return (
      <span
        className={`account-icon-circle ${className}`}
        style={{
          ...baseStyle,
          background: '#117ACA',
          border: '1px solid rgba(255, 255, 255, 0.14)',
        }}
        aria-hidden="true"
      >
        <ChaseSvg size={size} />
      </span>
    );
  }

  if (logoBase64 && !imgFailed) {
    const src = logoBase64.startsWith('data:')
      ? logoBase64
      : `data:image/png;base64,${logoBase64}`;
    return (
      <span
        className={`account-icon-circle ${className}`}
        style={{
          ...baseStyle,
          background: '#ffffff',
          border: '1px solid var(--border-hairline)',
        }}
        aria-hidden="true"
      >
        <img
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => setImgFailed(true)}
          style={{
            width: '100%',
            height: '100%',
            objectFit: 'cover',
            display: 'block',
          }}
        />
      </span>
    );
  }

  const brand = matchBrand(instName, acctName);
  if (brand) {
    const fontSize =
      brand.label.length >= 3
        ? Math.max(9, Math.round(size * 0.28))
        : brand.boldLower && brand.label.length === 1
          ? Math.round(size * 0.56)
          : Math.max(11, Math.round(size * 0.36));
    return (
      <span
        className={`account-icon-circle ${className}`}
        style={{
          ...baseStyle,
          background: primaryColor || brand.bg,
          color: brand.fg,
          fontWeight: 800,
          fontSize,
          letterSpacing: brand.label.length > 1 ? '-0.04em' : '0',
          lineHeight: 1,
          border: '1px solid rgba(255, 255, 255, 0.12)',
        }}
        aria-hidden="true"
      >
        {brand.label}
      </span>
    );
  }

  if (primaryColor && instName) {
    return (
      <span
        className={`account-icon-circle ${className}`}
        style={{
          ...baseStyle,
          background: primaryColor,
          color: '#ffffff',
          fontWeight: 800,
          fontSize: Math.max(11, Math.round(size * 0.35)),
          letterSpacing: '-0.03em',
          lineHeight: 1,
          border: '1px solid rgba(255, 255, 255, 0.12)',
        }}
        aria-hidden="true"
      >
        {getInitials(instName)}
      </span>
    );
  }

  return (
    <span
      className={`account-icon-circle ${className}`}
      style={{
        ...baseStyle,
        background: 'var(--bg-subtle)',
        color: 'var(--ink-secondary)',
        border: '1px solid var(--border-hairline)',
      }}
      aria-hidden="true"
    >
      <AccountTypeSvg accountType={acctType} size={size} />
    </span>
  );
}
