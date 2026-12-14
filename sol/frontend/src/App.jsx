import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { api, clearApiCache, formatMoney, formatMonthLabel, formatMonthShort, shiftMonth } from './api';
import AccountsPanel from './components/AccountsPanel';
import ErrorBoundary from './components/ErrorBoundary';
import { openPlaidLinkModal } from './plaidLink';
import SheetModal, { lockBodyScroll, unlockBodyScroll } from './components/SheetModal';
import { useLeftDrawerSwipe } from './hooks/useLeftDrawerSwipe';
import AccountHistoryView from './views/AccountHistoryView';
import BudgetView from './views/BudgetView';
import CheckInImportView from './views/CheckInImportView';
import DashboardView from './views/DashboardView';
import RecurringView from './views/RecurringView';
import ReportsView from './views/ReportsView';
import SettingsView from './views/SettingsView';
import TransactionsView from './views/TransactionsView';

function isStandalonePwa() {
  if (typeof window === 'undefined') return false;
  return Boolean(
    window.navigator?.standalone === true ||
    window.matchMedia?.('(display-mode: standalone)')?.matches
  );
}

const MONTH_TABS = new Set(['budget', 'recurring']);
const ACCOUNT_HISTORY_META = {
  id: 'account_history',
  label: 'Balance History',
  title: 'Balance History',
};

const NAV_ITEMS = [
  {
    id: 'dashboard',
    label: 'Home',
    title: 'Overview',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M3 10.5L12 3l9 7.5V20a1 1 0 01-1 1h-5.5v-6h-5v6H4a1 1 0 01-1-1v-9.5z" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'accounts',
    label: 'Accounts',
    title: 'Accounts',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <rect x="2" y="5" width="20" height="14" rx="2.5" />
        <path d="M2 10h20" />
        <path d="M6 15h4" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'budget',
    label: 'Spending Plan',
    title: 'Spending Plan',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <rect x="3" y="4" width="18" height="16" rx="3" />
        <path d="M7 9h10M7 13h6M7 17h8" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'recurring',
    label: 'Recurring',
    title: 'Recurring',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <path d="M17 2l4 4-4 4" />
        <path d="M3 11v-1a4 4 0 014-4h14" />
        <path d="M7 22l-4-4 4-4" />
        <path d="M21 13v1a4 4 0 01-4 4H3" />
      </svg>
    ),
  },
  {
    id: 'transactions',
    label: 'Transactions',
    title: 'Transactions',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M4 7h16M4 12h16M4 17h12" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'investments',
    targetTab: 'account_history',
    targetFilter: { group: 'investments' },
    label: 'Investments',
    title: 'Investments',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
        <polyline points="22 7 13.5 15.5 8.5 10.5 2 17" />
        <polyline points="16 7 22 7 22 13" />
      </svg>
    ),
  },
  {
    id: 'reports',
    label: 'Reports',
    title: 'Reports',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M11 3.055A9.001 9.001 0 1020.945 13H11V3.055z" />
        <path d="M20.488 9H15V3.512A9.025 9.025 0 0120.488 9z" />
      </svg>
    ),
  },
  {
    id: 'checkin',
    label: 'Import & Export',
    title: 'Import & Export',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'settings',
    label: 'Settings',
    title: 'Settings',
    icon: (
      <svg aria-hidden="true" className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <circle cx="12" cy="12" r="3" />
        <path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33h.09a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82v.09a1.65 1.65 0 001.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z" />
      </svg>
    ),
  },
];

export default function App() {
  const [activeTab, setActiveTab] = useState('dashboard');
  const [txFilter, setTxFilter] = useState({});
  const [navHistory, setNavHistory] = useState([]);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [currentMonth] = useState(() => new Date().toISOString().slice(0, 7));
  const [month, setMonth] = useState(currentMonth);
  const [navCounter, setNavCounter] = useState(0);
  const [statusBarGuardTop, setStatusBarGuardTop] = useState(5);

  useEffect(() => {
    if (!isStandalonePwa()) return undefined;
    const raf = window.requestAnimationFrame(() => setStatusBarGuardTop(0));
    return () => window.cancelAnimationFrame(raf);
  }, []);

  const [theme, setTheme] = useState(() => {
    try {
      const saved = localStorage.getItem('sol-theme');
      if (saved === 'dark' || saved === 'light') return saved;
    } catch {
      // ignore storage access issues
    }
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    const metaThemeColor = document.querySelector('meta[name="theme-color"]');
    if (metaThemeColor) {
      metaThemeColor.setAttribute('content', theme === 'dark' ? '#121417' : '#f5f2eb');
    }
    try {
      localStorage.setItem('sol-theme', theme);
    } catch {
      // ignore
    }
  }, [theme]);

  const [dashboard, setDashboard] = useState(null);
  const [categoriesTree, setCategoriesTree] = useState({ groups: [], categories: [] });
  const [billsList, setBillsList] = useState([]);
  const [seeding, setSeeding] = useState(false);
  const [toastMsg, setToastMsg] = useState(null);
  const [alertsOpen, setAlertsOpen] = useState(false);
  const [alertsOverride, setAlertsOverride] = useState(null);

  const notify = useCallback((msg) => {
    setToastMsg(msg);
  }, []);

  useEffect(() => {
    if (!toastMsg) return undefined;
    const t = setTimeout(() => setToastMsg(null), 3200);
    return () => clearTimeout(t);
  }, [toastMsg]);

  const coreReqRef = useRef(0);
  const navHistoryRef = useRef([]);

  const scheduleBackgroundPrefetch = useCallback((targetMonth, accountsList = []) => {
    if (typeof window === 'undefined') return;
    const run = () => {
      api.prefetchBackground(targetMonth, accountsList);
    };
    if (typeof window.requestIdleCallback === 'function') {
      window.requestIdleCallback(run, { timeout: 600 });
    } else {
      setTimeout(run, 120);
    }
  }, []);

  const loadCoreData = useCallback((targetMonth = month) => {
    const reqId = ++coreReqRef.current;
    return Promise.all([
      api.getDashboard(targetMonth),
      api.getCategories(),
      api.getBills(),
    ])
      .then(([dashRes, catRes, billsRes]) => {
        if (reqId !== coreReqRef.current) return;
        setDashboard(dashRes);
        setCategoriesTree(catRes);
        setBillsList(billsRes.bills || []);
        setAlertsOverride(null);
        scheduleBackgroundPrefetch(targetMonth, dashRes?.accounts || []);
      })
      .catch((err) => {
        if (reqId === coreReqRef.current) notify(err.message);
      });
  }, [month, notify, scheduleBackgroundPrefetch]);

  useEffect(() => {
    const reqId = ++coreReqRef.current;
    Promise.all([
      api.getDashboard(month),
      api.getCategories(),
      api.getBills(),
    ])
      .then(([dashRes, catRes, billsRes]) => {
        if (reqId !== coreReqRef.current) return;
        setDashboard(dashRes);
        setCategoriesTree(catRes);
        setBillsList(billsRes.bills || []);
        scheduleBackgroundPrefetch(month, dashRes?.accounts || []);
      })
      .catch((err) => {
        if (reqId === coreReqRef.current) notify(err.message);
      });
  }, [month, notify, scheduleBackgroundPrefetch]);

  // Live SSE push stream + iOS PWA wake-up refresh (so Gemini MCP edits & add-on updates appear without force-closing)
  const serverVersionRef = useRef(null);
  const dataVersionRef = useRef(0);
  const liveRefreshTimerRef = useRef(null);
  const loadCoreDataRef = useRef(loadCoreData);
  const monthRef = useRef(month);

  useEffect(() => {
    loadCoreDataRef.current = loadCoreData;
    monthRef.current = month;
  }, [loadCoreData, month]);

  // Resume Plaid OAuth Link flow if redirected back with ?oauth_state_id=...
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    if (!params.get('oauth_state_id')) return;
    let saved = null;
    try {
      const raw = sessionStorage.getItem('sol-plaid-oauth-state');
      if (raw) saved = JSON.parse(raw);
    } catch {
      saved = null;
    }
    if (!saved?.linkToken) return;
    const receivedRedirectUri = window.location.href;
    try {
      const cleanUrl = `${window.location.pathname}${window.location.hash || ''}`;
      window.history.replaceState(window.history.state, '', cleanUrl);
    } catch {
      // ignore
    }
    openPlaidLinkModal({
      linkToken: saved.linkToken,
      receivedRedirectUri,
      onSuccess: async (publicToken, metadata) => {
        try {
          sessionStorage.removeItem('sol-plaid-oauth-state');
        } catch {
          // ignore
        }
        try {
          if (saved.updateInstitutionId) {
            const syncRes = await api.completeReauthSync(saved.updateInstitutionId);
            const syncOkMs = syncRes?.plaid_last_update_at
              ? new Date(syncRes.plaid_last_update_at).getTime()
              : NaN;
            const syncFailMs = syncRes?.plaid_last_failed_at
              ? new Date(syncRes.plaid_last_failed_at).getTime()
              : NaN;
            const staleThresholdMs =
              (saved.productScope === 'investments' ? 72 : 48) * 3600 * 1000;
            const stillStaleAfterSync =
              !Number.isNaN(syncOkMs) && Date.now() - syncOkMs > staleThresholdMs;
            const stillPendingRefresh =
              !syncRes?.last_error_code &&
              ((!Number.isNaN(syncFailMs) && (Number.isNaN(syncOkMs) || syncFailMs > syncOkMs)) ||
                stillStaleAfterSync);
            notify(
              stillPendingRefresh
                ? 'Connection verified via OAuth · background bank refresh runs asynchronously'
                : 'Reconnected bank via OAuth & synced'
            );
          } else {
            const instName = metadata?.institution?.name || 'Plaid Institution';
            const plaidInstId = metadata?.institution?.institution_id || null;
            const res = await api.exchangePlaidToken({
              public_token: publicToken,
              institution_name: instName,
              plaid_institution_id: plaidInstId,
              product_scope: saved.productScope || 'transactions',
              force_duplicate: true,
            });
            const takenOver = res?.initial_sync?.accounts_taken_over || 0;
            notify(
              takenOver > 0
                ? `Connected "${instName}" & linked ${takenOver} existing manual account(s)`
                : `Connected "${instName}" & ran initial sync`
            );
          }
          await loadCoreDataRef.current(monthRef.current);
          window.dispatchEvent(new CustomEvent('sol:data-changed', { detail: { source: 'plaid_oauth' } }));
        } catch (err) {
          notify(err.message);
        }
      },
      onExit: () => {
        try {
          sessionStorage.removeItem('sol-plaid-oauth-state');
        } catch {
          // ignore
        }
      },
    }).catch((err) => notify(err.message));
  }, [notify]);

  useEffect(() => {
    let es = null;
    let reconnectTimer = null;
    let closed = false;

    function scheduleLiveRefresh(detail = {}) {
      if (liveRefreshTimerRef.current) clearTimeout(liveRefreshTimerRef.current);
      liveRefreshTimerRef.current = setTimeout(() => {
        liveRefreshTimerRef.current = null;
        clearApiCache();
        loadCoreDataRef.current(monthRef.current);
        window.dispatchEvent(new CustomEvent('sol:data-changed', { detail }));
      }, 180);
    }

    function connectStream() {
      if (closed || typeof window === 'undefined' || typeof EventSource === 'undefined') return;
      if (document.visibilityState === 'hidden') return;
      if (es && es.readyState !== EventSource.CLOSED) return;
      try {
        es = new EventSource('./api/events');
        es.addEventListener('hello', (evt) => {
          try {
            const data = JSON.parse(evt.data || '{}');
            if (data.app_version) {
              if (serverVersionRef.current && serverVersionRef.current !== data.app_version) {
                window.location.reload();
                return;
              }
              serverVersionRef.current = data.app_version;
            }
            if (typeof data.version === 'number') {
              if (dataVersionRef.current > 0 && data.version > dataVersionRef.current) {
                scheduleLiveRefresh({ source: 'reconnect', version: data.version });
              }
              dataVersionRef.current = Math.max(dataVersionRef.current, data.version);
            }
          } catch {
            // ignore malformed hello
          }
        });
        es.addEventListener('data_changed', (evt) => {
          try {
            const data = JSON.parse(evt.data || '{}');
            if (typeof data.version === 'number') {
              dataVersionRef.current = Math.max(dataVersionRef.current, data.version);
            }
            scheduleLiveRefresh(data);
          } catch {
            scheduleLiveRefresh({ source: 'sse' });
          }
        });
        es.onerror = () => {
          if (es) {
            es.close();
            es = null;
          }
          if (!closed && document.visibilityState !== 'hidden' && !reconnectTimer) {
            reconnectTimer = setTimeout(() => {
              reconnectTimer = null;
              connectStream();
            }, 3000);
          }
        };
      } catch {
        // ignore if EventSource unavailable
      }
    }

    function handleWake() {
      if (document.visibilityState === 'hidden') return;
      scheduleLiveRefresh({ source: 'resume' });
      if (es) {
        es.close();
        es = null;
      }
      connectStream();
    }

    function handleVisibility() {
      if (document.visibilityState === 'visible') {
        handleWake();
      } else if (es) {
        es.close();
        es = null;
      }
    }

    connectStream();
    document.addEventListener('visibilitychange', handleVisibility);
    window.addEventListener('pageshow', handleWake);
    window.addEventListener('focus', handleWake);
    window.addEventListener('online', handleWake);

    return () => {
      closed = true;
      if (liveRefreshTimerRef.current) clearTimeout(liveRefreshTimerRef.current);
      if (reconnectTimer) clearTimeout(reconnectTimer);
      if (es) es.close();
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('pageshow', handleWake);
      window.removeEventListener('focus', handleWake);
      window.removeEventListener('online', handleWake);
    };
  }, []);

  const activeMeta =
    activeTab === 'account_history'
      ? txFilter?.group === 'investments'
        ? { id: 'investments', label: 'Investments', title: 'Investments' }
        : ACCOUNT_HISTORY_META
      : NAV_ITEMS.find((n) => n.id === activeTab) || NAV_ITEMS[0];

  useEffect(() => {
    document.title = `${activeMeta.label} · Sol`;
  }, [activeMeta]);

  const pendingRestoreScrollRef = useRef(0);

  // Sync browser history so native back gestures navigate within Sol
  useEffect(() => {
    try {
      window.history.replaceState({ solTab: 'dashboard', solFilter: {} }, '');
    } catch {
      // ignore
    }
    function onPopState(e) {
      if (e.state && e.state.solTab) {
        setDrawerOpen(false);
        const prev = navHistoryRef.current;
        const last = prev[prev.length - 1];
        pendingRestoreScrollRef.current = last && last.tab === e.state.solTab ? (last.scrollY || 0) : 0;
        const nextHist = prev.slice(0, -1);
        navHistoryRef.current = nextHist;
        setNavHistory(nextHist);
        setActiveTab(e.state.solTab);
        setTxFilter(e.state.solFilter || {});
        setNavCounter((c) => c + 1);
      }
    }
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  useEffect(() => {
    function onResize() {
      if (window.innerWidth > 780) setDrawerOpen(false);
    }
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  useEffect(() => {
    setDrawerOpen(false);
  }, [activeTab, navCounter]);

  useLayoutEffect(() => {
    if (!drawerOpen) return undefined;
    lockBodyScroll();
    return () => {
      unlockBodyScroll();
    };
  }, [drawerOpen]);

  useEffect(() => {
    if (!drawerOpen) return undefined;
    function onKey(e) {
      if (e.key === 'Escape') setDrawerOpen(false);
    }
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
    };
  }, [drawerOpen]);

  useLayoutEffect(() => {
    const targetY = pendingRestoreScrollRef.current || 0;
    pendingRestoreScrollRef.current = 0;
    window.scrollTo({ top: targetY, left: 0, behavior: 'auto' });
    document.documentElement.scrollTop = targetY;
    document.body.scrollTop = targetY;
    if (targetY > 0) {
      const raf = window.requestAnimationFrame(() => {
        if (Math.abs(window.scrollY - targetY) > 2) {
          window.scrollTo({ top: targetY, left: 0, behavior: 'auto' });
        }
      });
      return () => window.cancelAnimationFrame(raf);
    }
    return undefined;
  }, [activeTab, navCounter]);

  const handleNavigate = useCallback((tabId, filter = {}) => {
    setDrawerOpen(false);
    const currentScrollY =
      window.scrollY ?? document.documentElement.scrollTop ?? document.body.scrollTop ?? 0;
    pendingRestoreScrollRef.current = 0;
    if (!(tabId === activeTab && Object.keys(filter).length === 0)) {
      const nextHist = [
        ...navHistoryRef.current.slice(-14),
        { tab: activeTab, filter: txFilter, scrollY: currentScrollY },
      ];
      navHistoryRef.current = nextHist;
      setNavHistory(nextHist);
    }
    setTxFilter(filter);
    setNavCounter((c) => c + 1);
    setActiveTab(tabId);
    try {
      // In standalone iOS PWA mode, avoid pushing history entries so native edge-swipe-back
      // cannot render a stale cached page/drawer snapshot on top of the current view.
      if (isStandalonePwa()) {
        window.history.replaceState({ solTab: tabId, solFilter: filter }, '');
      } else {
        window.history.pushState({ solTab: tabId, solFilter: filter }, '');
      }
    } catch {
      // ignore
    }
  }, [activeTab, txFilter]);

  const handleGoBack = useCallback(() => {
    setDrawerOpen(false);
    const prev = navHistoryRef.current;
    if (prev.length === 0) return;
    const last = prev[prev.length - 1];
    pendingRestoreScrollRef.current = last.scrollY || 0;
    const nextHist = prev.slice(0, -1);
    navHistoryRef.current = nextHist;
    setNavHistory(nextHist);
    setActiveTab(last.tab);
    setTxFilter(last.filter || {});
    setNavCounter((c) => c + 1);
  }, []);

  const handleOpenDrawer = useCallback(() => setDrawerOpen(true), []);
  const handleCloseDrawer = useCallback(() => setDrawerOpen(false), []);

  const { dragOffset, drawerWidth } = useLeftDrawerSwipe({
    isOpen: drawerOpen,
    onOpen: handleOpenDrawer,
    onClose: handleCloseDrawer,
    resetKey: `${activeTab}-${navCounter}`,
  });

  async function handleSeedDemo() {
    setSeeding(true);
    try {
      const res = await api.seedDemo();
      notify(res.seeded ? `Loaded ${res.transactions_created} sample transactions` : res.message);
      await loadCoreData(month);
    } catch (err) {
      notify(err.message);
    } finally {
      setSeeding(false);
    }
  }

  const alertsPayload = alertsOverride || dashboard?.alerts || { count: 0, has_errors: false, alerts: [] };
  const alertsList = alertsPayload.alerts || [];
  const alertsCount = alertsList.length;

  const refreshAlerts = useCallback(() => {
    api
      .getAlerts()
      .then((fresh) => setAlertsOverride(fresh))
      .catch(() => {
        // keep existing alerts
      });
  }, []);

  useEffect(() => {
    const onDirty = () => refreshAlerts();
    const onFocus = () => refreshAlerts();
    window.addEventListener('sol:alerts-dirty', onDirty);
    window.addEventListener('focus', onFocus);
    return () => {
      window.removeEventListener('sol:alerts-dirty', onDirty);
      window.removeEventListener('focus', onFocus);
    };
  }, [refreshAlerts]);

  useEffect(() => {
    refreshAlerts();
  }, [activeTab, refreshAlerts]);

  async function handleOpenAlerts() {
    setAlertsOpen(true);
    refreshAlerts();
  }

  async function handleClearAlert(alert) {
    try {
      const fresh = await api.clearAlert({
        source: alert.source,
        account_id: alert.account_id ?? undefined,
        alert_id: alert.id ?? undefined,
      });
      setAlertsOverride(fresh);
      notify('Alert dismissed');
      await loadCoreData(month);
    } catch (err) {
      notify(err.message);
    }
  }

  const [syncBannerDismissed, setSyncBannerDismissed] = useState(false);
  const unhealthyInstitutions = dashboard?.sync_health?.unhealthy_institutions || [];
  const accounts = dashboard?.accounts || [];
  const showMonthStepper = MONTH_TABS.has(activeTab);

  const drawerVisible = drawerOpen || dragOffset !== null;
  const openPx = dragOffset !== null ? dragOffset : drawerOpen ? drawerWidth : 0;
  const drawerProgress = Math.max(0, Math.min(1, openPx / drawerWidth));

  function renderNavContents(isDrawer = false) {
    return (
      <>
        <div className="brand-lockup">
          <div style={{ display: 'flex', alignItems: 'center', gap: 11 }}>
            <span className="brand-icon" aria-hidden="true">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                <path d="M5 14.5a7 7 0 0114 0" stroke="var(--accent-sol)" strokeWidth="2.1" strokeLinecap="round" />
                <path d="M3 17.5h18" stroke="var(--ink-primary)" strokeWidth="1.7" strokeLinecap="round" />
                <path d="M6.5 20.5h11" stroke="var(--ink-muted)" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
            </span>
            <div>
              <div className="brand-title">Sol</div>
              <div className="brand-subtitle">Household Finance</div>
            </div>
          </div>
          {isDrawer ? (
            <button
              type="button"
              className="icon-close-btn"
              onClick={() => setDrawerOpen(false)}
              aria-label="Close menu"
            >
              <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round">
                <path d="M18 6L6 18M6 6l12 12" />
              </svg>
            </button>
          ) : (
            <button
              type="button"
              className="theme-icon-btn"
              onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
              title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
              aria-label="Toggle theme"
            >
              {theme === 'dark' ? (
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
                </svg>
              ) : (
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
                </svg>
              )}
            </button>
          )}
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => {
            const targetTab = item.targetTab || item.id;
            const targetFilter = item.targetFilter || {};
            const isActive =
              item.id === 'investments'
                ? activeTab === 'account_history' &&
                  txFilter?.group !== 'zillow' &&
                  txFilter?.group !== 'properties' &&
                  txFilter?.group !== 'real_estate' &&
                  !accounts.some(
                    (a) =>
                      Number(a.id) === Number(txFilter?.account_id) &&
                      (Boolean((a.zillow_zpid || '').trim()) || a.account_type === 'asset')
                  )
                : activeTab === item.id;
            return (
              <button
                key={`${isDrawer ? 'drw-' : ''}${item.id}`}
                id={isDrawer ? undefined : `nav-${item.id}`}
                type="button"
                className={`nav-btn ${isActive ? 'active' : ''}`}
                aria-current={isActive ? 'page' : undefined}
                onClick={() => handleNavigate(targetTab, targetFilter)}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="sidebar-footer">
          <div>Portable Exports</div>
          <div style={{ display: 'flex', gap: 8 }}>
            <a href="./api/export/monarch.zip" download style={{ color: 'var(--accent-sol)', textDecoration: 'none', fontWeight: 700 }}>
              Monarch
            </a>
            <span>·</span>
            <a href="./api/export/simplifi.zip" download style={{ color: 'var(--accent-sol)', textDecoration: 'none', fontWeight: 700 }}>
              Simplifi
            </a>
            <span>·</span>
            <a href="./api/export/sqlite" download style={{ color: 'var(--ink-secondary)', textDecoration: 'none', fontWeight: 600 }}>
              SQLite
            </a>
          </div>
        </div>
      </>
    );
  }

  return (
    <div className="app-shell">
      {isStandalonePwa() && (
        <div
          className="ios-statusbar-guard"
          aria-hidden="true"
          style={{ top: statusBarGuardTop }}
        />
      )}
      {/* Desktop Permanent Left Sidebar */}
      <aside className="sidebar" aria-label="Primary navigation">
        {renderNavContents(false)}
      </aside>

      {/* Mobile Pull-Out Left Hamburger Drawer */}
      {drawerVisible && (
        <div
          className="drawer-backdrop"
          style={{
            backgroundColor: `rgba(8, 11, 18, ${(0.54 * drawerProgress).toFixed(3)})`,
            transition: dragOffset !== null ? 'none' : 'background-color 0.24s var(--ease-drawer)',
          }}
          onClick={() => setDrawerOpen(false)}
        >
          <aside
            className="mobile-drawer"
            aria-label="Mobile menu"
            style={{
              width: drawerWidth,
              transform: `translate3d(${openPx - drawerWidth}px, 0, 0)`,
              transition: dragOffset !== null ? 'none' : 'transform 0.24s var(--ease-drawer)',
              willChange: dragOffset !== null ? 'transform' : 'auto',
            }}
            onClick={(e) => e.stopPropagation()}
          >
            {renderNavContents(true)}
          </aside>
        </div>
      )}

      <div className="workspace">
        <header className="topbar">
          <div className="topbar-left">
            <button
              type="button"
              className="menu-icon-btn"
              onClick={() => setDrawerOpen(true)}
              aria-label="Open menu"
              title="Open menu (or swipe from left edge)"
            >
              <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round">
                <path d="M4 7h16M4 12h16M4 17h16" />
              </svg>
            </button>

            {navHistory.length > 0 && (
              <button
                type="button"
                className="back-icon-btn"
                onClick={handleGoBack}
                aria-label="Go back"
                title="Back"
              >
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M15 18l-6-6 6-6" />
                </svg>
              </button>
            )}
            <h1 className="page-heading">{activeMeta.title}</h1>
          </div>

          <div className="topbar-controls">
            {showMonthStepper && (
              <div className="month-stepper" role="group" aria-label="Selected month">
                <button
                  id="btn-prev-month"
                  type="button"
                  onClick={() => setMonth((m) => shiftMonth(m, -1))}
                  title="Previous month"
                  aria-label="Previous month"
                >
                  ‹
                </button>
                <span className="month-label">
                  <span className="month-label-full">{formatMonthLabel(month)}</span>
                  <span className="month-label-short">{formatMonthShort(month)}</span>
                </span>
                <button
                  id="btn-next-month"
                  type="button"
                  onClick={() => setMonth((m) => shiftMonth(m, 1))}
                  title="Next month"
                  aria-label="Next month"
                >
                  ›
                </button>
              </div>
            )}

            {showMonthStepper && month !== currentMonth && (
              <button
                type="button"
                className="btn btn-subtle btn-sm"
                onClick={() => setMonth(currentMonth)}
              >
                Today
              </button>
            )}

            <button
              type="button"
              className={`notif-bell-btn ${alertsCount > 0 ? 'has-alerts' : ''}`}
              onClick={handleOpenAlerts}
              title={alertsCount > 0 ? `${alertsCount} alert(s) need attention` : 'Notifications — All clear'}
              aria-label={alertsCount > 0 ? `${alertsCount} notifications` : 'Notifications'}
            >
              <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                <path d="M18 8A6 6 0 006 8c0 7-3 9-3 9h18s-3-2-3-9" />
                <path d="M13.73 21a2 2 0 01-3.46 0" />
              </svg>
              {alertsCount > 0 && (
                <span className="notif-bell-badge">{alertsCount > 9 ? '9+' : alertsCount}</span>
              )}
            </button>

            <button
              type="button"
              className="theme-icon-btn"
              onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
              title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
              aria-label="Toggle theme"
            >
              {theme === 'dark' ? (
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
                </svg>
              ) : (
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
                </svg>
              )}
            </button>
          </div>
        </header>

        <main className="content-container">
          {unhealthyInstitutions.length > 0 && !syncBannerDismissed && (() => {
            const hasActionReq = unhealthyInstitutions.some((i) => i.health?.state === 'action_required');
            const needsReconnect = unhealthyInstitutions.some((i) => i.health?.needs_reconnect !== false);
            return (
              <section
                className="sync-banner"
                role="alert"
                style={
                  !hasActionReq
                    ? { borderColor: 'rgba(217, 119, 6, 0.4)', background: 'rgba(217, 119, 6, 0.08)' }
                    : undefined
                }
              >
                <div>
                  <div className="sync-banner-title">
                    {hasActionReq
                      ? `Bank connection needs attention (${unhealthyInstitutions.length})`
                      : `Bank sync degraded (${unhealthyInstitutions.length})`}
                  </div>
                  <div className="sync-banner-detail">
                    {unhealthyInstitutions
                      .map((i) => {
                        const modeLabel = i.health?.label || 'Degraded';
                        const reasonText = i.health?.reason || i.last_error;
                        return `${i.name} · ${modeLabel}${reasonText ? ` (${reasonText})` : ''}`;
                      })
                      .join(' · ')}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <button
                    type="button"
                    className={`btn btn-sm ${hasActionReq ? 'btn-danger' : 'btn-subtle'}`}
                    onClick={() => handleNavigate('settings', { subTab: 'plaid' })}
                  >
                    {hasActionReq && needsReconnect ? 'Reconnect' : 'Check Connections'}
                  </button>
                  {!hasActionReq && (
                    <button
                      type="button"
                      className="btn btn-subtle btn-sm"
                      onClick={() => setSyncBannerDismissed(true)}
                      aria-label="Dismiss"
                    >
                      Dismiss
                    </button>
                  )}
                </div>
              </section>
            );
          })()}

          <ErrorBoundary key={`eb-${activeTab}-${navCounter}`} onGoHome={() => handleNavigate('dashboard')}>
            {activeTab === 'dashboard' && (
              <DashboardView
                dashboard={dashboard}
                categoriesTree={categoriesTree}
                bills={billsList}
                onNavigate={handleNavigate}
                onRefresh={() => loadCoreData(month)}
                onSeedDemo={handleSeedDemo}
                seeding={seeding}
                notify={notify}
              />
            )}

            {activeTab === 'accounts' && (
              <AccountsPanel
                accounts={accounts}
                serverGroupOrder={dashboard?.account_group_order}
                onNavigate={handleNavigate}
                onRefresh={() => loadCoreData(month)}
                notify={notify}
                showEmptyState
              />
            )}

            {activeTab === 'budget' && (
              <BudgetView
                month={month}
                budget={dashboard?.budget}
                categoriesTree={categoriesTree}
                onRefresh={() => loadCoreData(month)}
                notify={notify}
                onNavigate={handleNavigate}
              />
            )}

            {activeTab === 'recurring' && (
              <RecurringView
                month={month}
                budget={dashboard?.budget}
                categoriesTree={categoriesTree}
                accounts={accounts}
                onRefresh={() => loadCoreData(month)}
                onNavigate={handleNavigate}
                notify={notify}
              />
            )}

            {activeTab === 'transactions' && (
              <TransactionsView
                key={`tx-${navCounter}`}
                month={month}
                budget={dashboard?.budget}
                accounts={accounts}
                categoriesTree={categoriesTree}
                bills={billsList}
                initialFilter={txFilter}
                onDataChanged={() => loadCoreData(month)}
                onNavigate={handleNavigate}
                notify={notify}
              />
            )}

            {activeTab === 'account_history' && (
              <AccountHistoryView
                key={`hist-${navCounter}`}
                accounts={accounts}
                initialFilter={txFilter}
                onDataChanged={() => loadCoreData(month)}
                onNavigate={handleNavigate}
                notify={notify}
              />
            )}

            {activeTab === 'reports' && (
              <ReportsView
                key={`rep-${navCounter}`}
                month={month}
                accounts={accounts}
                categoriesTree={categoriesTree}
                bills={billsList}
                initialFilter={txFilter}
                onDataChanged={() => loadCoreData(month)}
                onNavigate={handleNavigate}
                notify={notify}
              />
            )}

            {activeTab === 'checkin' && (
              <CheckInImportView
                accounts={accounts}
                onDataChanged={() => loadCoreData(month)}
                notify={notify}
              />
            )}

            {activeTab === 'settings' && (
              <SettingsView
                key={`settings-${navCounter}`}
                initialSubTab={txFilter.subTab || 'categories'}
                accounts={accounts}
                categoriesTree={categoriesTree}
                bills={billsList}
                onDataChanged={() => loadCoreData(month)}
                notify={notify}
              />
            )}
          </ErrorBoundary>
        </main>
      </div>

      {alertsOpen && (
        <SheetModal
          title={alertsCount > 0 ? `Notifications (${alertsCount})` : 'Notifications'}
          maxWidth={480}
          onClose={() => setAlertsOpen(false)}
        >
          <div className="panel-body" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {alertsCount === 0 ? (
              <div
                style={{
                  padding: '20px 14px',
                  borderRadius: 'var(--radius-sm)',
                  background: 'var(--bg-subtle)',
                  border: '1px solid var(--border-hairline)',
                  textAlign: 'center',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  gap: 6,
                }}
              >
                <span aria-hidden="true" style={{ fontSize: 22, color: 'var(--accent-income)' }}>✓</span>
                <div style={{ fontWeight: 700, fontSize: 14 }}>All systems healthy</div>
              </div>
            ) : (
              alertsList.map((alert) => {
                const isWarn = alert.severity === 'warning';
                return (
                <div
                  key={alert.id}
                  style={{
                    padding: 13,
                    borderRadius: 'var(--radius-sm)',
                    border: '1px solid var(--border-hairline)',
                    background: isWarn ? 'rgba(245, 158, 11, 0.12)' : 'var(--accent-danger-soft)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 8,
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                    <span
                      className="badge"
                      style={{
                        background: isWarn ? '#d97706' : 'var(--accent-danger)',
                        color: '#ffffff',
                        fontSize: 11,
                        fontWeight: 700,
                      }}
                    >
                      {alert.source_label || alert.source}
                    </span>
                    {alert.dismissible && (
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm"
                        style={{ padding: '2px 8px', fontSize: 11.5 }}
                        onClick={() => handleClearAlert(alert)}
                      >
                        Dismiss
                      </button>
                    )}
                  </div>
                  <div style={{ fontWeight: 700, fontSize: 14, color: 'var(--ink-primary)' }}>
                    {alert.title}
                  </div>
                  {alert.detail && (
                    <div style={{ fontSize: 12.5, color: 'var(--ink-secondary)', lineHeight: 1.45, wordBreak: 'break-word' }}>
                      {alert.detail}
                    </div>
                  )}
                  <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap', marginTop: 2 }}>
                    {alert.bill_id && alert.new_expected_amount && (
                      <button
                        type="button"
                        className="btn btn-subtle btn-sm"
                        onClick={async () => {
                          try {
                            await api.updateBill(alert.bill_id, { expected_amount: alert.new_expected_amount });
                            await handleClearAlert(alert);
                            notify(`Updated recurring target to ${formatMoney(alert.new_expected_amount)}`);
                          } catch (err) {
                            notify(err.message);
                          }
                        }}
                      >
                        Update to {formatMoney(alert.new_expected_amount)}
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => {
                        setAlertsOpen(false);
                        handleNavigate(alert.action_tab || 'settings', {
                          subTab: alert.action_subtab || 'plaid',
                        });
                      }}
                    >
                      {alert.action_label || 'Open Settings'}
                    </button>
                  </div>
                </div>
                );
              })
            )}
          </div>
        </SheetModal>
      )}

      {toastMsg && (
        <div className="toast" role="status" aria-live="polite">
          {toastMsg}
        </div>
      )}
    </div>
  );
}
