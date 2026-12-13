import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from '@/lib/api';

type Company = {
  id: string;
  name: string;
  code: string;
  is_active: boolean;
  member_count: number;
  created_at?: number;
};
type Customer = {
  id: string;
  email: string;
  assigned_company_id?: string | null;
  assigned_company_name?: string | null;
};
type Member = { user_id: string; email: string; assigned_at?: number };
type Telemetry = {
  balance?: number;
  equity?: number;
  profit?: number;
  open_positions_count?: number;
  age_seconds?: number;
  mt5_connected?: boolean;
  updated_at?: number;
};
type Account = {
  id: string;
  user_id: string;
  broker?: string;
  server?: string;
  login?: string;
  mode?: string;
  is_active?: boolean;
  desired_state?: string;
  actual_state?: string;
  connection?: string;
  telemetry?: Telemetry | null;
};
type Connector = {
  id: string;
  hostname?: string;
  installation_id?: string;
  version?: string;
  active?: boolean;
  revoked?: boolean;
  last_seen?: number;
  assigned_accounts?: Array<{
    account_id: string;
    user_id: string;
    login?: string;
    server?: string;
    mode?: string;
    lease_expires_at?: number;
  }>;
};
type Audit = {
  id?: string;
  action: string;
  actor_email?: string;
  target?: string;
  created_at?: number;
  details?: Record<string, unknown>;
};
type AccountCommand = 'START' | 'STOP' | 'CLOSE_ALL' | 'EMERGENCY_STOP' | 'RESET';

const TELEMETRY_FRESH_SECONDS = 20;
const money = (n?: number) =>
  Number.isFinite(Number(n))
    ? Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : '—';
const when = (n?: number) => (n ? new Date(n * 1000).toLocaleString() : '—');
const errorMessage = (e: unknown) =>
  (e instanceof Error ? e.message : 'The request could not be completed.');
const idempotencyKey = () =>
  (typeof crypto !== 'undefined' && 'randomUUID' in crypto)
    ? crypto.randomUUID()
    : `company-admin-${Date.now()}-${Math.random().toString(36).slice(2, 14)}`;

export default function CompaniesAdminPanel() {
  const [companies, setCompanies] = useState<Company[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [members, setMembers] = useState<Member[]>([]);
  const [audit, setAudit] = useState<Audit[]>([]);
  const [selected, setSelected] = useState('');
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [userId, setUserId] = useState('');
  const [rename, setRename] = useState('');
  const [error, setError] = useState('');
  const [integrationError, setIntegrationError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [integrationLoading, setIntegrationLoading] = useState(true);

  const load = useCallback(async (keepSelection = true) => {
    setLoading(true);
    setError('');
    try {
      const [companyResult, customerResult] = await Promise.all([
        api<{ companies?: Company[] }>('/api/admin/companies'),
        api<{ customers?: Customer[] }>('/api/admin/companies/customers'),
      ]);
      const nextCompanies = companyResult.companies || [];
      setCompanies(nextCompanies);
      setCustomers(customerResult.customers || []);
      if (!keepSelection || !nextCompanies.some((item) => item.id === selected)) {
        setSelected(nextCompanies[0]?.id || '');
      }
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setLoading(false);
    }

    // Company records remain manageable when the BOT is temporarily offline.
    setIntegrationLoading(true);
    setIntegrationError('');
    const [accountResult, connectorResult] = await Promise.allSettled([
      api<{ accounts?: Account[] }>('/api/admin/accounts'),
      api<{ connectors?: Connector[] }>('/api/admin/connectors'),
    ]);
    if (accountResult.status === 'fulfilled' && connectorResult.status === 'fulfilled') {
      setAccounts(accountResult.value.accounts || []);
      setConnectors(connectorResult.value.connectors || []);
    } else {
      setIntegrationError(
        accountResult.status === 'rejected'
          ? errorMessage(accountResult.reason)
          : errorMessage((connectorResult as PromiseRejectedResult).reason),
      );
    }
    setIntegrationLoading(false);
  }, [selected]);

  const loadSelected = useCallback(async (id: string) => {
    if (!id) {
      setMembers([]);
      setAudit([]);
      return;
    }
    try {
      const [memberResult, auditResult] = await Promise.all([
        api<{ members?: Member[] }>(`/api/admin/companies/${encodeURIComponent(id)}/members`),
        api<{ audit?: Audit[] }>(`/api/admin/companies/${encodeURIComponent(id)}/audit`),
      ]);
      setMembers(memberResult.members || []);
      setAudit(auditResult.audit || []);
    } catch (e) {
      setError(errorMessage(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => { void loadSelected(selected); }, [selected, loadSelected]);

  const selectedCompany = companies.find((item) => item.id === selected);
  const memberIds = useMemo(() => new Set(members.map((member) => member.user_id)), [members]);
  const companyAccounts = useMemo(
    () => accounts.filter((account) => memberIds.has(account.user_id)),
    [accounts, memberIds],
  );
  const companyAccountIds = useMemo(
    () => new Set(companyAccounts.map((account) => account.id)),
    [companyAccounts],
  );
  const nowSeconds = Date.now() / 1000;
  const companyConnectors = useMemo(() => connectors.filter((worker) =>
    (worker.assigned_accounts || []).some((assignment) =>
      companyAccountIds.has(assignment.account_id)
      && Number(assignment.lease_expires_at || 0) > nowSeconds,
    ),
  ), [connectors, companyAccountIds, nowSeconds]);
  const freshAccounts = companyAccounts.filter((account) => {
    const age = account.telemetry?.age_seconds;
    return typeof age === 'number' && age >= 0 && age <= TELEMETRY_FRESH_SECONDS;
  });
  const staleAccountCount = companyAccounts.length - freshAccounts.length;
  const activeAccounts = companyAccounts.filter(
    (account) => account.actual_state === 'RUNNING' || account.actual_state === 'MANAGING',
  ).length;
  const floating = freshAccounts.reduce((sum, account) => sum + Number(account.telemetry?.profit || 0), 0);
  const availableCustomers = customers.filter((customer) =>
    !customer.assigned_company_id || customer.assigned_company_id === selected,
  );

  const create = async () => {
    setBusy(true); setError(''); setNotice('');
    try {
      await api('/api/admin/companies', 'POST', { name: name.trim(), code: code.trim().toUpperCase() });
      setName(''); setCode(''); setNotice('Company created.'); await load(false);
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  };

  const assign = async () => {
    if (!selected || !userId) return;
    setBusy(true); setError(''); setNotice('');
    try {
      await api(`/api/admin/companies/${encodeURIComponent(selected)}/members`, 'POST', { user_id: userId });
      setUserId(''); await loadSelected(selected); await load(); setNotice('Customer assigned to company.');
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  };

  const remove = async (uid: string) => {
    if (!selected || !window.confirm('Remove this customer from the company? Their trading accounts and connector records will not be deleted.')) return;
    setBusy(true); setError(''); setNotice('');
    try {
      await api(`/api/admin/companies/${encodeURIComponent(selected)}/members/${encodeURIComponent(uid)}`, 'DELETE');
      await loadSelected(selected); await load(); setNotice('Customer removed from company.');
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  };

  const updateCompany = async (body: Record<string, unknown>) => {
    if (!selected) return;
    setBusy(true); setError(''); setNotice('');
    try {
      await api(`/api/admin/companies/${encodeURIComponent(selected)}`, 'PATCH', body);
      setNotice('Company details updated.'); await load(); await loadSelected(selected);
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  };

  const accountCommand = async (account: Account, type: AccountCommand) => {
    if (type === 'START' && (!selectedCompany?.is_active || account.is_active === false)) return;
    const warning = type === 'CLOSE_ALL'
      ? 'Send CLOSE_ALL to this account? This requests closure of its open positions.'
      : type === 'EMERGENCY_STOP'
        ? 'Send EMERGENCY_STOP? This pauses new entries; it does not close existing positions.'
        : `${type} this MT5 account?`;
    if (!window.confirm(warning)) return;
    setBusy(true); setError(''); setNotice('');
    try {
      const key = idempotencyKey();
      await api(`/api/admin/accounts/${encodeURIComponent(account.id)}/commands`, 'POST', {
        type,
        idempotency_key: key,
      });
      setNotice(`${type} request submitted for MT5 ${account.login || account.id}. Submission is not broker confirmation.`);
      await load();
    } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  };

  return (
    <section className="panel stack" aria-label="Company administration">
      <div className="row-between">
        <div>
          <h3>COMPANIES</h3>
          <p className="muted small">Company membership, linked MT5 accounts, current connector leases, commands and company audit history.</p>
        </div>
        <button type="button" className="btn outline" disabled={loading || busy} onClick={() => void load()}>Refresh</button>
      </div>
      {error && <p role="alert" className="small">{error}</p>}
      {notice && <p role="status" className="small">{notice}</p>}
      {integrationError && <div className="subtle-card"><b>BOT DATA TEMPORARILY UNAVAILABLE</b><p className="small">Company records can still be managed. MT5 account and connector information will appear when the authenticated BOT admin APIs respond. {integrationError}</p></div>}

      <div className="subtle-card stack">
        <b>CREATE COMPANY</b>
        <label className="field"><span>COMPANY NAME</span><input value={name} onChange={(event) => setName(event.target.value)} maxLength={120} placeholder="Company name" /></label>
        <label className="field"><span>UNIQUE COMPANY CODE</span><input value={code} onChange={(event) => setCode(event.target.value.toUpperCase().replace(/[^A-Z0-9_-]/g, ''))} maxLength={32} placeholder="COMPANY01" /></label>
        <button type="button" className="btn primary" disabled={busy || !name.trim() || !code.trim()} onClick={() => void create()}>Create company</button>
      </div>

      {loading ? <p className="muted">Loading company records…</p> : companies.length === 0 ? <p className="muted">No companies have been created.</p> : (
        <>
          <label className="field">
            <span>SELECT COMPANY</span>
            <select value={selected} onChange={(event) => setSelected(event.target.value)}>
              {companies.map((company) => <option key={company.id} value={company.id}>{company.name} · {company.code} · {company.is_active ? 'ACTIVE' : 'INACTIVE'}</option>)}
            </select>
          </label>
          {selectedCompany && (
            <>
              <div className="subtle-card stack">
                <div className="row-between"><b>{selectedCompany.name} · {selectedCompany.code}</b><span className={`pill ${selectedCompany.is_active ? 'pill-green' : ''}`}>{selectedCompany.is_active ? 'ACTIVE' : 'INACTIVE'}</span></div>
                <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
                  <span className="pill">{members.length} customers</span>
                  <span className="pill">{companyAccounts.length} MT5 accounts</span>
                  <span className="pill">{activeAccounts} running/managing</span>
                  <span className="pill">{companyConnectors.length} currently linked connectors</span>
                </div>
                <div className="row-between"><span className="muted small">Combined floating P/L · fresh telemetry only</span><b>{money(floating)}</b></div>
                {staleAccountCount > 0 && <p className="small" role="status">{staleAccountCount} account(s) have missing or stale telemetry. Their values are excluded from the combined floating P/L.</p>}
                <label className="field"><span>EDIT COMPANY NAME</span><input value={rename || selectedCompany.name} onChange={(event) => setRename(event.target.value)} maxLength={120} /></label>
                <div className="row" style={{ flexWrap: 'wrap' }}>
                  <button className="btn outline" type="button" disabled={busy || !(rename || selectedCompany.name).trim() || (rename || selectedCompany.name) === selectedCompany.name} onClick={() => { void updateCompany({ name: (rename || selectedCompany.name).trim() }); setRename(''); }}>Save name</button>
                  <button className="btn outline" type="button" disabled={busy} onClick={() => void updateCompany({ is_active: !selectedCompany.is_active })}>{selectedCompany.is_active ? 'Deactivate company' : 'Reactivate company'}</button>
                </div>
                {!selectedCompany.is_active && <p className="small">Company deactivation blocks new START requests from this panel. STOP, EMERGENCY_STOP and CLOSE_ALL remain available for existing account management.</p>}
              </div>

              <div className="subtle-card stack">
                <b>CUSTOMER MEMBERS</b>
                <label className="field">
                  <span>ADD ACTIVE CUSTOMER</span>
                  <select value={userId} onChange={(event) => setUserId(event.target.value)}>
                    <option value="">Select customer</option>
                    {availableCustomers.filter((customer) => !members.some((member) => member.user_id === customer.id)).map((customer) => (
                      <option key={customer.id} value={customer.id}>{customer.email}{customer.assigned_company_name ? ` · already assigned to ${customer.assigned_company_name}` : ''}</option>
                    ))}
                  </select>
                </label>
                <button type="button" className="btn outline" disabled={busy || !userId || !selectedCompany.is_active} onClick={() => void assign()}>Assign customer</button>
                {members.map((member) => <div className="row-between" key={member.user_id}><span>{member.email}</span><button type="button" className="btn danger compact" disabled={busy} onClick={() => void remove(member.user_id)}>Remove</button></div>)}
                {members.length === 0 && <p className="muted small">No customers assigned.</p>}
              </div>

              <div className="subtle-card stack">
                <b>COMPANY MT5 ACCOUNTS</b>
                {integrationLoading ? <p className="muted small">Loading BOT account data…</p> : companyAccounts.length === 0 ? <p className="muted small">No MT5 accounts belong to this company’s assigned customers.</p> : companyAccounts.map((account) => {
                  const telemetryAge = account.telemetry?.age_seconds;
                  const telemetryFresh = typeof telemetryAge === 'number' && telemetryAge >= 0 && telemetryAge <= TELEMETRY_FRESH_SECONDS;
                  const accountActive = account.is_active !== false;
                  return (
                    <div className="subtle-card stack" key={account.id}>
                      <div className="row-between"><b>{account.broker || 'MT5'} · {account.login || account.id}</b><span className={`pill ${account.actual_state === 'RUNNING' || account.actual_state === 'MANAGING' ? 'pill-green' : ''}`}>{account.is_active === false ? 'ACCOUNT INACTIVE' : account.actual_state || account.desired_state || 'UNKNOWN'}</span></div>
                      <p className="muted small">{account.mode?.toUpperCase() || '—'} · {account.server || 'Server unknown'} · {account.connection || 'connection unknown'}</p>
                      <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
                        <span className="small">Balance: {money(account.telemetry?.balance)}</span>
                        <span className="small">Equity: {money(account.telemetry?.equity)}</span>
                        <span className="small">Floating: {money(account.telemetry?.profit)}</span>
                        <span className="small">Open positions: {account.telemetry?.open_positions_count ?? '—'}</span>
                      </div>
                      <p className="muted small">Telemetry: {telemetryFresh ? `fresh · ${Math.floor(telemetryAge as number)}s old` : 'STALE / NOT RECEIVED'} · broker connected: {account.telemetry?.mt5_connected === true ? 'yes' : 'no'}</p>
                      <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
                        {(['START', 'STOP', 'EMERGENCY_STOP', 'CLOSE_ALL', 'RESET'] as const).map((command) => (
                          <button key={command} type="button" className="btn outline compact" disabled={busy || (command === 'START' && (!selectedCompany.is_active || !accountActive))} onClick={() => void accountCommand(account, command)}>{command}</button>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="subtle-card stack">
                <b>LINKED CONNECTORS / WINDOWS WORKERS</b>
                {integrationLoading ? <p className="muted small">Loading connector data…</p> : companyConnectors.length === 0 ? <p className="muted small">No worker currently holds an unexpired lease for an account assigned to this company. A connector may serve accounts from more than one company.</p> : companyConnectors.map((worker) => (
                  <div className="row-between" key={worker.id}>
                    <div><b>{worker.hostname || worker.installation_id || worker.id}</b><p className="muted small">{worker.version || 'Version unknown'} · {worker.active && !worker.revoked ? 'ACTIVE' : worker.revoked ? 'REVOKED' : 'OFFLINE'} · {(worker.assigned_accounts || []).filter((assignment) => Number(assignment.lease_expires_at || 0) > Date.now() / 1000).length} active leases in total</p></div>
                    <span className={`pill ${worker.active && !worker.revoked ? 'pill-green' : ''}`}>{worker.active && !worker.revoked ? 'ACTIVE' : 'INACTIVE'}</span>
                  </div>
                ))}
              </div>

              <div className="subtle-card stack">
                <b>COMPANY AUDIT HISTORY</b>
                {audit.length === 0 ? <p className="muted small">No company-specific audit events recorded yet.</p> : audit.map((item, index) => (
                  <div className="row-between" key={item.id || `${item.action}-${index}`}><div><b>{item.action}</b><p className="muted small">{item.actor_email || 'Administrator'} · {item.target || ''}</p></div><span className="muted small">{when(item.created_at)}</span></div>
                ))}
              </div>
            </>
          )}
        </>
      )}
    </section>
  );
}
