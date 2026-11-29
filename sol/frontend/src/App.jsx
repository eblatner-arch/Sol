import { useCallback, useEffect, useState } from 'react';
import { api, formatMonthLabel, shiftMonth } from './api';
import ErrorBoundary from './components/ErrorBoundary';
import { useEdgeSwipeBack } from './hooks/useEdgeSwipeBack';
import BudgetView from './views/BudgetView';
import CheckInImportView from './views/CheckInImportView';
import DashboardView from './views/DashboardView';
import ReportsView from './views/ReportsView';
import SettingsView from './views/SettingsView';
import TransactionsView from './views/TransactionsView';

const MONTH_TABS = new Set(['dashboard', 'budget', 'transactions', 'reports']);

const NAV_ITEMS = [
  {
    id: 'dashboard',
    label: 'Home',
    shortLabel: 'Home',
    title: 'Overview',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M3 10.5L12 3l9 7.5V20a1 1 0 01-1 1h-5.5v-6h-5v6H4a1 1 0 01-1-1v-9.5z" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'budget',
    label: 'Spending Plan',
    shortLabel: 'Plan',
    title: 'Spending Plan',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <rect x="3" y="4" width="18" height="16" rx="3" />
        <path d="M7 9h10M7 13h6M7 17h8" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'transactions',
    label: 'Transactions',
    shortLabel: 'Activity',
    title: 'Transactions',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M4 7h16M4 12h16M4 17h12" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'reports',
    label: 'Reports',
    shortLabel: 'Reports',
    title: 'Reports',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M11 3.055A9.001 9.001 0 1020.945 13H11V3.055z" />
        <path d="M20.488 9H15V3.512A9.025 9.025 0 0120.488 9z" />
      </svg>
    ),
  },
  {
    id: 'checkin',
    label: 'Import',
    shortLabel: 'Import',
    title: 'Import & Check-In',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'settings',
    label: 'Settings',
    shortLabel: 'Settings',
    title: 'Settings',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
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
  const [currentMonth] = useState(() => new Date().toISOString().slice(0, 7));
  const [month, setMonth] = useState(currentMonth);
  const [navCounter, setNavCounter] = useState(0);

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

  const notify = useCallback((msg) => {
    setToastMsg(msg);
  }, []);

  useEffect(() => {
    if (!toastMsg) return undefined;
    const t = setTimeout(() => setToastMsg(null), 3200);
    return () => clearTimeout(t);
  }, [toastMsg]);

  const loadCoreData = useCallback((targetMonth = month) => {
    return Promise.all([
      api.getDashboard(targetMonth),
      api.getCategories(),
      api.getBills(),
    ])
      .then(([dashRes, catRes, billsRes]) => {
        setDashboard(dashRes);
        setCategoriesTree(catRes);
        setBillsList(billsRes.bills || []);
      })
      .catch((err) => notify(err.message));
  }, [month, notify]);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.getDashboard(month),
      api.getCategories(),
      api.getBills(),
    ])
      .then(([dashRes, catRes, billsRes]) => {
        if (!active) return;
        setDashboard(dashRes);
        setCategoriesTree(catRes);
        setBillsList(billsRes.bills || []);
      })
      .catch((err) => {
        if (active) notify(err.message);
      });
    return () => {
      active = false;
    };
  }, [month, notify]);

  const activeMeta = NAV_ITEMS.find((n) => n.id === activeTab) || NAV_ITEMS[0];

  useEffect(() => {
    document.title = `${activeMeta.label} · Sol`;
  }, [activeMeta]);

  // Keep browser history in sync so iOS Safari edge-swipe goes back inside Sol
  useEffect(() => {
    try {
      window.history.replaceState({ solTab: 'dashboard', solFilter: {} }, '');
    } catch {
      // ignore sandboxed iframe history restrictions
    }
    function onPopState(e) {
      if (e.state && e.state.solTab) {
        setActiveTab(e.state.solTab);
        setTxFilter(e.state.solFilter || {});
        setNavCounter((c) => c + 1);
        setNavHistory((prev) => prev.slice(0, -1));
      }
    }
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const handleNavigate = useCallback((tabId, filter = {}) => {
    setNavHistory((prev) => {
      if (tabId === activeTab && Object.keys(filter).length === 0) return prev;
      return [...prev.slice(-14), { tab: activeTab, filter: txFilter }];
    });
    setTxFilter(filter);
    setNavCounter((c) => c + 1);
    setActiveTab(tabId);
    try {
      window.history.pushState({ solTab: tabId, solFilter: filter }, '');
    } catch {
      // ignore
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }, [activeTab, txFilter]);

  const handleGoBack = useCallback(() => {
    setNavHistory((prev) => {
      if (prev.length === 0) return prev;
      const last = prev[prev.length - 1];
      setActiveTab(last.tab);
      setTxFilter(last.filter || {});
      setNavCounter((c) => c + 1);
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return prev.slice(0, -1);
    });
  }, []);

  const edgeSwipe = useEdgeSwipeBack({
    enabled: navHistory.length > 0,
    onBack: handleGoBack,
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

  const unhealthyInstitutions = dashboard?.sync_health?.unhealthy_institutions || [];
  const accounts = dashboard?.accounts || [];
  const showMonthStepper = MONTH_TABS.has(activeTab);

  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Primary navigation">
        <div className="brand-lockup">
          <div style={{ display: 'flex', alignItems: 'center', gap: 11 }}>
            <img src="./icon-192.png" alt="Sol icon" className="brand-icon" />
            <div>
              <div className="brand-title">Sol</div>
              <div className="brand-subtitle">Household Finance</div>
            </div>
          </div>
          <button
            type="button"
            className="theme-icon-btn"
            onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
            title="Toggle Light / Dark Mode"
            aria-label="Toggle theme"
          >
            {theme === 'dark' ? '☀' : '☾'}
          </button>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              id={`nav-${item.id}`}
              type="button"
              className={`nav-btn ${activeTab === item.id ? 'active' : ''}`}
              onClick={() => handleNavigate(item.id)}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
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
      </aside>

      <div className="workspace">
        <header className="topbar">
          <div className="topbar-left">
            {navHistory.length > 0 && (
              <button
                type="button"
                className="back-icon-btn"
                onClick={handleGoBack}
                aria-label="Go back"
                title="Back (or swipe from left edge)"
              >
                <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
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
                >
                  ‹
                </button>
                <span className="month-label">{formatMonthLabel(month)}</span>
                <button
                  id="btn-next-month"
                  type="button"
                  onClick={() => setMonth((m) => shiftMonth(m, 1))}
                  title="Next month"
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
              className="theme-icon-btn"
              onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
              title={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
              aria-label="Toggle theme"
            >
              {theme === 'dark' ? '☀' : '☾'}
            </button>
          </div>
        </header>

        <main className="content-container">
          {unhealthyInstitutions.length > 0 && (
            <section className="sync-banner" role="alert">
              <div>
                <div className="sync-banner-title">
                  Bank connection needs attention ({unhealthyInstitutions.length})
                </div>
                <div className="sync-banner-detail">
                  {unhealthyInstitutions.map((i) => `${i.name}${i.last_error ? ` · ${i.last_error}` : ''}`).join(' · ')}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={() => handleNavigate('settings', { subTab: 'plaid' })}
              >
                Reconnect →
              </button>
            </section>
          )}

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

            {activeTab === 'budget' && (
              <BudgetView
                month={month}
                budget={dashboard?.budget}
                categoriesTree={categoriesTree}
                accounts={accounts}
                onRefresh={() => loadCoreData(month)}
                notify={notify}
                onNavigate={handleNavigate}
              />
            )}

            {activeTab === 'transactions' && (
              <TransactionsView
                key={`tx-${navCounter}`}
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

      {/* Left-Edge Swipe Back Visual Pill */}
      {edgeSwipe.pullPx > 8 && (
        <div
          className={`edge-back-pill ${edgeSwipe.ready ? 'ready' : ''}`}
          style={{
            transform: `translate3d(${Math.min(28, edgeSwipe.pullPx * 0.42 - 22)}px, -50%, 0)`,
            opacity: Math.min(1, edgeSwipe.pullPx / 50),
          }}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M15 18l-6-6 6-6" />
          </svg>
        </div>
      )}

      <nav className="mobile-tabbar" aria-label="Mobile navigation">
        {NAV_ITEMS.map((item) => (
          <button
            key={`mob-${item.id}`}
            type="button"
            className={`mobile-tab-btn ${activeTab === item.id ? 'active' : ''}`}
            onClick={() => handleNavigate(item.id)}
          >
            {item.icon}
            <span>{item.shortLabel}</span>
          </button>
        ))}
      </nav>

      {toastMsg && (
        <div className="toast" role="status" aria-live="polite">
          {toastMsg}
        </div>
      )}
    </div>
  );
}
