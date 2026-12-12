const GROUP_STYLES = {
  food: { icon: '🍽️', color: '#c9522b', tint: 'rgba(201, 82, 43, 0.10)' },
  entertainment: { icon: '🎬', color: '#246fa1', tint: 'rgba(36, 111, 161, 0.10)' },
  housing: { icon: '🏠', color: '#247a57', tint: 'rgba(36, 122, 87, 0.10)' },
  auto: { icon: '🚗', color: '#be7416', tint: 'rgba(190, 116, 22, 0.10)' },
  shopping: { icon: '🛍️', color: '#a64d68', tint: 'rgba(166, 77, 104, 0.10)' },
  health: { icon: '💪', color: '#2a7c76', tint: 'rgba(42, 124, 118, 0.10)' },
  travel: { icon: '✈️', color: '#4a6482', tint: 'rgba(74, 100, 130, 0.10)' },
  income: { icon: '💰', color: '#247a57', tint: 'rgba(36, 122, 87, 0.11)' },
  transfer: { icon: '⇄', color: '#64748b', tint: 'rgba(100, 116, 139, 0.10)' },
};

const FALLBACK_PALETTE = [
  { icon: '📊', color: '#c9522b', tint: 'rgba(201, 82, 43, 0.10)' },
  { icon: '🧭', color: '#246fa1', tint: 'rgba(36, 111, 161, 0.10)' },
  { icon: '🌿', color: '#247a57', tint: 'rgba(36, 122, 87, 0.10)' },
  { icon: '⚡', color: '#be7416', tint: 'rgba(190, 116, 22, 0.10)' },
  { icon: '📦', color: '#4a6482', tint: 'rgba(74, 100, 130, 0.10)' },
];

export function getGroupVisual(groupName = '', idx = 0) {
  const low = String(groupName || '').toLowerCase();
  if (low.includes('food') || low.includes('dining')) return GROUP_STYLES.food;
  if (low.includes('entertain')) return GROUP_STYLES.entertainment;
  if (low.includes('hous') || low.includes('home')) return GROUP_STYLES.housing;
  if (low.includes('auto') || low.includes('transport') || low.includes('car')) return GROUP_STYLES.auto;
  if (low.includes('shop')) return GROUP_STYLES.shopping;
  if (low.includes('health') || low.includes('medical') || low.includes('well')) return GROUP_STYLES.health;
  if (low.includes('travel') || low.includes('vacation') || low.includes('life')) return GROUP_STYLES.travel;
  if (low.includes('income')) return GROUP_STYLES.income;
  if (low.includes('transfer') || low.includes('ignore')) return GROUP_STYLES.transfer;
  const numIdx = typeof idx === 'number' && Number.isFinite(idx) ? Math.abs(Math.trunc(idx)) : 0;
  return FALLBACK_PALETTE[numIdx % FALLBACK_PALETTE.length];
}

export function getCategoryIcon(categoryName = '', groupName = '', explicitIcon = null) {
  if (explicitIcon) return explicitIcon;
  const low = categoryName.toLowerCase();
  if (low.includes('grocer')) return '🛒';
  if (low.includes('restaur') || low.includes('dining')) return '🍝';
  if (low.includes('coffee') || low.includes('cafe')) return '☕';
  if (low.includes('stream') || low.includes('sub')) return '📺';
  if (low.includes('movie') || low.includes('event') || low.includes('concert')) return '🎟️';
  if (low.includes('hobb') || low.includes('game')) return '🎮';
  if (low.includes('mortgage') || low.includes('rent')) return '🏡';
  if (low.includes('utilit') || low.includes('electric')) return '⚡';
  if (low.includes('internet') || low.includes('phone')) return '🌐';
  if (low.includes('maint') || low.includes('hardware') || low.includes('suppl')) return '🧰';
  if (low.includes('gas') || low.includes('ev') || low.includes('charg')) return '⛽';
  if (low.includes('insur')) return '🛡️';
  if (low.includes('park') || low.includes('transit') || low.includes('toll')) return '🅿️';
  if (low.includes('cloth')) return '👕';
  if (low.includes('electr')) return '💻';
  if (low.includes('gift')) return '🎁';
  if (low.includes('essential') || low.includes('house')) return '🧴';
  if (low.includes('medic') || low.includes('pharm') || low.includes('dent')) return '🩺';
  if (low.includes('fit') || low.includes('gym')) return '🧗';
  if (low.includes('flight') || low.includes('lodg')) return '✈️';
  if (low.includes('pet') || low.includes('fam')) return '🐾';
  if (low.includes('paycheck') || low.includes('salary')) return '💵';
  if (low.includes('dividend') || low.includes('interest')) return '📈';
  if (low.includes('credit card') || low.includes('transfer')) return '⇄';
  return getGroupVisual(groupName).icon;
}

export function getMerchantAvatar(tx) {
  if (tx?.brand_badge && tx?.brand_color) {
    return { badge: tx.brand_badge, color: tx.brand_color };
  }
  const text = (tx?.merchant_clean || tx?.merchant_raw || 'TX').trim();
  const words = text.split(/[\s&\-/]+/).filter(Boolean);
  const badge = words.length >= 2
    ? (words[0][0] + words[1][0]).toUpperCase()
    : text.slice(0, 2).toUpperCase();
  const colors = ['#c9522b', '#246fa1', '#2a7c76', '#be7416', '#4a6482', '#247a57', '#a64d68'];
  let sum = 0;
  for (let i = 0; i < text.length; i += 1) sum += text.charCodeAt(i);
  return { badge, color: colors[sum % colors.length] };
}

export function getAccountGroupLabel(accountType = '', displayGroup = '') {
  const override = String(displayGroup || '').trim();
  if (override) return override;
  switch (accountType) {
    case 'checking':
    case 'savings':
      return 'Cash & Banking';
    case 'credit':
      return 'Credit Cards';
    case 'investment':
      return 'Investments & Retirement';
    case 'asset':
      return 'Real Estate & Assets';
    case 'loan':
      return 'Loans & Mortgages';
    default:
      return 'Other Accounts';
  }
}

export function getMonthPacePercent(monthStr) {
  const now = new Date();
  const curMonth = now.toISOString().slice(0, 7);
  if (monthStr < curMonth) return 100;
  if (monthStr > curMonth) return 0;
  const [y, m] = monthStr.split('-').map(Number);
  const daysInMonth = new Date(y, m, 0).getDate();
  return Math.min(100, Math.max(3, Math.round((now.getDate() / daysInMonth) * 100)));
}

export function getDaysRemainingInMonth(monthStr) {
  const now = new Date();
  const curMonth = now.toISOString().slice(0, 7);
  if (monthStr !== curMonth) return 0;
  const [y, m] = monthStr.split('-').map(Number);
  const daysInMonth = new Date(y, m, 0).getDate();
  return Math.max(1, daysInMonth - now.getDate() + 1);
}

export const BALANCE_SERIES_COLORS = [
  '#ea580c', // Sol ember
  '#10b981', // Emerald
  '#0ea5e9', // Sky
  '#f59e0b', // Amber
  '#14b8a6', // Teal
  '#3b82f6', // Blue
  '#ec4899', // Rose
  '#84cc16', // Lime
];
