import { useCallback, useEffect, useState } from 'react';
import { api, formatMonthLabel, shiftMonth } from './api';
import BudgetView from './views/BudgetView';
import CheckInImportView from './views/CheckInImportView';
import DashboardView from './views/DashboardView';
import ReportsView from './views/ReportsView';
import SettingsView from './views/SettingsView';
import TransactionsView from './views/TransactionsView';

const NAV_ITEMS = [
  {
    id: 'dashboard',
    label: 'Dashboard',
    shortLabel: 'Home',
    title: 'Dashboard',
    subtitle: 'Household net worth, spending pace, and cash flow',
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
    subtitle: 'Income minus top bills & subs, followed by group & subcategory budgets',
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
    subtitle: 'Date-grouped household activity with slide-up inspector and rules',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M4 7h16M4 12h16M4 17h12" strokeLinecap="round" />
      </svg>
    ),
  },
  {
    id: 'reports',
    label: 'Cash Flow & Reports',
    shortLabel: 'Reports',
    title: 'Reports & Cash Flow',
    subtitle: 'True category ring breakdown including recurring bills & subscriptions',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M11 3.055A9.001 9.001 0 1020.945 13H11V3.055z" />
        <path d="M20.488 9H15V3.512A9.025 9.025 0 0120.488 9z" />
      </svg>
    ),
  },
  {
    id: 'checkin',
    label: 'Check-In & CSV',
    shortLabel: 'CSV',
    title: 'Check-In & CSV Import',
    subtitle: '30-second manual balance updates and deduplicated CSV uploads',
    icon: (
      <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M12 3v12m0 0l-4-4m4 4l4-4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    ),
  },
  {
    id: 'settings',
    label: 'Accounts & Rules',
    shortLabel: 'Settings',
    title: 'Accounts, Rules & Backups',
    subtitle: 'Plaid OAuth sync, ordered rules engine, and portable SQLite/CSV exports',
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
    const t = setTimeout(() => setToastMsg(null), 3400);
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
    document.title = `${activeMeta.label} · Sol Household Budget`;
  }, [activeMeta]);

  function handleNavigate(tabId, filter = {}) {
    setTxFilter(filter);
    setNavCounter((c) => c + 1);
    setActiveTab(tabId);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async function handleSeedDemo() {
    setSeeding(true);
    try {
      const res = await api.seedDemo();
      notify(res.seeded ? `Loaded ${res.transactions_created} sample household transactions!` : res.message);
      await loadCoreData(month);
    } catch (err) {
      notify(err.message);
    } finally {
      setSeeding(false);
    }
  }

  const unhealthyInstitutions = dashboard?.sync_health?.unhealthy_institutions || [];
  const accounts = dashboard?.accounts || [];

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
            className="btn btn-subtle btn-sm"
            onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
            title="Toggle Light / Dark Mode"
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
          <div>SQLite WAL · Zero Lock-In</div>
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
              Backup DB
            </a>
          </div>
        </div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <div>
            <h1 className="page-heading">{activeMeta.title}</h1>
            <p className="page-subheading">{activeMeta.subtitle}</p>
          </div>

          <div className="topbar-controls">
            <div className="month-stepper" role="group" aria-label="Selected budget month">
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

            {month !== currentMonth && (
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
              className="btn btn-subtle btn-sm"
              onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
              title="Toggle theme"
            >
              {theme === 'dark' ? '☀ Light' : '☾ Dark'}
            </button>
          </div>
        </header>

        <main className="content-container">
          {unhealthyInstitutions.length > 0 && (
            <section className="sync-banner" role="alert">
              <div>
                <div className="sync-banner-title">
                  Bank Sync Attention Needed ({unhealthyInstitutions.length} institution{unhealthyInstitutions.length > 1 ? 's' : ''})
                </div>
                <div className="sync-banner-detail">
                  {unhealthyInstitutions.map((i) => `${i.name} (${i.status}${i.last_error ? `: ${i.last_error}` : ''})`).join(' · ')}
                </div>
              </div>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={() => handleNavigate('settings')}
              >
                Update Mode Re-Auth →
              </button>
            </section>
          )}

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
        </main>
      </div>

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
