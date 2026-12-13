import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '@/lib/api';
import CompanyManagementPanel from './CompanyManagementPanel';

type Section =
  | 'Command Center' | 'Customers & Access' | 'Live Activity' | 'MT5 Accounts'
  | 'Licences' | 'Connectors' | 'Workers' | 'BOT Operations'
  | 'Email / Notifications' | 'Security Center' | 'Companies Admin'
  | 'Analytics' | 'Global Search' | 'Audit History' | 'System Configuration';

const SECTIONS: Section[] = [
  'Command Center', 'Customers & Access', 'Live Activity', 'MT5 Accounts',
  'Licences', 'Connectors', 'Workers', 'BOT Operations',
  'Email / Notifications', 'Security Center', 'Companies Admin',
  'Analytics', 'Global Search', 'Audit History', 'System Configuration',
];

const time = (value: unknown) => {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? new Date(n * 1000).toLocaleString() : '—';
};
const pretty = (value: unknown) => JSON.stringify(value, null, 2);
const errText = (error: unknown) => error instanceof Error ? error.message : 'The request failed.';

export default function CompaniesAdminPanel() {
  const [section, setSection] = useState<Section>('Command Center');
  const [data, setData] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [reason, setReason] = useState('');
  const [search, setSearch] = useState('');
  const [searchResults, setSearchResults] = useState<any>(null);
  const [workerLogs, setWorkerLogs] = useState<Record<string, any[]>>({});
  const [customerHistory, setCustomerHistory] = useState<Record<string, any[]>>({});

  const load = useCallback(async (target: Section = section) => {
    setLoading(true); setError('');
    try {
      let result: any;
      switch (target) {
        case 'Command Center': result = await api('/api/admin/owner/overview'); break;
        case 'Customers & Access': result = await api('/api/admin/customers'); break;
        case 'Live Activity': { const [web, bot] = await Promise.all([api<any>('/api/admin/live-activity'), api<any>('/api/admin/audit')]); result = { ...web, activity: [...(web.activity || []), ...(bot.audit || []).map((row: any) => ({ ...row, source: 'BOT', created_at: row.ts }))].sort((a: any, b: any) => Number(b.created_at || 0) - Number(a.created_at || 0)).slice(0, 150) }; break; }
        case 'MT5 Accounts': result = await api('/api/admin/accounts'); break;
        case 'Licences': result = await api('/api/admin/entitlements'); break;
        case 'Connectors': result = await api('/api/admin/connectors'); break;
        case 'Workers': result = await api('/api/admin/workers'); break;
        case 'BOT Operations': result = await api('/api/admin/accounts'); break;
        case 'Email / Notifications': {
          const [users, notifications] = await Promise.all([
            api<Record<string, any>>('/api/admin/whatsapp/users'), api<Record<string, any>>('/api/admin/whatsapp/notifications?limit=100'),
          ]);
          result = { ...users, ...notifications }; break;
        }
        case 'Security Center': result = await api('/api/admin/security'); break;
        case 'Analytics': { const [web, bot] = await Promise.all([api<any>('/api/admin/analytics'), api<any>('/api/admin/accounts')]); const rows = Array.isArray(bot.accounts) ? bot.accounts : []; const fresh = rows.filter((a: any) => typeof a.telemetry?.age_seconds === 'number' && a.telemetry.age_seconds >= 0 && a.telemetry.age_seconds <= 20); result = { ...web, bot_accounts: rows.length, running_accounts: rows.filter((a: any) => a.actual_state === 'RUNNING').length, managing_accounts: rows.filter((a: any) => a.actual_state === 'MANAGING').length, fresh_telemetry_accounts: fresh.length, fresh_floating_profit: fresh.reduce((sum: number, a: any) => sum + Number(a.telemetry?.profit || 0), 0), telemetry_source: 'BOT API, telemetry no older than 20 seconds' }; break; }
        case 'Audit History': { const [web, bot] = await Promise.all([api<any>('/api/admin/audit-history?limit=500'), api<any>('/api/admin/audit')]); result = { audit: [...(web.audit || []), ...(bot.audit || []).map((row: any) => ({ ...row, source: 'BOT', created_at: row.ts }))].sort((a: any, b: any) => Number(b.created_at || 0) - Number(a.created_at || 0)).slice(0, 750) }; break; }
        case 'System Configuration': result = await api('/api/admin/system-configuration'); break;
        case 'Global Search': result = searchResults; break;
        case 'Companies Admin': result = {}; break;
      }
      setData(current => ({ ...current, [target]: result ?? {} }));
    } catch (e) { setError(errText(e)); }
    finally { setLoading(false); }
  }, [section, searchResults]);

  useEffect(() => { void load(section); }, [section, load]);

  const act = async (key: string, fn: () => Promise<unknown>) => {
    if (busy) return;
    setBusy(key); setError(''); setNotice('');
    try { await fn(); setNotice('The server accepted the request. Refreshing live records.'); await load(section); }
    catch (e) { setError(errText(e)); }
    finally { setBusy(''); }
  };

  const runCustomerAction = (customer: any, action: string) => {
    const destructive = ['ban', 'suspend', 'block_web', 'disable_account', 'suspend_bot'].includes(action);
    if (destructive && reason.trim().length < 4) { setError('Enter a reason of at least four characters before applying this control.'); return; }
    const prompt = action === 'ban' ? `Permanently ban ${customer.email}?` : `${action.replace(/_/g, ' ')} for ${customer.email}?`;
    if (!window.confirm(`${prompt}\n\nThis action will be recorded in the owner audit history.`)) return;
    void act(`customer-${customer.id}-${action}`, () => api(`/api/admin/customers/${encodeURIComponent(customer.id)}/control`, 'POST', { action, reason: reason.trim() }));
  };

  const customers: any[] = data['Customers & Access']?.customers || [];
  const accounts: any[] = data['MT5 Accounts']?.accounts || data['BOT Operations']?.accounts || [];
  const connectors: any[] = data.Connectors?.connectors || [];
  const workers: any[] = data.Workers?.workers || [];
  const licences: any[] = data.Licences?.entitlements || [];
  const audit: any[] = data['Audit History']?.audit || [];
  const overview = data['Command Center']?.overview || {};
  const filteredCustomers = useMemo(() => customers, [customers]);

  const loadCustomerHistory = async (customerId: string) => {
    setBusy(`history-${customerId}`); setError('');
    try {
      const result = await api<{ history?: any[] }>(`/api/admin/customers/${encodeURIComponent(customerId)}/history?limit=100`);
      setCustomerHistory(current => ({ ...current, [customerId]: Array.isArray(result.history) ? result.history : [] }));
    } catch (e) { setError(errText(e)); }
    finally { setBusy(''); }
  };

  const loadWorkerLogs = async (workerId: string) => {
    setBusy(`logs-${workerId}`); setError('');
    try {
      const result = await api<{ logs?: any[] }>(`/api/admin/workers/${encodeURIComponent(workerId)}/logs?limit=200`);
      setWorkerLogs(current => ({ ...current, [workerId]: Array.isArray(result.logs) ? result.logs : [] }));
    } catch (e) { setError(errText(e)); }
    finally { setBusy(''); }
  };

  const searchNow = async () => {
    if (search.trim().length < 2) { setError('Enter at least two characters to search.'); return; }
    setBusy('search'); setError('');
    try {
      const result = await api(`/api/admin/search?q=${encodeURIComponent(search.trim())}`);
      setSearchResults(result); setData(current => ({ ...current, 'Global Search': result }));
    } catch (e) { setError(errText(e)); }
    finally { setBusy(''); }
  };

  const card = (label: string, value: unknown) => <div className="subtle-card" key={label}><div className="muted small">{label}</div><b style={{ fontSize: 22 }}>{value === null || value === undefined ? '—' : String(value)}</b></div>;
  const objectRows = (rows: any[], keys: string[]) => rows.map((row, index) => (
    <div className="subtle-card" key={String(row.id || row.user_id || row.account_id || index)}>
      {keys.map(key => <div className="row-between" key={key} style={{ gap: 12, padding: '3px 0' }}><span className="muted small">{key.replace(/_/g, ' ').toUpperCase()}</span><b style={{ textAlign: 'right', overflowWrap: 'anywhere' }}>{row[key] === null || row[key] === undefined ? '—' : typeof row[key] === 'object' ? JSON.stringify(row[key]) : String(row[key])}</b></div>)}
    </div>
  ));

  return <section className="panel stack" aria-label="Owner administration">
    <div className="row-between"><div><h2>OWNER ADMINISTRATION</h2><p className="muted small">Owner-only controls. All displayed records are returned by the WEB database or existing BOT admin APIs.</p></div><button type="button" className="btn outline" disabled={loading || Boolean(busy)} onClick={() => void load(section)}>Refresh</button></div>
    <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
      {SECTIONS.map(item => <button key={item} type="button" className={`btn ${section === item ? '' : 'outline'}`} aria-pressed={section === item} onClick={() => { setSection(item); setError(''); setNotice(''); }}>{item}</button>)}
    </div>
    {error && <p role="alert" className="small" style={{ color: '#c43b3b' }}>{error}</p>}
    {notice && <p role="status" className="small">{notice}</p>}
    {loading && <p className="muted small">Loading live records…</p>}

    {section === 'Command Center' && <div className="stack"><h3>COMMAND CENTER</h3><div className="metric-grid">
      {card('CUSTOMERS', overview.customers)}{card('ACTIVE CUSTOMERS', overview.active_customers)}{card('DISABLED CUSTOMERS', overview.disabled_customers)}{card('PERMANENT BANS', overview.banned)}{card('SUSPENDED', overview.suspended)}{card('WEB BLOCKED', overview.web_blocked)}{card('ACTIVE REFRESH SESSIONS', overview.active_sessions)}{card('COMPANIES', overview.companies)}
    </div><p className="muted small">Snapshot generated: {time(overview.generated_at)}. Trading account, connector and worker state is available in their dedicated sections.</p>{objectRows(overview.recent_admin_activity || [], ['actor_email','action','target_type','target_id','created_at'])}</div>}

    {section === 'Customers & Access' && <div className="stack"><h3>CUSTOMERS & ACCESS</h3><label className="field"><span>REASON FOR ACCESS CHANGE</span><input value={reason} onChange={e => setReason(e.target.value)} placeholder="Required for ban, suspension, block or disable"/></label>
      {filteredCustomers.length === 0 ? <p className="muted">No customer records returned.</p> : filteredCustomers.map(customer => <div className="subtle-card stack" key={customer.id}>
        <div className="row-between"><b>{customer.email}</b><span className={`pill ${customer.is_active && !customer.is_banned && !customer.is_suspended && !customer.web_blocked ? 'pill-green' : ''}`}>{customer.is_banned ? 'BANNED' : customer.is_suspended ? 'SUSPENDED' : customer.web_blocked ? 'WEB BLOCKED' : customer.bot_suspended ? 'BOT SUSPENDED' : customer.is_active ? 'ACTIVE' : 'DISABLED'}</span></div>
        <div className="muted small">ID: {customer.id} · Registered: {time(customer.created_at)} · Company: {customer.company_name || 'Unassigned'} · Sessions: {customer.active_sessions ?? 0}</div>
        {(customer.ban_reason || customer.suspension_reason || customer.web_block_reason) && <p className="small">{[customer.ban_reason && `Ban: ${customer.ban_reason}`, customer.suspension_reason && `Suspension: ${customer.suspension_reason}`, customer.web_block_reason && `WEB block: ${customer.web_block_reason}`, customer.bot_suspend_reason && `BOT suspension: ${customer.bot_suspend_reason}`].filter(Boolean).join(' · ')}</p>}
        <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, customer.is_banned ? 'unban' : 'ban')}>{customer.is_banned ? 'Unban' : 'Permanent Ban'}</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, customer.is_suspended ? 'unsuspend' : 'suspend')}>{customer.is_suspended ? 'Unsuspend' : 'Suspend'}</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, customer.web_blocked ? 'unblock_web' : 'block_web')}>{customer.web_blocked ? 'Unblock WEB' : 'Block WEB'}</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, customer.is_active ? 'disable_account' : 'enable_account')}>{customer.is_active ? 'Disable Account' : 'Enable Account'}</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => void loadCustomerHistory(String(customer.id))}>View Access History</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, customer.bot_suspended ? 'restore_bot' : 'suspend_bot')}>{customer.bot_suspended ? 'Restore BOT' : 'Suspend BOT'}</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => runCustomerAction(customer, 'restore')}>Restore All Access</button>
          <button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => { if (window.confirm(`Revoke every active session for ${customer.email}?`)) void act(`sessions-${customer.id}`, () => api(`/api/admin/customers/${encodeURIComponent(customer.id)}/sessions/revoke`, 'POST', {})); }}>Revoke Sessions</button>
        </div>
        {customerHistory[String(customer.id)] && <div className="stack"><b className="small">ACCESS / ADMIN HISTORY</b>{objectRows(customerHistory[String(customer.id)], ['actor_email','action','created_at','details'])}</div>}
      </div>)}
    </div>}

    {section === 'Live Activity' && <div className="stack"><h3>LIVE ACTIVITY</h3><div className="metric-grid">{card('ACTIVE REFRESH SESSIONS', data['Live Activity']?.active_refresh_sessions)}{card('REGISTRATIONS LAST 24H', data['Live Activity']?.registrations_last_24h)}</div>{objectRows(data['Live Activity']?.activity || [], ['actor_email','action','target_type','target_id','created_at'])}</div>}

    {(section === 'MT5 Accounts' || section === 'BOT Operations') && <div className="stack"><h3>{section.toUpperCase()}</h3>{accounts.length === 0 ? <p className="muted">No MT5 accounts returned by the BOT service.</p> : accounts.map(account => <div className="subtle-card stack" key={account.id}><div className="row-between"><b>{account.login || account.id} · {account.server || 'Unknown server'}</b><span className="pill">{account.actual_state || account.connection || 'UNKNOWN'}</span></div><p className="muted small">Customer: {account.user_id || '—'} · {account.mode || '—'} · {account.broker || '—'}</p><p className="small">Telemetry: {account.telemetry ? `Balance ${account.telemetry.balance ?? '—'} · Equity ${account.telemetry.equity ?? '—'} · Floating P/L ${account.telemetry.profit ?? '—'} · Positions ${account.telemetry.open_positions_count ?? '—'}` : 'No telemetry supplied.'}</p><div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>{(['STOP','EMERGENCY_STOP','RESET','CLOSE_ALL'] as const).map(command => <button key={command} className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => { const phrase = command === 'CLOSE_ALL' || command === 'EMERGENCY_STOP'; const accepted = phrase ? window.prompt(`High-impact command for ${account.login || account.id}. Type ${command} exactly to confirm.`) === command : window.confirm(`${command} on account ${account.login || account.id}? Broker confirmation is not implied.`); if (accepted) void act(`${account.id}-${command}`, () => api(`/api/admin/accounts/${encodeURIComponent(String(account.id))}/commands`, 'POST', { type: command, idempotency_key: (typeof crypto !== 'undefined' && 'randomUUID' in crypto) ? crypto.randomUUID() : `owner-${Date.now()}-${Math.random().toString(36).slice(2, 12)}` })); }}>{command}</button>)}<button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => { if (window.confirm(`Remove MT5 assignment ${account.login || account.id}? The BOT will only accept this after STOPPED state, flat positions, expired lease and broker-reconciled safety checks.`)) void act(`remove-account-${account.id}`, () => api(`/api/admin/accounts/${encodeURIComponent(String(account.id))}/remove-assignment`, 'POST', {})); }}>Remove MT5 Assignment</button></div></div>)}</div>}

    {section === 'Licences' && <div className="stack"><h3>LICENCES</h3>{licences.length === 0 ? <p className="muted">No entitlement records returned by the BOT service.</p> : licences.map((licence, i) => <div className="subtle-card stack" key={`${licence.user_id || i}-${licence.code || ''}`}><b>{licence.user_email || licence.user_id || 'Licence user'}</b><p className="muted small">{licence.code} · {licence.status || (licence.active ? 'ACTIVE' : 'INACTIVE')} · Expires {time(licence.expires_at)}</p><button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => { const allowed = !(licence.active && !licence.revoked); if (window.confirm(`${allowed ? 'Restore' : 'Revoke'} ${licence.code} access for ${licence.user_email || licence.user_id}?`)) void act(`licence-${i}`, () => api(`/api/admin/licence-users/${encodeURIComponent(licence.user_id)}/${encodeURIComponent(licence.code)}/access`, 'POST', { allowed })); }}>{licence.active && !licence.revoked ? 'Revoke Licence Access' : 'Restore Licence Access'}</button></div>)}</div>}

    {section === 'Connectors' && <div className="stack"><h3>CONNECTORS</h3>{objectRows(connectors, ['id','installation_id','hostname','version','active','revoked','last_seen','assigned_account_count'])}</div>}
    {section === 'Workers' && <div className="stack"><h3>WORKERS</h3>{workers.length === 0 ? <p className="muted">No workers returned.</p> : workers.map(worker => <div className="subtle-card stack" key={worker.id}><b>{worker.hostname || worker.id}</b><p className="muted small">Worker: {worker.id} · Status: {worker.active ? 'ACTIVE' : 'INACTIVE'} · Version: {worker.version || '—'} · Last heartbeat: {time(worker.last_seen)} · Assigned accounts: {worker.assigned_account_count ?? 0}</p><div className="row" style={{ flexWrap: 'wrap', gap: 6 }}><button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => void loadWorkerLogs(String(worker.id))}>Load Worker Logs</button><button className="btn outline" type="button" disabled={Boolean(busy) || Boolean(worker.revoked)} onClick={() => { if (window.confirm(`Revoke worker ${worker.id}? Existing leases remain until their safe expiry.`)) void act(`revoke-worker-${worker.id}`, () => api(`/api/admin/workers/${encodeURIComponent(worker.id)}/revoke`, 'POST', {})); }}>Revoke Worker</button></div>{workerLogs[String(worker.id)] && <pre className="subtle-card" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 300, overflowY: 'auto' }}>{pretty(workerLogs[String(worker.id)])}</pre>}</div>)}</div>}

    {section === 'Email / Notifications' && <div className="stack"><h3>EMAIL / NOTIFICATIONS</h3><p className="muted small">This section reports the existing notification outbox and WhatsApp integration. It does not claim delivery when a message is only queued.</p>{(data['Email / Notifications']?.users || []).map((user: any) => <div className="subtle-card row-between" key={user.id}><div><b>{user.email}</b><p className="muted small">Eligible: {String(user.notification_eligible)} · Last: {user.latest_notification_status || 'No notification'}</p></div><button className="btn outline" type="button" disabled={Boolean(busy)} onClick={() => void act(`notice-${user.id}`, () => api(`/api/admin/whatsapp/users/${encodeURIComponent(user.id)}/eligibility`, 'PATCH', { eligible: !user.notification_eligible }))}>{user.notification_eligible ? 'Disable Notices' : 'Enable Notices'}</button></div>)}{objectRows(data['Email / Notifications']?.notifications || [], ['email','recipient','status','attempts','created_at','sent_at','last_error'])}</div>}

    {section === 'Security Center' && <div className="stack"><h3>SECURITY CENTER</h3><div className="metric-grid">{card('AUTH ATTEMPTS · 15 MIN', data['Security Center']?.auth_attempts_15m)}{card('LIVE REFRESH SESSIONS', data['Security Center']?.live_refresh_sessions)}{card('MFA', data['Security Center']?.mfa_enabled ? 'ENABLED' : 'NOT IMPLEMENTED')}</div><p className="muted small">MFA is explicitly reported as not implemented; it is not represented as enabled. Owner access is enforced by configured owner email plus database admin role.</p>{objectRows(data['Security Center']?.flagged_customers || [], ['email','is_banned','is_suspended','web_blocked','ban_reason','suspension_reason','web_block_reason'])}</div>}

    {section === 'Companies Admin' && <CompanyManagementPanel />}
    {section === 'Analytics' && <div className="stack"><h3>ANALYTICS · DATABASE RECORDS</h3><pre className="subtle-card" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{pretty(data.Analytics || {})}</pre><p className="muted small">Trading analytics are not fabricated here. Live account metrics are displayed under MT5 Accounts from BOT telemetry.</p></div>}
    {section === 'Global Search' && <div className="stack"><h3>GLOBAL SEARCH</h3><label className="field"><span>CUSTOMER EMAIL / ID / AUDIT ACTION</span><input value={search} onChange={e => setSearch(e.target.value)} placeholder="Search at least 2 characters"/></label><button className="btn" type="button" disabled={busy === 'search'} onClick={() => void searchNow()}>{busy === 'search' ? 'Searching…' : 'Search'}</button><h4>Customers</h4>{objectRows(searchResults?.customers || [], ['email','id','is_active','created_at'])}<h4>Audit matches</h4>{objectRows(searchResults?.audit || [], ['actor_email','action','target_type','target_id','created_at'])}</div>}
    {section === 'Audit History' && <div className="stack"><h3>AUDIT HISTORY</h3>{objectRows(audit, ['source','actor_email','action','target_type','target_id','target','created_at','details'])}</div>}
    {section === 'System Configuration' && <div className="stack"><h3>SYSTEM CONFIGURATION · SAFE STATUS ONLY</h3><p className="muted small">Secret values are never returned to the browser. Change actual environment variables in the hosting provider, not from this dashboard.</p>{objectRows(data['System Configuration']?.configuration ? [data['System Configuration'].configuration] : [], ['service','environment','database_configured','bot_api_configured','jwt_secret_configured','web_shared_secret_configured','owner_email_configured','smtp_configured','whatsapp_configured','cors_origins_configured','mfa_enabled','secret_values_exposed'])}</div>}
  </section>;
}
