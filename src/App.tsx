/* eslint-disable @typescript-eslint/no-explicit-any */
import React, { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { AlertTriangle, Bot, CheckCircle2, Eye, EyeOff, House, KeyRound, Layers, Loader2, LockKeyhole, LogOut, Plug, Power, RotateCcw, Settings, Square, TrendingUp, Wallet, Zap, Monitor, ShieldCheck, } from 'lucide-react';
import { api, ownerAdminApi, clearAuthTokens, logout, restoreSession, saveTokens, getWaveAuthority, type WaveAuthoritySnapshot } from '@/lib/api';
import './index.css';
type Page = 'activation' | 'home' | 'settings' | 'admin';
type CommandName = 'START' | 'STOP' | 'CLOSE_ALL' | 'RESET';
type Account = {
    id: string | number;
    label: string;
    broker: string;
    login: string;
    server: string;
    mode: 'demo' | 'live';
    live_risk_acknowledged?: boolean;
    symbol: string;
    desired_state?: string;
    actual_state?: string;
    /** Set by the WEB bridge only after fresh, broker-connected, reconciled RUNNING telemetry. */
    runtime_confirmed?: boolean;
    runtime_fresh?: boolean;
    entries_allowed?: boolean;
    is_deleted?: boolean;
    last_seen?: string | null;
    telemetry?: {
        connected_to_broker?: boolean;
        mt5_connected?: boolean;
        balance?: number;
        equity?: number;
        open_positions_count?: number;
        entries_enabled?: boolean;
        runtime_confirmed?: boolean;
        runtime_fresh?: boolean;
        updated_at?: string;
        age_seconds?: number;
    };
};
type Entitlement = {
    active: boolean;
    code: string | null;
    expires_at: string | null;
    trial_uses?: number;
    trial_uses_remaining?: number;
    trial_last_activated_at?: string | null;
    trial_last_expires_at?: string | null;
    trial_cooldown_until?: string | null;
    trial_cooldown_remaining_seconds?: number;
    trial_activation_allowed?: boolean;
    trial_activation_block_reason?: string | null;
};
type ConnectorIssue = {
    status?: 'ACTIVE' | 'RESOLVED'; category?: string; message?: string;
    occurred_at?: number; resolved_at?: number; account_id?: string;
    account_login?: string; broker_server?: string;
};
type AdminLicenceUser = { id: string; user_id: string; user_email?: string | null; code: 'BOSSMODE98' | 'BOSSMODE99' | 'BOSSMODE01D'; activated_at: number; expires_at?: number | null; revoked: number | boolean; active: boolean; status: string; user_active?: number | boolean; };
type Connector = {
    id: string; installation_id: string; hostname?: string; version?: string;
    active: boolean; revoked: boolean; last_seen?: number | null;
    last_heartbeat_age_seconds?: number | null; assigned_account_count?: number;
    info?: { connector_issue?: ConnectorIssue | null; account_issues?: ConnectorIssue[]; connector_logs?: string[]; connector_logs_generated_at?: number } | null;
    assigned_accounts?: Array<{ account_id: string; user_id: string; broker?: string; server: string; login: string; mode: string }>;
};
type Credentials = {
    label: string;
    login: string;
    server: string;
    broker: string;
    symbol: string;
    password: string;
};
const LICENCE_CODES = ['BOSSMODE98', 'BOSSMODE99', 'BOSSMODE01D'] as const;
const DEFAULT_CREDENTIALS: Credentials = { label: 'My MT5 Account', login: '', server: '', broker: 'Exness', symbol: 'XAUUSD', password: '' };
const money = (value: unknown): string => {
    if (value === null || value === undefined || value === '')
        return '—';
    const n = Number(value);
    return Number.isFinite(n) ? n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—';
};
const formatTime = (value?: string | null): string => {
    if (!value)
        return '—';
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString();
};
const getError = (e: unknown): string => e instanceof Error ? e.message : 'Something went wrong. Please try again.';
// The web app's Start/Stop controls are driven by the account's persisted
// desired/actual bot state. Do not gate the UI on terminal runtime telemetry:
// once START has been accepted and the account state is RUNNING, Stop replaces
// Start and this account is eligible to reopen the dashboard on a later visit.
const isAccountRunning = (a: Account): boolean => {
    const normalize = (value: unknown): string => String(value ?? '').trim().toUpperCase().replace(/[\s-]+/g, '_');
    const desired = normalize(a.desired_state);
    const actual = normalize(a.actual_state);
    const runningStates = new Set(['RUNNING', 'START', 'STARTED', 'ACTIVE', 'ON', 'ENABLED']);
    const stoppedStates = new Set(['STOPPED', 'STOP', 'STOPPED_BY_USER', 'INACTIVE', 'OFF', 'DISABLED']);

    // An explicit persisted STOP request wins over an older actual-state value.
    if (stoppedStates.has(desired)) return false;
    if (runningStates.has(desired)) return true;
    if (stoppedStates.has(actual)) return false;
    return runningStates.has(actual);
};
function BrandMark() {
    return <span className="brand-icon" aria-label="GOLD MOBILE EA logo"><svg viewBox="0 0 48 48" role="img" aria-hidden="true" width="30" height="30" fill="none"><path d="M24 3.5 43 14.25v19.5L24 44.5 5 33.75v-19.5L24 3.5Z" fill="#123F68" stroke="#E6BD62" strokeWidth="2"/><path d="m13 29 7-10 5 6 4-5 6 9" stroke="#FFE3A0" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"/><path d="M13 34h22" stroke="#FFE3A0" strokeWidth="2.5" strokeLinecap="round"/><path d="m20 19 4-5 4 5" stroke="#E6BD62" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"/></svg></span>;
}
function Field({ label, value, onChange, type = 'text', placeholder = '', secret = false, inputMode, autoComplete, disabled = false }: {
    label: string;
    value: string;
    onChange: (v: string) => void;
    type?: string;
    placeholder?: string;
    secret?: boolean;
    inputMode?: 'text' | 'email' | 'numeric';
    autoComplete?: string;
    disabled?: boolean;
}) {
    const [visible, setVisible] = useState(false);
    return <label className="field"><span>{label}</span><div className="field-wrap"><input value={value} onChange={e => onChange(e.target.value)} type={secret ? (visible ? 'text' : 'password') : type} placeholder={placeholder} inputMode={inputMode} autoComplete={autoComplete || (secret ? 'new-password' : 'off')} disabled={disabled}/>{secret && <button type="button" className="eye" onClick={() => setVisible(v => !v)} aria-label={visible ? 'Hide password' : 'Show password'}>{visible ? <EyeOff size={19}/> : <Eye size={19}/>}</button>}</div></label>;
}
function Message({ text, ok = false }: {
    text: string;
    ok?: boolean;
}) {
    return <div className={`message ${ok ? 'success' : 'error'}`} role={ok ? 'status' : 'alert'}>{ok ? <CheckCircle2 size={18}/> : <AlertTriangle size={18}/>}<span>{text}</span></div>;
}
function Button({ children, onClick, kind = 'primary', busy = false, disabled = false, compact = false, icon }: {
    children: React.ReactNode;
    onClick?: () => void;
    kind?: 'primary' | 'outline' | 'danger';
    busy?: boolean;
    disabled?: boolean;
    compact?: boolean;
    icon?: React.ReactNode;
}) {
    return <button type="button" className={`btn ${kind} ${compact ? 'compact' : ''}`} onClick={onClick} disabled={disabled || busy}>{busy ? <Loader2 className="spin" size={19}/> : icon}{children}</button>;
}
function PasswordChangeForm({ onChanged }: {
    onChanged: () => void;
}) {
    const [currentPassword, setCurrentPassword] = useState('');
    const [newPassword, setNewPassword] = useState('');
    const [confirmPassword, setConfirmPassword] = useState('');
    const [busy, setBusy] = useState(false);
    const [message, setMessage] = useState('');
    const submit = async (e: FormEvent<HTMLFormElement>) => {
        e.preventDefault();
        setMessage('');
        if (!currentPassword || !newPassword)
            return setMessage('Enter your current and new passwords.');
        if (newPassword.length < 8)
            return setMessage('Your new password must contain at least 8 characters.');
        if (newPassword === currentPassword)
            return setMessage('Your new password must differ from your current password.');
        if (newPassword !== confirmPassword)
            return setMessage('The new passwords do not match.');
        setBusy(true);
        try {
            await api('/api/auth/password/change', 'POST', { current_password: currentPassword, new_password: newPassword }, true);
            clearAuthTokens();
            onChanged();
        }
        catch (e) {
            setMessage(getError(e));
            setBusy(false);
        }
    };
    return <div className="panel stack"><div className="row"><span className="icon-bubble"><LockKeyhole /></span><div><h3>CHANGE PASSWORD</h3><p className="muted small">Update the password used to sign in to GOLD MOBILE EA.</p></div></div><form onSubmit={submit} className="stack"><Field label="CURRENT PASSWORD" value={currentPassword} onChange={setCurrentPassword} secret autoComplete="current-password"/><Field label="NEW PASSWORD" value={newPassword} onChange={setNewPassword} secret/><Field label="CONFIRM NEW PASSWORD" value={confirmPassword} onChange={setConfirmPassword} secret/>{message && <Message text={message}/>}<button className="btn primary" type="submit" disabled={busy}>{busy && <Loader2 className="spin" size={19}/>}{busy ? 'Changing Password...' : 'Change Password'}</button></form></div>;
}
function OwnerMfaSetup() {
    const [secret, setSecret] = useState('');
    const [code, setCode] = useState('');
    const [recovery, setRecovery] = useState<string[]>([]);
    const [busy, setBusy] = useState(false);
    const [message, setMessage] = useState('');
    const [mfaEnabled, setMfaEnabled] = useState<boolean | null>(null);
    useEffect(() => {
        let active = true;
        api<any>('/api/admin/owner/session', 'GET', undefined, true)
            .then(result => { if (active) setMfaEnabled(result?.mfa_enabled === true); })
            .catch(error => { if (active) setMessage(getError(error)); });
        return () => { active = false; };
    }, []);
    const begin = async () => {
        if (mfaEnabled !== false) return;
        setBusy(true); setMessage('');
        try { const result = await api<any>('/api/auth/mfa/setup', 'GET'); setSecret(String(result.secret || '')); setRecovery([]); }
        catch (error) { setMessage(getError(error)); }
        finally { setBusy(false); }
    };
    const enable = async () => {
        if (!/^\d{6}$/.test(code.trim())) { setMessage('Enter the current 6-digit authenticator code.'); return; }
        setBusy(true); setMessage('');
        try { const result = await api<any>('/api/auth/mfa/enable', 'POST', { code: code.trim() }); setRecovery(Array.isArray(result.recovery_codes) ? result.recovery_codes : []); setSecret(''); setCode(''); setMfaEnabled(true); setMessage('Owner MFA is enabled. Save every recovery code now; each works once.'); }
        catch (error) { setMessage(getError(error)); }
        finally { setBusy(false); }
    };
    return <div className="panel stack"><h3>OWNER MULTI-FACTOR AUTHENTICATION</h3><p className="muted small">Protect owner administration with an authenticator app and one-time recovery codes.</p>{mfaEnabled === true ? <div className="subtle-card"><b>Owner MFA is ENABLED.</b><p className="small muted">Owner administration requires an authenticator code or an unused recovery code. This setup panel cannot reset an already-enabled authenticator.</p></div> : mfaEnabled === false ? <button type="button" className="btn outline" disabled={busy} onClick={() => void begin()}>{busy ? 'Please wait…' : 'Set Up Owner MFA'}</button> : <p className="muted small">Checking owner MFA status…</p>}{secret && <div className="subtle-card stack"><b>Authenticator setup key</b><code style={{overflowWrap:'anywhere'}}>{secret}</code><p className="small muted">Add this key manually in Google Authenticator, Microsoft Authenticator, or another TOTP app. Then enter the current 6-digit code below.</p><Field label="AUTHENTICATOR CODE" value={code} onChange={setCode} inputMode="numeric" placeholder="000000"/><button type="button" className="btn primary" disabled={busy} onClick={() => void enable()}>Confirm and Enable MFA</button></div>}{recovery.length > 0 && <div className="subtle-card stack"><b>Save these recovery codes securely</b>{recovery.map(item => <code key={item}>{item}</code>)}</div>}{message && <Message text={message} ok={recovery.length > 0}/>}</div>;
}

function Auth({ onAuthed, initialNotice = '' }: {
    onAuthed: () => void;
    initialNotice?: string;
}) {
    const [mode, setMode] = useState<'login' | 'register' | 'verify'>('login');
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [code, setCode] = useState('');
    const [mfaCode, setMfaCode] = useState('');
    const [busy, setBusy] = useState(false);
    const [resending, setResending] = useState(false);
    const [message, setMessage] = useState(initialNotice);
    const [success, setSuccess] = useState(Boolean(initialNotice));
    const clearMessage = () => { setMessage(''); setSuccess(false); };
    const acceptTokens = (r: any) => {
        if (typeof r?.access_token !== 'string' || !r.access_token.trim() || typeof r?.refresh_token !== 'string' || !r.refresh_token.trim())
            throw new Error('The authentication server did not return a complete login session.');
        saveTokens(r.access_token, r.refresh_token);
        onAuthed();
    };
    const submit = async (e: FormEvent<HTMLFormElement>) => {
        e.preventDefault();
        if (busy)
            return;
        setBusy(true);
        clearMessage();
        const normalizedEmail = email.trim().toLowerCase();
        try {
            if (!normalizedEmail)
                throw new Error('Enter your email address.');
            if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalizedEmail))
                throw new Error('Enter a valid email address.');
            if (mode === 'login' || mode === 'register') {
                if (!password)
                    throw new Error('Enter your password.');
                if (mode === 'register' && password.length < 8)
                    throw new Error('Password must contain at least 8 characters.');
                const r = await api<any>(`/api/auth/${mode}`, 'POST', { email: normalizedEmail, password, mfa_code: mfaCode.trim() }, false);
                if (r?.access_token && r?.refresh_token)
                    acceptTokens(r);
                else if (mode === 'register') {
                    setMode('verify');
                    setMessage(r?.message || 'Your account was created. Check your email for the verification code.');
                    setSuccess(true);
                }
                else
                    throw new Error('The server did not return a login session.');
            }
            else {
                if (!code.trim())
                    throw new Error('Enter the verification code.');
                acceptTokens(await api<any>('/api/auth/verify-email', 'POST', { email: normalizedEmail, code: code.trim() }, false));
            }
        }
        catch (e) {
            setMessage(getError(e));
            setSuccess(false);
        }
        finally {
            setBusy(false);
        }
    };
    const resendCode = async () => {
        if (resending || busy)
            return;
        const normalizedEmail = email.trim().toLowerCase();
        if (!normalizedEmail) {
            setMessage('Enter your email address first.');
            setSuccess(false);
            return;
        }
        setResending(true);
        clearMessage();
        try {
            await api('/api/auth/verification/resend', 'POST', { email: normalizedEmail }, false);
            setMessage('A new verification code was requested. Check your email.');
            setSuccess(true);
        }
        catch (e) {
            setMessage(getError(e));
            setSuccess(false);
        }
        finally {
            setResending(false);
        }
    };
    const title = mode === 'login' ? 'Welcome Back' : mode === 'register' ? 'Create Account' : 'Verify Email';
    return <div className="auth-screen"><div className="brand"><BrandMark /><b>GOLD MOBILE EA</b></div><h1>{title}</h1><p className="muted auth-sub">Secure access to your personal MT5 control panel.</p><form onSubmit={submit} className="stack"><Field label="EMAIL ADDRESS" value={email} onChange={setEmail} type="email" inputMode="email" placeholder="Enter your registered email" autoComplete="email"/>{(mode === 'login' || mode === 'register') && <Field label="PASSWORD" value={password} onChange={setPassword} secret placeholder={mode === 'register' ? 'Create a password' : 'Enter your password'} autoComplete={mode === 'login' ? 'current-password' : 'new-password'}/>}{mode === 'login' && <Field label="OWNER AUTHENTICATOR CODE (IF ENABLED)" value={mfaCode} onChange={setMfaCode} placeholder="6-digit code or recovery code" inputMode="numeric" autoComplete="one-time-code"/>}{mode === 'verify' && <Field label="VERIFICATION CODE" value={code} onChange={setCode} placeholder="Enter the code from your email" inputMode="numeric"/>}<button className="btn primary" type="submit" disabled={busy}>{busy && <Loader2 className="spin" size={19}/>}{mode === 'login' ? 'Sign In' : mode === 'register' ? 'Create Account' : 'Verify Email'}</button></form>{message && <Message text={message} ok={success}/>}<div className="auth-links">{mode === 'login' && <button type="button" onClick={() => { setMode('register'); clearMessage(); }}>New here? Create an account</button>}{mode !== 'login' && <button type="button" onClick={() => { setMode('login'); setCode(''); clearMessage(); }}>Back to Sign In</button>}{mode === 'verify' && <button type="button" disabled={resending || busy} onClick={() => void resendCode()}>{resending ? 'Requesting new code...' : 'Resend verification code'}</button>}{mode === 'login' && <p className="muted small">To change your password, sign in and open Settings.</p>}</div></div>;
}
function Metric({ label, value, icon, good = false, wide = false }: {
    label: string;
    value: string;
    icon: React.ReactNode;
    good?: boolean;
    wide?: boolean;
}) {
    return <div className={`metric ${wide ? 'wide' : ''}`}><div className="metric-top"><span>{label}</span>{icon}</div><b className={good ? 'good' : ''}>{value}</b></div>;
}
function Info({ label, value }: {
    label: string;
    value: string;
}) { return <div className="info-row"><span>{label}</span><b>{value}</b></div>; }

/* OWNER ADMIN PORTAL — integrated into this existing file so no new source file is required. */
type AdminSection = 'overview' | 'providers' | 'customers' | 'licences' | 'computers' | 'accounts' | 'wix-overview' | 'wix' | 'wix-audit' | 'companies' | 'security' | 'activity' | 'analytics' | 'audit' | 'notifications' | 'health' | 'configuration' | 'search';
const ADMIN_NAV: Array<{ id: AdminSection; label: string; group: string }> = [
  { id: 'overview', label: 'Platform overview', group: 'MANAGEMENT' },
  { id: 'providers', label: 'Execution providers', group: 'MANAGEMENT' },
  { id: 'customers', label: 'Customers', group: 'MANAGEMENT' },
  { id: 'licences', label: 'Licences & access', group: 'MANAGEMENT' },
  { id: 'computers', label: 'Computers & connectors', group: 'MANAGEMENT' },
  { id: 'accounts', label: 'Gold Scalper AI MT5 accounts', group: 'MANAGEMENT' },
  { id: 'wix-overview', label: 'WIX command overview', group: 'MANAGEMENT' },
  { id: 'wix', label: 'Customer installations', group: 'MANAGEMENT' },
  { id: 'wix-audit', label: 'WIX audit & activity', group: 'INTELLIGENCE' },
  { id: 'companies', label: 'Companies', group: 'MANAGEMENT' },
  { id: 'security', label: 'Security & permissions', group: 'MANAGEMENT' },
  { id: 'activity', label: 'Live activity', group: 'INTELLIGENCE' },
  { id: 'analytics', label: 'Analytics & reports', group: 'INTELLIGENCE' },
  { id: 'audit', label: 'Audit history', group: 'INTELLIGENCE' },
  { id: 'notifications', label: 'Notifications', group: 'INTELLIGENCE' },
  { id: 'health', label: 'System health', group: 'SYSTEM' },
  { id: 'configuration', label: 'Configuration', group: 'SYSTEM' },
  { id: 'search', label: 'Global search', group: 'SYSTEM' },
];
function adminRows(payload: any): any[] {
  if (Array.isArray(payload)) return payload;
  if (!payload || typeof payload !== 'object') return [];
  for (const value of Object.values(payload)) if (Array.isArray(value)) return value as any[];
  return [];
}
function adminText(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}
function adminStatusTone(key: string, value: unknown): 'success' | 'failed' | 'pending' | '' {
  const field = key.toLowerCase();
  const text = adminText(value).toLowerCase();
  if (typeof value === 'boolean') {
    const negativeFlag = /(banned|suspended|blocked|revoked|expired|disabled|offline|failed|error|rejected)/.test(field);
    const positiveFlag = /(active|connected|verified|allowed|enabled|healthy|running|online|eligible)/.test(field);
    if (negativeFlag) return value ? 'failed' : '';
    if (positiveFlag) return value ? 'success' : 'failed';
    return '';
  }
  if (/(failed|error|banned|blocked|revoked|expired|offline|inactive|not connected|rejected|suspended|false|disabled)/.test(text)) return 'failed';
  if (/(active|connected|verified|allowed|enabled|healthy|running|success|done|sent|resolved|online|true)/.test(text)) return 'success';
  if (/(pending|waiting|processing|unknown|warning|queued)/.test(text)) return 'pending';
  return '';
}
function AdminDataTable({ rows, empty = 'No records were returned by the server.', maxColumns = 9 }: { rows: any[]; empty?: string; maxColumns?: number }) {
  if (!rows.length) return <div className="admin-empty">{empty}</div>;
  const keys = Array.from(new Set(rows.slice(0, 30).flatMap(row => Object.keys(row || {})))).slice(0, maxColumns);
  return <div className="admin-table-wrap"><table className="admin-table"><thead><tr>{keys.map(key => <th key={key}>{key.replace(/_/g, ' ')}</th>)}</tr></thead><tbody>{rows.slice(0, 300).map((row, index) => <tr key={String(row.id || row.user_id || row.account_id || row.installation_id || index)}>{keys.map(key => <td key={key} title={adminText(row?.[key])}>{adminStatusTone(key,row?.[key]) ? <span className={`admin-status-chip ${adminStatusTone(key,row?.[key])}`}>{adminText(row?.[key]).length > 180 ? `${adminText(row[key]).slice(0,177)}…` : adminText(row?.[key])}</span> : (adminText(row?.[key]).length > 180 ? `${adminText(row[key]).slice(0,177)}…` : adminText(row?.[key]))}</td>)}</tr>)}</tbody></table></div>;
}
function AdminPortal({ onClose, onSignOut }: { onClose: () => void; onSignOut: () => void }) {
  // The owner enters through a product selector. Each product has its own
  // navigation and data loading path; Gold and WIX controls never share records.
  const [product, setProduct] = useState<'select' | 'gold' | 'wix'>('select');
  const [section, setSection] = useState<AdminSection>('overview');
  const [payload, setPayload] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [pending, setPending] = useState('');
  const [query, setQuery] = useState('');
  const [mobileNav, setMobileNav] = useState(false);
  const [reason, setReason] = useState('');
  const [companyName, setCompanyName] = useState('');
  const [companyCode, setCompanyCode] = useState('');
  const [ownerEmail, setOwnerEmail] = useState('');
  const [detailPayload, setDetailPayload] = useState<any>(null);
  const [wixSearch, setWixSearch] = useState('');
  const [activeWave, setActiveWave] = useState<WaveAuthoritySnapshot | null>(null);
  const [waveCheckedAt, setWaveCheckedAt] = useState<number | null>(null);
  useEffect(() => {
    let live = true;
    const refreshWave = async () => {
      const snapshot = await getWaveAuthority(true).catch(() => null);
      if (live) { setActiveWave(snapshot); setWaveCheckedAt(Date.now()); }
    };
    void refreshWave();
    const timer = window.setInterval(refreshWave, 15000);
    return () => { live = false; window.clearInterval(timer); };
  }, []);
  const rows = useMemo(() => adminRows(payload), [payload]);
  const load = useCallback(async (target: AdminSection = section, preserveMessages = false) => {
    setBusy(true); if (!preserveMessages) { setError(''); setSuccess(''); setPending(''); }
    try {
      let result: any;
      if (target === 'overview') {
        const [overview, connectors, accounts, entitlements, session] = await Promise.allSettled([
          ownerAdminApi<any>('/api/admin/owner/overview'),
          ownerAdminApi<any>('/api/admin/connectors'),
          ownerAdminApi<any>('/api/admin/accounts'),
          ownerAdminApi<any>('/api/admin/entitlements'),
          ownerAdminApi<any>('/api/admin/owner/session'),
        ]);
        if (overview.status !== 'fulfilled') throw overview.reason;
        result = {
          ...overview.value,
          connector_summary: connectors.status === 'fulfilled' ? connectors.value : { unavailable: getError(connectors.reason) },
          account_summary: accounts.status === 'fulfilled' ? accounts.value : { unavailable: getError(accounts.reason) },
          licence_summary: entitlements.status === 'fulfilled' ? entitlements.value : { unavailable: getError(entitlements.reason) },
          owner: session.status === 'fulfilled' ? session.value.owner : null,
        };
      }
      else if (target === 'providers') result = await ownerAdminApi<any>('/api/admin/provider-control');
      else if (target === 'customers') result = await ownerAdminApi<any>(`/api/admin/customers?limit=1000${query ? `&q=${encodeURIComponent(query)}` : ''}`);
      else if (target === 'licences') result = await ownerAdminApi<any>('/api/admin/entitlements');
      else if (target === 'computers') result = await ownerAdminApi<any>('/api/admin/connectors');
      else if (target === 'accounts') result = await ownerAdminApi<any>('/api/admin/accounts');
      else if (target === 'wix-overview') result = await ownerAdminApi<any>('/api/admin/wix/overview');
      else if (target === 'wix') result = await ownerAdminApi<any>('/api/admin/wix/installations');
      else if (target === 'wix-audit') result = await ownerAdminApi<any>('/api/admin/wix/audit?limit=500');
      else if (target === 'companies') result = await ownerAdminApi<any>('/api/admin/companies');
      else if (target === 'security') result = await ownerAdminApi<any>('/api/admin/security');
      else if (target === 'activity') result = await ownerAdminApi<any>('/api/admin/live-activity');
      else if (target === 'analytics') result = await ownerAdminApi<any>('/api/admin/analytics');
      else if (target === 'audit') result = await ownerAdminApi<any>('/api/admin/audit-history?limit=500');
      else if (target === 'notifications') {
        const [users, notices] = await Promise.all([ownerAdminApi<any>('/api/admin/whatsapp/users'), ownerAdminApi<any>('/api/admin/whatsapp/notifications?limit=300')]);
        result = { users: users.users || [], notifications: notices.notifications || [] };
      }
      else if (target === 'health') {
        // Keep three distinct facts separate: WEB process/database health,
        // authenticated WEB-to-BOT readiness, and WEB configuration flags.
        // None of these is presented as proof that a connector or broker is trading.
        const [web, bridge, configuration] = await Promise.allSettled([
          api<any>('/api/health', 'GET', undefined, false),
          api<any>('/api/health/ready'),
          ownerAdminApi<any>('/api/admin/system-configuration'),
        ]);
        result = {
          web_health: web.status === 'fulfilled' ? web.value : { error: getError(web.reason) },
          web_to_bot_readiness: bridge.status === 'fulfilled' ? bridge.value : { error: getError(bridge.reason) },
          web_configuration: configuration.status === 'fulfilled' ? configuration.value : { error: getError(configuration.reason) },
        };
      }
      else if (target === 'configuration') result = await ownerAdminApi<any>('/api/admin/system-configuration');
      else result = await ownerAdminApi<any>(`/api/admin/search?q=${encodeURIComponent(query)}`);
      setPayload(result);
      if (target === 'overview') setOwnerEmail(String(result?.owner?.email || result?.email || ''));
    } catch (e) { setPayload(null); setError(getError(e)); }
    finally { setBusy(false); }
  }, [section, query]);
  useEffect(() => { if (product !== 'select') void load(section); }, [product, section, load]);
  // Refresh only the currently selected product's live fleet views. The server
  // heartbeat remains the source of truth; this timer refreshes the display.
  useEffect(() => {
    const goldFleet = product === 'gold' && section === 'computers';
    const wixFleet = product === 'wix' && ['wix-overview', 'wix', 'wix-audit'].includes(section);
    if (!goldFleet && !wixFleet) return;
    const target: AdminSection = section;
    const timer = window.setInterval(() => { void load(target, true); }, 15000);
    return () => window.clearInterval(timer);
  }, [product, section, load]);
  const action = async (label: string, path: string, method: 'POST' | 'PATCH' | 'DELETE', body?: unknown) => {
    if (!window.confirm(`Confirm: ${label}?`)) return;
    setBusy(true); setError(''); setSuccess(''); setPending('');
    try {
      await ownerAdminApi(path, method, body);
      await load(section, true);
      if (label.toLowerCase().startsWith('send ')) {
        setPending(`${label} was accepted by the BOT service. Execution is still awaiting connector and broker confirmation; this is not marked as successful yet. Refresh the account inventory to inspect the latest reported state.`);
      } else {
        setSuccess(`${label} was confirmed by the server.`);
      }
    }
    catch (e) { setError(getError(e)); }
    finally { setBusy(false); }
  };
  const changeCustomer = async (userId: string, operation: string) => {
    const why = window.prompt(`Reason for ${operation.replace(/_/g, ' ')} (required for the audit record):`, reason);
    if (why === null) return;
    setReason(why);
    await action(`Customer ${operation}`, `/api/admin/customers/${encodeURIComponent(userId)}/control`, 'POST', { action: operation, reason: why });
  };
  const title = product === 'wix' ? (ADMIN_NAV.find(item => item.id === section)?.label || 'WIX command center') : (ADMIN_NAV.find(item => item.id === section)?.label || 'Gold Scalper AI command center');
  const overview = payload?.overview || {};
  const visibleNav = product === 'wix' ? ADMIN_NAV.filter(item => item.id.startsWith('wix-') || item.id === 'wix') : ADMIN_NAV.filter(item => !item.id.startsWith('wix'));
  const switchProduct = () => { setProduct('select'); setMobileNav(false); setPayload(null); setError(''); setSuccess(''); setPending(''); };
  const renderActions = () => {
    if (section === 'customers') return <div className="admin-action-grid"><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search customer email or ID"/><button className="btn outline" onClick={() => void load('customers')}>Search</button></div>;
    if (section === 'companies') return <div className="admin-action-grid"><input value={companyName} onChange={e => setCompanyName(e.target.value)} placeholder="New company name"/><input value={companyCode} onChange={e => setCompanyCode(e.target.value)} placeholder="Unique company code"/><button className="btn primary" disabled={!companyName.trim() || !companyCode.trim() || busy} onClick={async () => { try { await ownerAdminApi('/api/admin/companies', 'POST', { name: companyName.trim(), code: companyCode.trim() }); setCompanyName(''); setCompanyCode(''); await load('companies',true); setSuccess('Company creation was confirmed by the server.'); } catch (e) { setError(getError(e)); } }}>Create company</button></div>;
    if (section === 'search') return <div className="admin-action-grid"><input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search customers, IDs or audit actions"/><button className="btn primary" onClick={() => void load('search')}>Search platform</button></div>;
    return <button className="btn outline" disabled={busy} onClick={() => void load(section)}>↻ Refresh live data</button>;
  };
  if (product === 'select') return <div className="owner-admin-shell"><main className="owner-admin-main" style={{width:'100%',margin:0}}>
    <header className="owner-admin-topbar"><div><small>PRIVATE ADMINISTRATION / PRODUCT SELECTOR</small><h1>OWNER CONTROL CENTER</h1></div><div className="admin-top-actions"><span className="admin-owner-chip">OWNER ACCESS</span><button className="btn outline" onClick={onClose}><House size={17}/> Back to User Web</button></div></header>
    <div className="owner-admin-content" style={{maxWidth:1180,margin:'0 auto',width:'100%'}}>
      <div className="admin-section-toolbar"><div><h2>Select a product workspace</h2><p>Each product opens an independent administration area with its own customers, installations, controls and audit trail.</p></div></div>
      <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(280px,1fr))',gap:18,marginTop:20}}>
        <button type="button" className="admin-panel stack" onClick={() => { setProduct('gold'); setSection('overview'); }} style={{textAlign:'left',cursor:'pointer',minHeight:245,border:'1px solid rgba(212,170,83,.45)',background:'linear-gradient(145deg,rgba(20,48,76,.96),rgba(8,19,34,.98))',color:'inherit',padding:24}}>
          <span className="owner-admin-mark" style={{display:'inline-flex',alignItems:'center',justifyContent:'center'}}>GS</span><h2 style={{margin:'12px 0 0'}}>GOLD SCALPER AI</h2><p className="muted">Original Gold Scalper AI platform</p><div className="stack"><b>Manage the existing platform</b><span className="muted small">Customers, web licences, MT5 accounts, Windows connectors, BOT operations, security, notifications and platform health.</span></div><span className="btn primary" style={{alignSelf:'flex-start',pointerEvents:'none'}}>Open Gold Scalper AI →</span>
        </button>
        <button type="button" className="admin-panel stack" onClick={() => { setProduct('wix'); setSection('wix-overview'); }} style={{textAlign:'left',cursor:'pointer',minHeight:245,border:'1px solid rgba(38,184,199,.5)',background:'linear-gradient(145deg,rgba(10,57,68,.96),rgba(8,19,34,.98))',color:'inherit',padding:24}}>
          <span className="owner-admin-mark" style={{display:'inline-flex',alignItems:'center',justifyContent:'center',background:'#0d6874'}}>WX</span><h2 style={{margin:'12px 0 0'}}>WIX GOLD SCALPER BOT</h2><p className="muted">Independent MT5 EA product</p><div className="stack"><b>Control every registered EA installation</b><span className="muted small">Automatic EA registration, customer and MT5 identities, computer fleet, installation access, block and restore controls, heartbeat visibility and WIX-only audit history.</span></div><span className="btn primary" style={{alignSelf:'flex-start',pointerEvents:'none'}}>Open WIX Command Center →</span>
        </button>
      </div>
      <div className="admin-panel" style={{marginTop:18}}><b>Separation and safety</b><p className="muted small">WIX access controls apply only to WIX EA installations. Gold Scalper AI customer accounts, licences and Windows connector controls remain in their original workspace. Neither dashboard treats a reported or queued action as broker-confirmed execution.</p></div>
      <div className="owner-admin-sidebar-bottom" style={{marginTop:18}}><span className="admin-live-dot"/> Authenticated owner session{ownerEmail && <small>{ownerEmail}</small>}<button onClick={onSignOut}>Sign out</button></div>
    </div>
  </main></div>;
  return <div className="owner-admin-shell">
    <aside className={`owner-admin-sidebar ${mobileNav ? 'mobile-open' : ''}`}>
      <div className="owner-admin-brand"><span className="owner-admin-mark">{product === 'wix' ? 'WX' : 'GS'}</span><div><b>{product === 'wix' ? 'WIX GOLD SCALPER BOT' : 'GOLD SCALPER AI'}</b><small>{product === 'wix' ? 'WIX COMMAND CENTER' : 'OWNER CONTROL CENTER'}</small></div><button className="admin-mobile-close" onClick={() => setMobileNav(false)}>×</button></div>
      <div className="owner-admin-nav">{['MANAGEMENT','INTELLIGENCE','SYSTEM'].map(group => <div key={group}><div className="admin-nav-label">{group}</div>{visibleNav.filter(item => item.group === group).map(item => <button key={item.id} className={`admin-nav-item ${section === item.id ? 'selected' : ''}`} onClick={() => { setSection(item.id); setMobileNav(false); }}><span>{item.label}</span>{section === item.id && <i/>}</button>)}</div>)}</div>
      <div className="owner-admin-sidebar-bottom"><span className="admin-live-dot"/> Authenticated owner session{ownerEmail && <small>{ownerEmail}</small>}<button onClick={switchProduct}><Layers size={16}/> Switch product</button><button onClick={onClose}><House size={16}/> Back to User Web</button><button onClick={onSignOut}>Sign out</button></div>
    </aside>
    <main className="owner-admin-main">
      <header className="owner-admin-topbar"><button className="admin-menu-toggle" onClick={() => setMobileNav(true)}>☰</button><div><small>{product === 'wix' ? 'OWNER CONTROL CENTER / WIX PRODUCT' : 'OWNER CONTROL CENTER / GOLD SCALPER AI'}</small><h1>{title}</h1></div><div className="admin-top-actions"><span className="admin-owner-chip">OWNER ACCESS</span><button className="btn outline" onClick={switchProduct}><Layers size={16}/> Products</button><button className="btn outline" onClick={onClose}><House size={17}/> Back to User Web</button><button className="btn outline" onClick={() => void load(section)} disabled={busy}>Refresh</button></div></header>
      <div className="owner-admin-content">
        {(error || success || pending) && <div className={`admin-feedback ${error ? 'error' : success ? 'success' : 'pending'}`} role={error ? 'alert' : 'status'}>{error || success || pending}</div>}
        <div className="admin-section-toolbar"><div><h2>{title}</h2><p>Live information returned by your Gold Scalper AI services. Unavailable data is shown as unavailable, never assumed healthy.</p></div>{renderActions()}</div>
        {busy && <div className="admin-loading">Loading platform information…</div>}
        {section === 'overview' && <><div className="admin-panel"><div className="row-between"><h3>LIVE SYSTEM ROUTING AUTHORITY</h3><span className={`pill ${activeWave?.state === 'ACTIVE' && activeWave.routing_allowed ? 'pill-green' : ''}`}>{activeWave?.state === 'ACTIVE' && activeWave.routing_allowed ? 'ACTIVE' : 'UNAVAILABLE / BLOCKED'}</span></div><div className="admin-kpi-grid">{[['Active WEB', activeWave ? `WEB${activeWave.active_wave}` : 'Unverified'],['Active WEB endpoint', activeWave?.active_web_base_url || 'Not verified'],['Active BOT', activeWave?.bot_route?.service_id || 'Unverified'],['BOT endpoint', activeWave?.bot_route?.base_url || 'Not returned'],['Authority epoch', activeWave ? String(activeWave.epoch) : '—'],['Execution provider', activeWave?.selected_provider === 'metaapi' ? 'MetaApi' : activeWave?.selected_provider === 'connector' ? 'Windows Connector' : 'Unverified'],['Provider revision', activeWave ? String(activeWave.provider_revision) : '—'],['Authority response source', activeWave?.local_web?.service_id || 'Unavailable'],['Routing permission', activeWave?.routing_allowed ? 'ALLOWED' : 'BLOCKED']].map(([label,value]) => <div className="admin-kpi" key={String(label)}><span>{label}</span><b>{value}</b></div>)}</div><p className="muted small">Authority refresh: {waveCheckedAt ? formatTime(new Date(waveCheckedAt).toISOString()) : 'Checking…'}. This is the shared Render authority returned by WEB, not a guessed deployment status.</p></div><div className="admin-kpi-grid">{[['Customers',overview.customers],['Active customers',overview.active_customers],['Restricted customers',overview.disabled_customers],['Admin accounts',overview.admin_accounts],['Active sessions',overview.active_sessions],['Companies',overview.companies],['Banned',overview.banned],['Suspended',overview.suspended],['Registered computers',overview.connector_summary?.connectors?.length],['Online connectors',overview.connector_summary?.active_count],['MT5 accounts',overview.account_summary?.accounts?.length],['Licence records',overview.licence_summary?.entitlements?.length]].map(([label,value]) => <div className="admin-kpi" key={String(label)}><span>{label}</span><b>{value === undefined ? '—' : adminText(value)}</b></div>)}</div><section className="admin-panel"><h3>Recent owner activity</h3><AdminDataTable rows={overview.recent_admin_activity || []}/></section></>}
        {section === 'providers' && <div className="admin-panel stack">
          <div className="row-between"><div><h3>EXECUTION PROVIDER CONTROL</h3><p className="muted">One platform-owned MetaApi master token can serve separately mapped customer MT5 accounts. Windows Connector remains the default provider.</p></div><span className="pill">ADMIN HANDOVER CONTROL</span></div>
          <div className="subtle-card">
            <b>PROVIDER SWITCH — ADMIN CONTROL</b>
            <p className="small muted">Choose the destination provider to begin a controlled handover. This creates a signed-quiescence and reconciliation workflow; it does not switch authority immediately or enable live trading. The old provider remains authoritative until the backend verifies every required gate and the owner commits the handover.</p>
            <div className="admin-button-row">
              <button type="button" className="btn outline" disabled={busy || !payload?.shared_authority?.available || payload?.shared_authority?.wave_state !== 'ACTIVE' || payload?.selected_provider === 'connector' || !Number.isInteger(payload?.revision)} onClick={() => void action('Request provider handover to Windows Connector','/api/admin/provider-control/handover','POST',{target_provider:'connector',expected_revision:payload.revision})}>Request switch to Windows Connector</button>
              <button type="button" className="btn primary" disabled={busy || !payload?.shared_authority?.available || payload?.shared_authority?.wave_state !== 'ACTIVE' || payload?.selected_provider === 'metaapi' || !Number.isInteger(payload?.revision)} onClick={() => void action('Request provider handover to MetaApi','/api/admin/provider-control/handover','POST',{target_provider:'metaapi',expected_revision:payload.revision})}>Request switch to MetaApi</button>
            </div>
            <Info label="CURRENT AUTHORITY" value={payload?.shared_authority?.available ? `${payload.selected_provider === 'metaapi' ? 'MetaApi' : 'Windows Connector'} / revision ${payload.revision}` : 'Unavailable — switching controls locked'}/>
            <Info label="HANDOVER STATUS" value={payload?.handover?.state || 'No handover request recorded'}/>
            <Info label="HANDOVER BLOCKERS" value={adminText(payload?.handover?.blocker_codes || [])}/>
          </div>
          <div className="admin-kpi-grid">
            <div className="admin-kpi"><span>Selected provider</span><b>{payload?.selected_provider === 'metaapi' ? 'MetaApi' : 'Windows Connector'}</b></div>
            <div className="admin-kpi"><span>MetaApi master token</span><b>{payload?.metaapi?.master_token_configured ? 'Configured' : 'Not configured'}</b></div>
            <div className="admin-kpi"><span>Mapped client accounts</span><b>{payload?.client_account_mapping?.count ?? 0}</b></div>
            <div className="admin-kpi"><span>Provider switching</span><b>{payload?.provider_switching_enabled ? 'Enabled' : 'Not enabled yet'}</b></div>
            <div className="admin-kpi"><span>MetaApi trade adapter</span><b>{payload?.trade_adapter_configured ? (payload?.trade_adapter_enabled ? 'Enabled by Render flag' : 'Installed / safely disabled') : 'Not installed'}</b></div>
            <div className="admin-kpi"><span>Central BOT dispatch</span><b>{payload?.bot_dispatch_enabled ? 'Enabled by Render flag' : 'Installed / safely disabled'}</b></div>
            <div className="admin-kpi"><span>Authoritative active wave</span><b>{payload?.shared_authority?.available ? `Wave ${payload.shared_authority.active_wave}` : 'Unavailable'}</b></div>
            <div className="admin-kpi"><span>Provider authority revision</span><b>{payload?.shared_authority?.provider_revision ?? '—'}</b></div>
            <div className="admin-kpi"><span>Wave authority state</span><b>{payload?.shared_authority?.wave_state || 'Unavailable'}</b></div>
          </div>
          <h4>MetaApi central account</h4>
          <Info label="MASTER TOKEN" value={payload?.metaapi?.master_token_masked || 'Not configured in Render'}/>
          <Info label="REGION" value={payload?.metaapi?.region || 'Not configured'}/>
          <Info label="TOKEN SECURITY" value="Master token remains server-side; it is never returned to the browser."/>
          <Info label="TERMINAL CLIENT API" value={payload?.metaapi?.client_api_configured ? (payload?.metaapi?.client_api_url_host || 'Configured') : 'Not configured'}/>
          <Info label="TRADE ADAPTER GATE" value={payload?.trade_adapter_enabled ? 'Render execution flag is enabled; end-to-end BOT dispatch is still a separate acceptance requirement.' : 'Adapter installed; live execution remains disabled by default.'}/>
          <Info label="BOT DISPATCH GATE" value={payload?.bot_dispatch_enabled ? 'Central BOT dispatch flag is enabled. Live use still requires the later MetaApi observation/reconciliation and provider-handover acceptance.' : 'Central BOT dispatch is installed but disabled by default; set METAAPI_BOT_DISPATCH_ENABLED only after acceptance.'}/>
          <Info label="PLAN / BILLING" value={payload?.metaapi?.plan_status === 'NOT_QUERIED' ? 'Not exposed by the connected MetaApi quota endpoint; plan, payment and auto-payment status are not verified.' : adminText(payload?.metaapi?.plan_status)}/>
          <Info label="USAGE" value={payload?.metaapi?.quota?.status === 'LIVE' ? 'Live regional account and deployed-account quota is shown below.' : 'Usage unavailable until MetaApi returns live quota data.'}/>
          {payload?.handover && <div className="subtle-card">
            <b>Destination provider readiness</b>
            <p className="small muted">A signed BOT quiescence acknowledgement is required first. Probing MetaApi performs read-only account, position, pending-order and 24-hour history requests for every owned mapped account. This can consume MetaApi API credits. No provider switch occurs.</p>
            <div className="admin-button-row">
              <button className="btn outline" disabled={busy || !payload?.handover?.id || !payload?.handover?.bot_ack_at} onClick={() => void action('Probe destination provider readiness','/api/admin/provider-control/handover/readiness','POST',{handover_id:payload.handover.id})}>Probe destination readiness</button>
              <button className="btn primary" disabled={busy || !payload?.handover?.id || payload?.handover?.state !== 'AWAITING_BOT_RECONCILIATION' || payload?.handover?.destination_readiness?.ready !== true || !payload?.handover?.destination_readiness_signature_present || !payload?.handover?.bot_ack_at} onClick={() => { if (window.confirm('Commit this provider handover now? The selected provider and revision will change atomically. Automatic trading remains disabled.')) void action('Commit provider authority handover','/api/admin/provider-control/handover/commit','POST',{handover_id:payload.handover.id,expected_revision:payload.handover.expected_revision}); }}>Commit provider switch</button>
            </div>
            <Info label="READINESS RESULT" value={payload?.handover?.destination_readiness?.ready ? 'READY — signed destination attestation recorded' : payload?.handover?.destination_readiness ? `BLOCKED — ${(payload.handover.destination_readiness.blockers || []).join(', ')}` : 'Not yet probed'}/>
            <Info label="PROVIDER AUTHORITY" value={payload?.handover?.state === 'COMPLETED' ? `Committed — ${payload?.handover?.to_provider || 'destination'} is authoritative at revision ${payload?.handover?.committed_revision || '—'}. Execution remains disabled.` : 'Unchanged — the currently selected provider remains authoritative until the atomic commit succeeds.'}/>
          </div>}
          <h4>Client account mapping</h4>
          <Info label="ACCOUNT MODEL" value="One central MetaApi master token with a distinct MetaApi account ID for each customer MT5 account."/>
          <Info label="PROVISIONING STATES" value={adminText(payload?.client_account_mapping?.provisioning_states || {})}/>
          <Info label="ACTIVE WAVE AUTHORITY" value={payload?.shared_authority?.available ? `WEB${payload.shared_authority.active_wave} / epoch ${payload.shared_authority.wave_epoch} / ${payload.shared_authority.wave_state}` : 'Unavailable; provider routing must remain blocked.'}/>
          <Info label="AUTHORITATIVE PROVIDER" value={payload?.shared_authority?.selected_provider === 'metaapi' ? 'MetaApi' : payload?.shared_authority?.selected_provider === 'connector' ? 'Windows Connector' : 'Unavailable'}/>
          <Info label="ACCOUNT OWNERSHIP" value={payload?.account_ownership_model || 'Not reported'}/>
          <Info label="OWNERSHIP CONFLICTS" value={adminText(payload?.client_account_mapping?.ownership_states || {})}/>
          <Info label="PROVISIONING API" value={payload?.metaapi?.provisioning_api_configured ? 'Central master token configured in Render' : 'Master token missing in Render'}/>
          <Info label="BROKER CREDENTIAL ENCRYPTION" value={payload?.metaapi?.credential_encryption_configured ? 'Fernet encryption key configured' : 'Encryption key missing; provisioning blocked'}/>
          <Info label="METAAPI ACCOUNT QUOTA" value={payload?.metaapi?.quota?.status === 'LIVE' ? (payload.metaapi.quota.regions || []).map((q: any) => `${q.region}: ${q.max_accounts} total accounts / ${q.accounts_usage_percent}% used; G2 deployed ${q.max_deployed_g2_accounts} / ${q.deployed_g2_usage_percent}% used`).join(' | ') || 'No regional quota data returned' : `Quota unavailable (${payload?.metaapi?.quota?.status || 'not queried'})`}/>
          <p className="muted small">MetaApi's documented default is 100 accounts per user. More than 1,000 customers requires MetaApi to approve sufficient account quota for your central account. The dashboard reports the actual quota; it does not assume an upgrade.</p>
          <h4>Latest customer MetaApi account provisioning</h4>
          <p className="muted small">The same platform-owned MetaApi token provisions individual customer MT5 accounts. Broker passwords are never displayed here or returned to the browser.</p>
          <AdminDataTable rows={(payload?.client_account_mapping?.recent_accounts || []).map((account: any) => ({
            customer: account.customer_email,
            mt5_login: account.mt5_login,
            broker_server: account.broker_server,
            metaapi_account_id: account.metaapi_account_id || 'Not assigned',
            provisioning: account.provisioning_state,
            metaapi_state: account.metaapi_state || '—',
            connection_status: account.connection_status || '—',
            terminal_health: account.health_status || 'UNKNOWN',
            terminal_sync: account.terminal_sync_status || 'NOT_SYNCED',
            snapshot_time: account.terminal_snapshot_at ? formatTime(new Date(account.terminal_snapshot_at * 1000).toISOString()) : 'No snapshot',
            last_error_code: account.health_error || account.last_error_code || '—',
          }))}/>
          <div className="subtle-card"><b>Terminal synchronization is on-demand and read-only.</b><p className="small muted">A refresh reads account information, open positions and pending orders only when MetaApi is the active, connected provider. These REST reads consume MetaApi API credits.</p></div>
          <div className="subtle-card"><b>Proportion 5 trade adapter is installed but gated.</b><p className="small muted">The server-side adapter translates the existing BOT canonical OPEN, MODIFY, CLOSE and PARTIAL_CLOSE intents to MetaApi's documented trade model. It enforces customer account ownership, active provider/wave authority, fresh synchronized terminal state, a per-account unresolved-trade fence and one-shot idempotency. Keep METAAPI_TRADE_EXECUTION_ENABLED=false until automatic BOT dispatch, broker reconciliation and safe provider handover pass their later acceptance tests.</p></div>
          <div className="subtle-card"><b>Proportion 7 broker reconciliation is installed.</b><p className="small muted">Fresh synchronized MetaApi snapshots are compared against exact order and position references returned by the trade journal. A matching broker reference is evidence of observation, not proof of a fill or completed lifecycle. Missing or partial evidence remains unresolved; ambiguous outcomes continue to block another trade.</p></div>
          <div className="subtle-card"><b>Provider switching remains locked.</b><p className="small muted">The adapter alone does not authorize a platform-wide provider switch. The Connector remains fenced by shared authority, and automatic BOT dispatch to MetaApi will be implemented in a later proportion.</p></div>
          {payload?.switching_note && <p className="muted small">{payload.switching_note}</p>}
        </div>}
        {section === 'customers' && <><div className="admin-panel"><h3>Customer directory</h3><AdminDataTable rows={rows}/></div><div className="admin-panel"><h3>Customer controls</h3><p>Enter the customer ID from the directory. Each operation is confirmed and audited by the backend.</p><input id="admin-customer-id" placeholder="Customer user ID"/><div className="admin-button-row">{[['ban','Ban'],['unban','Unban'],['suspend','Suspend'],['unsuspend','Unsuspend'],['block_web','Block WEB'],['unblock_web','Unblock WEB'],['suspend_bot','Suspend BOT'],['restore_bot','Restore BOT']].map(([op,label]) => <button className="btn outline" key={op} onClick={() => { const id=(document.getElementById('admin-customer-id') as HTMLInputElement)?.value.trim(); if (id) void changeCustomer(id,op); else setError('Enter a customer user ID first.'); }}>{label}</button>)}</div><button className="btn outline" onClick={() => { const id=(document.getElementById('admin-customer-id') as HTMLInputElement)?.value.trim(); if (id) void changeCustomer(id,'disable_account'); else setError('Enter a customer user ID first.'); }}>Disable account</button><button className="btn outline" onClick={() => { const id=(document.getElementById('admin-customer-id') as HTMLInputElement)?.value.trim(); if (id) void changeCustomer(id,'enable_account'); else setError('Enter a customer user ID first.'); }}>Enable account</button><button className="btn outline" onClick={() => { const id=(document.getElementById('admin-customer-id') as HTMLInputElement)?.value.trim(); if (id) void changeCustomer(id,'restore'); else setError('Enter a customer user ID first.'); }}>Restore all access</button><button className="btn danger" onClick={() => { const id=(document.getElementById('admin-customer-id') as HTMLInputElement)?.value.trim(); if (id) void action('Revoke customer sessions',`/api/admin/customers/${encodeURIComponent(id)}/sessions/revoke`,'POST',{}); else setError('Enter a customer user ID first.'); }}>Revoke customer sessions</button></div></>}
        {section === 'licences' && <div className="admin-panel"><h3>Licence entitlements and user access</h3><p>Existing licence codes are preserved. Access changes are per customer and licence, not global code deletion.</p><AdminDataTable rows={rows}/><div className="admin-control-form"><input id="admin-license-user" placeholder="Customer user ID"/><select id="admin-license-code"><option>BOSSMODE98</option><option>BOSSMODE99</option><option>BOSSMODE01D</option></select><button className="btn primary" onClick={async () => { const uid=(document.getElementById('admin-license-user') as HTMLInputElement).value.trim(); const code=(document.getElementById('admin-license-code') as HTMLSelectElement).value; if (!uid) return setError('Enter a customer user ID.'); await action('Allow licence access',`/api/admin/licence-users/${encodeURIComponent(uid)}/${code}/access`,'POST',{allowed:true}); }}>Allow user</button><button className="btn danger" onClick={async () => { const uid=(document.getElementById('admin-license-user') as HTMLInputElement).value.trim(); const code=(document.getElementById('admin-license-code') as HTMLSelectElement).value; if (!uid) return setError('Enter a customer user ID.'); await action('Restrict licence access',`/api/admin/licence-users/${encodeURIComponent(uid)}/${code}/access`,'POST',{allowed:false}); }}>Restrict user</button></div></div>}
        {section === 'computers' && <div className="admin-panel"><h3>Registered computers and connector workers</h3><p>Registration means Render has created a computer record. ACTIVE means a fresh authenticated heartbeat has arrived. MT5 READY and AVAILABLE are separate checks; a registered-but-inactive computer is never treated as a working connector.</p><div className="admin-kpi-grid">{[
          ['Registered computers', rows.length],
          ['Active connectors', rows.filter((w: any) => w.connector_status === 'ACTIVE' || (w.active && !w.revoked)).length],
          ['Registered but inactive', rows.filter((w: any) => w.connector_status === 'REGISTERED_INACTIVE' || (!w.active && w.last_seen == null && !w.revoked)).length],
          ['Offline connectors', rows.filter((w: any) => w.connector_status === 'OFFLINE' || (!w.active && w.last_seen != null && !w.revoked)).length],
          ['MT5 ready', rows.filter((w: any) => w.mt5_ready === true).length],
          ['Free account slots', rows.reduce((n: number, w: any) => n + Math.max(0, Number(w.eligible_account_slots || 0)), 0)],
        ].map(([label, value]) => <div className="admin-kpi" key={String(label)}><span>{label}</span><b>{value}</b></div>)}</div><p>Render chooses the computer for each new account using fresh heartbeat, MT5 readiness, free disk, available RAM, CPU load and current account utilization. Existing assignments remain in place until a safe handover is confirmed.</p><AdminDataTable rows={rows.map((w: any) => ({
          computer: w.hostname || 'Unknown computer',
          registration_status: w.registration_status || (w.revoked ? 'REVOKED' : 'REGISTERED'),
          connector_status: w.connector_status || (w.active ? 'ACTIVE' : w.last_seen == null ? 'REGISTERED_INACTIVE' : 'OFFLINE'),
          computer_capacity_state: w.computer_capacity_state || (w.active ? 'ONLINE' : w.last_seen == null ? 'REGISTERED_INACTIVE' : 'OFFLINE'),
          connector_stage: w.connector_stage || 'Not reported',
          connector_detail: w.connector_stage_detail || w.connector_last_error || 'No diagnostic detail reported',
          worker_id: w.id,
          installation_id: w.installation_id || 'Unavailable',
          registered_at: w.created_at ? new Date(w.created_at * 1000).toLocaleString() : 'Unavailable',
          last_successful_heartbeat: w.last_seen ? new Date(w.last_seen * 1000).toLocaleString() : 'Never received',
          heartbeat_age_seconds: w.last_heartbeat_age_seconds ?? 'Never received',
          heartbeat_latency_ms: w.last_heartbeat_latency_ms ?? 'Unavailable',
          assigned_accounts: w.assigned_account_count ?? w.active_leases ?? '—',
          effective_capacity: w.effective_capacity ?? 'Unavailable',
          eligible_account_slots: w.eligible_account_slots ?? 'Unavailable',
          available_account_slots: w.available_account_slots ?? 'Unavailable',
          free_disk_gb: w.available_disk_gb ?? 'Unavailable',
          total_disk_bytes: w.total_disk_bytes ?? 'Unavailable',
          available_ram_gb: w.available_ram_gb ?? 'Unavailable',
          total_ram_bytes: w.total_ram_bytes ?? 'Unavailable',
          cpu_percent: w.cpu_percent == null ? 'Unavailable' : `${w.cpu_percent}%`,
          cpu_cores: w.cpu_cores ?? 'Unavailable',
          mt5_ready: w.mt5_ready === true ? 'READY' : 'NOT READY',
          mt5_api_ready: w.mt5_api_ready === true ? 'READY' : 'NOT READY',
          terminal_count: w.mt5_terminal_count ?? 'Unavailable',
          operating_system: w.os || 'Unavailable',
          architecture: w.architecture || 'Unavailable',
          python_version: w.python || 'Unavailable',
          connector_uptime_seconds: w.connector_uptime_seconds ?? 'Unavailable',
          connector_version: w.version || 'Unknown',
          revoked: Boolean(w.revoked)
        }))} maxColumns={30}/><div className="admin-control-form"><input id="admin-worker-id" placeholder="Worker / installation ID"/><button className="btn outline" onClick={async () => { const id=(document.getElementById('admin-worker-id') as HTMLInputElement).value.trim(); if (!id) return setError('Enter a worker ID.'); try { setDetailPayload(await ownerAdminApi(`/api/admin/workers/${encodeURIComponent(id)}/logs?limit=500`)); } catch(e) { setError(getError(e)); } }}>Load connector logs</button><button className="btn danger" onClick={() => { const id=(document.getElementById('admin-worker-id') as HTMLInputElement).value.trim(); if (id) void action('Revoke connector installation',`/api/admin/workers/${encodeURIComponent(id)}/revoke`,'POST',{}); else setError('Enter a worker ID.'); }}>Revoke installation</button></div>{detailPayload && <><h3>Connector diagnostic log result</h3><pre className="admin-json">{JSON.stringify(detailPayload,null,2)}</pre></>}</div>}
        {section === 'wix-overview' && <>
          <div className="admin-panel"><h3>WIX fleet command overview</h3><p>Every WIX EA installation registers automatically when it first connects. New installations are allowed by default. You can remove access to any installation from this dashboard; no customer licence key or activation is required. Online means an authorization heartbeat was received within the 90-second lease window.</p>
            <div className="admin-kpi-grid">{[['Registered installations', overview.total_installations],['Online installations', overview.online_installations],['Offline installations', overview.offline_installations],['Blocked installations', overview.blocked_installations],['Online and unblocked', overview.online_unblocked_installations],['Reported open positions', overview.reported_open_positions],['Automatically registered', overview.automatically_registered_installations],['Currently allowed', overview.allowed_installations]].map(([label,value]) => <div className="admin-kpi" key={String(label)}><span>{String(label)}</span><b>{value === undefined ? '—' : adminText(value)}</b></div>)}</div>
          </div>
          <div className="admin-panel"><h3>Recent WIX owner actions</h3><AdminDataTable rows={payload?.recent_owner_actions || []}/><p className="muted small">Every access removal and restoration is recorded with owner identity, reason, target and timestamp.</p></div>
          <div className="admin-warning">Remote access control depends on the installed EA periodically calling the WIX authorization endpoint and obeying its response. If an EA is offline, the block remains stored and is enforced at its next authorization check. A disconnected binary cannot receive an immediate remote command.</div>
        </>}
        {section === 'wix-audit' && <div className="admin-panel"><h3>WIX-only append-only audit history</h3><p>These records are isolated from Gold Scalper AI audit history.</p><AdminDataTable rows={payload?.audit || []} maxColumns={12}/></div>}
        {section === 'wix' && (() => {
          const wixRows: any[] = Array.isArray(payload?.installations) ? payload.installations : Array.isArray(payload?.wix_installations) ? payload.wix_installations : Array.isArray(payload?.records) ? payload.records : rows;
          const filteredWixRows = wixRows.filter((item: any) => !wixSearch.trim() || [item?.computer_name,item?.customer_email,item?.customer_id,item?.mt5_login,item?.broker_server,item?.installation_id,item?.ea_version].some(value => String(value ?? '').toLowerCase().includes(wixSearch.trim().toLowerCase())));
          const blocked = (item: any) => item?.blocked === true || item?.is_blocked === true || String(item?.access_status || '').toUpperCase() === 'BLOCKED' || String(item?.status || '').toUpperCase() === 'BLOCKED';
          const changeWixAccess = async (item: any, shouldBlock: boolean) => {
            const id = String(item?.installation_id || item?.id || item?.wix_installation_id || '').trim();
            if (!id) { setError('This WIX record has no installation ID and cannot be controlled safely.'); return; }
            const verb = shouldBlock ? 'block' : 'unblock';
            const why = window.prompt(`Reason to ${shouldBlock ? 'remove access from' : 'restore access to'} this WIX installation (required for the owner audit):`, reason);
            if (why === null) return;
            if (why.trim().length < 4) { setError('Enter an audit reason of at least four characters.'); return; }
            if (!window.confirm(`${shouldBlock ? 'REMOVE ACCESS FROM' : 'RESTORE ACCESS TO'} this WIX installation? ${shouldBlock ? 'It will stop receiving permission to open new entries at its next server check.' : 'It will automatically be allowed to open new entries again.'} Existing positions must continue to be managed by the EA. Gold Scalper AI is not affected.`)) return;
            setBusy(true); setError(''); setSuccess(''); setPending('');
            try {
              await ownerAdminApi(`/api/admin/wix/installations/${encodeURIComponent(id)}/${verb}`, 'POST', { reason: why.trim(), scope: 'WIX_ONLY', preserve_existing_position_management: true });
              setReason(why.trim());
              await load('wix', true);
              setSuccess(shouldBlock ? `Access removed for WIX installation ${id}.` : `Access restored for WIX installation ${id}.`);
            } catch (e) { setError(getError(e)); }
            finally { setBusy(false); }
          };
          const saveWixSettings = async (item: any) => {
            const id = String(item?.installation_id || item?.id || item?.wix_installation_id || '').trim();
            if (!id) { setError('This WIX record has no installation ID.'); return; }
            const read = (suffix: string) => document.getElementById(`wix-${suffix}-${id}`) as HTMLInputElement | null;
            const numberValue = (suffix: string, fallback: number) => {
              const el = read(suffix); const value = Number(el?.value);
              return Number.isFinite(value) ? value : fallback;
            };
            const settings = {
              enable_trading: read('enable-trading')?.checked ?? true,
              enable_buy: read('enable-buy')?.checked ?? true,
              enable_sell: read('enable-sell')?.checked ?? true,
              max_positions: numberValue('max-positions', 18),
              cooldown_seconds: numberValue('cooldown', 3),
              add_position_move_usd: numberValue('add-move', 0.15),
              base_sl_usd: numberValue('base-sl', 2.0),
              base_tp_usd: numberValue('base-tp', 2.2),
            };
            if (settings.max_positions < 1 || settings.max_positions > 18 || settings.cooldown_seconds < 0 || settings.cooldown_seconds > 60 || settings.add_position_move_usd < 0.01 || settings.add_position_move_usd > 10 || settings.base_sl_usd < 1.5 || settings.base_sl_usd > 3 || settings.base_tp_usd < 1.8 || settings.base_tp_usd > 3.5) {
              setError('One or more remote settings are outside the allowed safe range.'); return;
            }
            if (!window.confirm(`Save remote settings for WIX installation ${id}? These settings affect future entries only. Existing positions continue to be managed.`)) return;
            setBusy(true); setError(''); setSuccess('');
            try {
              await ownerAdminApi(`/api/admin/wix/installations/${encodeURIComponent(id)}/settings`, 'PATCH', { settings });
              await load('wix', true);
              setSuccess(`Remote settings saved for WIX installation ${id}. They will apply at its next authorization heartbeat.`);
            } catch (e) { setError(getError(e)); }
            finally { setBusy(false); }
          };
          const onlineCount = wixRows.filter((item: any) => item?.online === true || item?.active === true || String(item?.connection_status || '').toUpperCase() === 'ONLINE').length;
          const blockedCount = wixRows.filter(blocked).length;
          const allowedCount = wixRows.length - blockedCount;
          return <div className="admin-panel">
            <div className="row-between"><div><h3>WIX customer & installation control</h3><p className="muted">Automatic keyless registration is enabled. Each compiled EA installation receives its own owner-controlled record. You can pause new entries, restore permission, and change supported remote settings per installation.</p></div><span className="admin-status-chip success">AUTO-ALLOW ON</span></div>
            <div className="admin-kpi-grid">{[['All installations', wixRows.length], ['Online now', onlineCount], ['Allowed', allowedCount], ['Access removed', blockedCount], ['Offline', wixRows.filter((item: any) => item?.online === false || String(item?.connection_status || '').toUpperCase() === 'OFFLINE').length]].map(([label,value]) => <div className="admin-kpi" key={String(label)}><span>{String(label)}</span><b>{adminText(value)}</b></div>)}</div>
            <div className="admin-warning">REMOVE ACCESS only prevents NEW WIX entries. It must not close existing trades or stop the EA's existing-position management. A disconnected computer receives the change when it next contacts the server.</div>
            <div className="admin-action-grid"><input value={wixSearch} onChange={e => setWixSearch(e.target.value)} placeholder="Search customer, computer, MT5 login, broker, installation ID or EA version"/><button className="btn outline" onClick={() => setWixSearch('')}>Clear search</button><button className="btn outline" disabled={busy} onClick={() => void load('wix')}>↻ Refresh installations</button></div>
            {filteredWixRows.length === 0 ? <div className="admin-empty">No WIX installations have registered yet. A customer installation will appear automatically after the EA connects to your WEB authorization endpoint. No licence key is required.</div> : <div className="stack">{filteredWixRows.map((item: any, index: number) => {
              const id = String(item?.installation_id || item?.id || item?.wix_installation_id || `wix-${index}`);
              const isBlocked = blocked(item);
              const isOnline = item?.online === true || item?.active === true || String(item?.connection_status || '').toUpperCase() === 'ONLINE';
              const customer = item?.customer_name || item?.customer_email || (item?.mt5_login ? `MT5 ${item.mt5_login}` : 'Customer identity not reported');
              return <div className="subtle-card stack" key={id}>
                <div className="row-between"><div><b>{item?.computer_name || 'WIX EA installation'}</b><p className="muted small" style={{margin:'4px 0 0'}}>{customer}</p><p className="muted small" style={{margin:'3px 0 0'}}>Installation: {id}</p></div><span className={`admin-status-chip ${isBlocked ? 'failed' : isOnline ? 'success' : 'pending'}`}>{isBlocked ? 'ACCESS REMOVED' : isOnline ? 'ALLOWED · ONLINE' : 'ALLOWED · OFFLINE'}</span></div>
                <div className="admin-kpi-grid">{[['MT5 login', item?.mt5_login || item?.login], ['Broker server', item?.broker_server || item?.server], ['Broker company', item?.broker_company], ['Operating system', item?.operating_system], ['Terminal fingerprint', item?.terminal_fingerprint_short || item?.terminal_fingerprint], ['Terminal path', item?.terminal_path], ['EA version', item?.ea_version || item?.version], ['Last heartbeat', item?.last_heartbeat || item?.last_seen], ['Heartbeat age (seconds)', item?.heartbeat_age_seconds], ['Last authorization', item?.last_auth_at], ['Authorization result', item?.last_auth_reason], ['New entries allowed', item?.entries_allowed], ['Open positions (reported)', item?.open_positions_count ?? item?.positions_count], ['Magic number', item?.magic_number], ['Symbol', item?.symbol], ['Block reason', item?.block_reason]].map(([label,value]) => <div className="admin-kpi" key={String(label)}><span>{String(label)}</span><b>{adminText(value)}</b></div>)}</div>
                <p className="muted small">This is an installation-level WIX control. Removing access does not affect other computers, Gold Scalper AI, or existing-position management.</p>
                <div className="admin-button-row"><button className={isBlocked ? 'btn primary' : 'btn danger'} disabled={busy || !item?.installation_id && !item?.id && !item?.wix_installation_id} onClick={() => void changeWixAccess(item, !isBlocked)}>{isBlocked ? 'Allow new trades' : 'Pause new trades'}</button></div>
                <details style={{marginTop:12}}>
                  <summary style={{cursor:'pointer',fontWeight:700}}>Remote EA settings · version {item?.settings_version || 1}</summary>
                  <p className="muted small">These controls are per installation. They change future entries only; the position manager remains active for existing trades.</p>
                  <div className="admin-control-form">
                    <label><input id={`wix-enable-trading-${id}`} type="checkbox" defaultChecked={item?.remote_settings?.enable_trading !== false}/> Enable new trading</label>
                    <label><input id={`wix-enable-buy-${id}`} type="checkbox" defaultChecked={item?.remote_settings?.enable_buy !== false}/> Allow BUY entries</label>
                    <label><input id={`wix-enable-sell-${id}`} type="checkbox" defaultChecked={item?.remote_settings?.enable_sell !== false}/> Allow SELL entries</label>
                    <label>Maximum positions <input id={`wix-max-positions-${id}`} type="number" min="1" max="18" step="1" defaultValue={item?.remote_settings?.max_positions ?? 18}/></label>
                    <label>Cooldown seconds <input id={`wix-cooldown-${id}`} type="number" min="0" max="60" step="0.1" defaultValue={item?.remote_settings?.cooldown_seconds ?? 3}/></label>
                    <label>Add-position move (USD) <input id={`wix-add-move-${id}`} type="number" min="0.01" max="10" step="0.01" defaultValue={item?.remote_settings?.add_position_move_usd ?? 0.15}/></label>
                    <label>Base stop loss (USD) <input id={`wix-base-sl-${id}`} type="number" min="1.5" max="3" step="0.05" defaultValue={item?.remote_settings?.base_sl_usd ?? 2}/></label>
                    <label>Base take profit (USD) <input id={`wix-base-tp-${id}`} type="number" min="1.8" max="3.5" step="0.05" defaultValue={item?.remote_settings?.base_tp_usd ?? 2.2}/></label>
                  </div>
                  <button className="btn primary" style={{marginTop:12}} disabled={busy} onClick={() => void saveWixSettings(item)}>Save remote settings</button>
                </details>
              </div>;
            })}</div>}
            <p className="muted small">Showing {filteredWixRows.length} of {wixRows.length} installations. The dashboard refreshes every 15 seconds. Customer names, computer details and open-position counts appear only when reported by the EA.</p>
          </div>;
        })()}
        {section === 'accounts' && <div className="admin-panel"><h3>MT5 account inventory</h3><AdminDataTable rows={rows}/><div className="admin-control-form"><input id="admin-account-id" placeholder="MT5 account ID"/><select id="admin-account-command"><option>START</option><option>STOP</option><option>CLOSE_ALL</option><option>EMERGENCY_STOP</option><option>RESET</option></select><button className="btn primary" onClick={() => { const id=(document.getElementById('admin-account-id') as HTMLInputElement).value.trim(); const command=(document.getElementById('admin-account-command') as HTMLSelectElement).value; if (!id) return setError('Enter an MT5 account ID.'); void action(`Send ${command} command`, `/api/admin/accounts/${encodeURIComponent(id)}/commands`, 'POST', { type: command, idempotency_key: `owner-${Date.now()}-${Math.random().toString(36).slice(2,10)}` }); }}>Send command</button></div><button className="btn outline" onClick={() => { const id=(document.getElementById('admin-account-id') as HTMLInputElement).value.trim(); if (!id) return setError('Enter an MT5 account ID.'); void action('Release stopped account worker lease',`/api/admin/accounts/${encodeURIComponent(id)}/release-lease`,'POST',{force_after_worker_stopped:false}); }}>Release worker lease (only if safely stopped and flat)</button><p className="admin-warning">A command is only shown as successful when the BOT service accepts it. Execution and broker state must still be verified from telemetry. CLOSE ALL and EMERGENCY STOP are consequential operations.</p></div>}
        {section === 'companies' && <><div className="admin-panel"><h3>Company directory</h3><AdminDataTable rows={rows}/><p>Company membership is managed using the existing company APIs. A customer can only belong to one company under the current database constraint.</p><div className="admin-control-form"><input id="admin-company-edit-id" placeholder="Company ID"/><button className="btn outline" onClick={() => { const id=(document.getElementById('admin-company-edit-id') as HTMLInputElement).value.trim(); if (!id) return setError('Enter a company ID.'); void action('Activate company',`/api/admin/companies/${encodeURIComponent(id)}`,'PATCH',{is_active:true}); }}>Activate company</button><button className="btn danger" onClick={() => { const id=(document.getElementById('admin-company-edit-id') as HTMLInputElement).value.trim(); if (!id) return setError('Enter a company ID.'); void action('Deactivate company',`/api/admin/companies/${encodeURIComponent(id)}`,'PATCH',{is_active:false}); }}>Deactivate company</button></div></div><div className="admin-panel"><h3>Company membership controls</h3><div className="admin-control-form"><input id="admin-company-id" placeholder="Company ID"/><input id="admin-company-user-id" placeholder="Customer user ID"/><button className="btn primary" onClick={() => { const cid=(document.getElementById('admin-company-id') as HTMLInputElement).value.trim(); const uid=(document.getElementById('admin-company-user-id') as HTMLInputElement).value.trim(); if (!cid || !uid) return setError('Enter both company ID and customer user ID.'); void action('Assign customer to company',`/api/admin/companies/${encodeURIComponent(cid)}/members`,'POST',{user_id:uid}); }}>Assign customer</button><button className="btn danger" onClick={() => { const cid=(document.getElementById('admin-company-id') as HTMLInputElement).value.trim(); const uid=(document.getElementById('admin-company-user-id') as HTMLInputElement).value.trim(); if (!cid || !uid) return setError('Enter both company ID and customer user ID.'); void action('Remove customer from company',`/api/admin/companies/${encodeURIComponent(cid)}/members/${encodeURIComponent(uid)}`,'DELETE'); }}>Remove customer</button></div></div></>}
        {section === 'security' && <div className="admin-panel"><h3>Security status and restricted customers</h3><AdminDataTable rows={rows}/><p className={payload?.mfa_enabled === true ? "admin-status-success" : "admin-warning"}>Owner authenticator MFA: {payload?.mfa_enabled === true ? "ENABLED" : payload?.mfa_enabled === false ? "SETUP REQUIRED" : "STATUS UNAVAILABLE"}. {payload?.mfa_status || "The backend did not return an MFA status."}</p></div>}
        {section === 'activity' && <div className="admin-panel"><h3>Recent platform activity</h3><AdminDataTable rows={rows}/></div>}
        {section === 'analytics' && <div className="admin-panel"><h3>Platform analytics</h3><AdminDataTable rows={rows}/><pre className="admin-json">{JSON.stringify(payload,null,2)}</pre></div>}
        {section === 'audit' && <div className="admin-panel"><h3>Append-only administrative audit history</h3><AdminDataTable rows={rows}/></div>}
        {section === 'notifications' && <><div className="admin-panel"><h3>Customer notification eligibility</h3><AdminDataTable rows={payload?.users || []}/><div className="admin-control-form"><input id="admin-notification-user" placeholder="Customer user ID"/><button className="btn primary" onClick={async () => { const id=(document.getElementById('admin-notification-user') as HTMLInputElement).value.trim(); if (!id) return setError('Enter a customer user ID.'); await action('Enable WhatsApp notification eligibility',`/api/admin/whatsapp/users/${encodeURIComponent(id)}/eligibility`,'PATCH',{eligible:true}); }}>Enable eligibility</button><button className="btn danger" onClick={async () => { const id=(document.getElementById('admin-notification-user') as HTMLInputElement).value.trim(); if (!id) return setError('Enter a customer user ID.'); await action('Disable WhatsApp notification eligibility',`/api/admin/whatsapp/users/${encodeURIComponent(id)}/eligibility`,'PATCH',{eligible:false}); }}>Disable eligibility</button></div></div><div className="admin-panel"><h3>Notification delivery history</h3><AdminDataTable rows={payload?.notifications || []}/></div></>}
        {section === 'health' && <div className="admin-panel"><h3>Service readiness</h3><pre className="admin-json">{JSON.stringify(payload,null,2)}</pre></div>}
        {section === 'configuration' && <div className="admin-panel"><h3>Safe configuration diagnostics</h3><p>Only configuration presence is shown. Secret values are never exposed.</p><pre className="admin-json">{JSON.stringify(payload,null,2)}</pre></div>}
        {section === 'search' && <><div className="admin-panel"><h3>Matching customers</h3><AdminDataTable rows={payload?.customers || []}/></div><div className="admin-panel"><h3>Matching audit records</h3><AdminDataTable rows={payload?.audit || []}/></div></>}
      </div>
    </main>
  </div>;
}

export default function App() {
    const [authenticated, setAuthenticated] = useState(false);
    const [checking, setChecking] = useState(true);
    const [page, setPage] = useState<Page>('activation');
    const [accounts, setAccounts] = useState<Account[]>([]);
    const [selectedId, setSelectedId] = useState<string | number | null>(null);
    const [entitlement, setEntitlement] = useState<Entitlement | null>(null);
    const [connectors, setConnectors] = useState<Connector[]>([]);
    const [connectorLogHistory, setConnectorLogHistory] = useState<Record<string, { logs: Array<{ source: string; content: string; event_ts: number; received_at: number }>; before: number | null; beforeId: string | null; loaded: boolean; loading: boolean }>>({});
    const [connectorsOpen, setConnectorsOpen] = useState(false);
    const [adminUserSettingsOpen, setAdminUserSettingsOpen] = useState(false);
    const [ownerAdminAuthorized, setOwnerAdminAuthorized] = useState(false);
    const [adminLicenceUsers, setAdminLicenceUsers] = useState<AdminLicenceUser[] | null>(null);
    const [licenceUsersOpen, setLicenceUsersOpen] = useState(false);
    const [expandedLicenceCode, setExpandedLicenceCode] = useState<string | null>(null);
    const [clockNow, setClockNow] = useState(Date.now());
    const activationAttemptRef = useRef<{ code: string; id: string } | null>(null);
    const [licenseUnlocked, setLicenseUnlocked] = useState(false);
    const [licenceStatusUnavailable, setLicenceStatusUnavailable] = useState(false);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [noticeOk, setNoticeOk] = useState(false);
    const [busyAction, setBusyAction] = useState('');
    const [deleteAccountId, setDeleteAccountId] = useState<string | number | null>(null);
    const accountHoldTimerRef = useRef<number | null>(null);
    const accountLongPressRef = useRef(false);
    useEffect(() => () => { if (accountHoldTimerRef.current !== null) window.clearTimeout(accountHoldTimerRef.current); }, []);
    // State updates render asynchronously. This synchronous lock closes the
    // same-tick double-tap window before React can disable the button.
    const busyActionLockRef = useRef(false);
    const [authNotice, setAuthNotice] = useState('');
    const [license, setLicense] = useState('');
    const [showCreate, setShowCreate] = useState(false);
    const [newToken, setNewToken] = useState('');
    const [accountMode, setAccountMode] = useState<'demo' | 'live'>('demo');
    const [liveRiskAcknowledged, setLiveRiskAcknowledged] = useState(false);
    const [credentials, setCredentials] = useState<Credentials>(DEFAULT_CREDENTIALS);
    const loadPromiseRef = useRef<Promise<boolean> | null>(null);
    const routeCheckPendingRef = useRef(false);
    const lastLoadErrorRef = useRef('');
    const initialRoutePendingRef = useRef(false);
    // Preserve the exact last screen for short absences. Only absences of
    // ten minutes or longer trigger the existing account/licence re-entry rule.
    const UI_RESUME_KEY = 'gold_mobile_ea_ui_resume_v1';
    const UI_RESUME_LIMIT_MS = 10 * 60 * 1000;
    type UiResumeSnapshot = { page: Page; selectedId: string | number | null; licenseUnlocked: boolean; awayAt: number };
    const resumeCandidateRef = useRef<UiResumeSnapshot | null | undefined>(undefined);
    if (resumeCandidateRef.current === undefined) {
        resumeCandidateRef.current = null;
        try {
            const raw = window.localStorage.getItem(UI_RESUME_KEY);
            if (raw) {
                const parsed = JSON.parse(raw) as Partial<UiResumeSnapshot>;
                const age = Date.now() - Number(parsed.awayAt);
                const validPage = ['activation', 'home', 'settings', 'admin'].includes(String(parsed.page));
                if (validPage && Number.isFinite(age) && age >= 0 && age < UI_RESUME_LIMIT_MS) {
                    resumeCandidateRef.current = {
                        page: parsed.page as Page,
                        selectedId: parsed.selectedId ?? null,
                        licenseUnlocked: parsed.licenseUnlocked === true,
                        awayAt: Number(parsed.awayAt),
                    };
                } else {
                    window.localStorage.removeItem(UI_RESUME_KEY);
                }
            }
        } catch {
            resumeCandidateRef.current = null;
        }
    }
    const awayAtRef = useRef<number | null>(null);
    const currentUiRef = useRef<{ page: Page; selectedId: string | number | null; licenseUnlocked: boolean }>({ page, selectedId, licenseUnlocked });
    currentUiRef.current = { page, selectedId, licenseUnlocked };
    const selected = useMemo(() => accounts.find(a => String(a.id) === String(selectedId)) || accounts[0] || null, [accounts, selectedId]);
    const hasEntitlement = Boolean(entitlement?.active && licenseUnlocked);
    const isTrialLicence = String(entitlement?.code || '').toUpperCase() === 'BOSSMODE01D';
    const secondsUntil = (value?: string | null) => value ? Math.max(0, Math.ceil((new Date(value).getTime() - clockNow) / 1000)) : 0;
    const countdown = (seconds: number) => `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m ${seconds % 60}s`;
    const activeConnectorCount = (connectors || []).filter(c => c.active && !c.revoked).length;
    const licenceGroups = useMemo(() => LICENCE_CODES.map(code => {
        const rows = (adminLicenceUsers || []).filter(row => row.code === code);
        const byUser = new Map<string, AdminLicenceUser>();
        rows.forEach(row => {
            const prior = byUser.get(row.user_id);
            if (!prior || Number(row.activated_at || 0) > Number(prior.activated_at || 0)) byUser.set(row.user_id, row);
        });
        const users = Array.from(byUser.values()).map(row => ({ ...row, active: rows.some(x => x.user_id === row.user_id && x.active) }));
        return { code, users, activeCount: users.filter(user => user.active).length };
    }), [adminLicenceUsers]);
    const activeLicenceUserCount = licenceGroups.reduce((total, group) => total + group.activeCount, 0);
    const say = useCallback((text: string, ok = false) => { setNotice(text); setNoticeOk(ok); }, []);
    const routeFromAccounts = useCallback((
        rows: Account[],
        status?: Entitlement | null,
        statusUnavailable = false,
        entryCheck = false
    ) => {
        // The number of saved accounts is unrestricted. A single account with
        // fresh, server-confirmed RUNNING telemetry is enough to reopen the
        // dashboard on a return to the web app.
        const runningAccount = rows.find(isAccountRunning);

        // Keep the established licence entitlement/activation flow intact.
        // A temporary status-service outage is not proof that a licence ended.
        const previouslyConfirmedActive =
            statusUnavailable && entitlement?.active === true && licenseUnlocked;
        const activeEntitlement = status?.active === true || previouslyConfirmedActive;

        if (runningAccount && activeEntitlement) {
            setSelectedId(runningAccount.id);
            setLicenseUnlocked(true);
            setPage('home');
            return;
        }

        // On a fresh visit or return check, no running account means the
        // licence gateway must be shown again, even when the server still
        // reports the previously activated licence as active. This only locks
        // this visit's UI; it does not revoke or deactivate the server licence.
        if (entryCheck)
            setLicenseUnlocked(false);

        setSelectedId(rows[0]?.id ?? null);
        setPage('activation');
    }, [entitlement, licenseUnlocked]);
    const loadData = useCallback((routeCheck = false): Promise<boolean> => {
        if (!authenticated)
            return Promise.resolve(false);
        // All callers share one in-flight refresh. A manual tap during the
        // 15-second background poll joins that request instead of racing it or
        // displaying a false 'previous refresh still running' error.
        if (routeCheck)
            routeCheckPendingRef.current = true;
        if (loadPromiseRef.current)
            return loadPromiseRef.current;

        const request = (async (): Promise<boolean> => {
            setLoading(true);
            setError('');
            lastLoadErrorRef.current = '';
            try {
                const [accountResult, licenceResult] = await Promise.allSettled([api<any>('/api/accounts'), api<Entitlement>('/api/licences/status')]);
                if (accountResult.status === 'rejected')
                    throw accountResult.reason;
                const payload = accountResult.value;
                const rows: Account[] = (Array.isArray(payload?.accounts) ? payload.accounts : []).filter((a: Account) => a && !a.is_deleted && a.id !== undefined);
                setAccounts(rows);
                setSelectedId(current => current !== null && rows.some(a => String(a.id) === String(current)) ? current : rows[0]?.id ?? null);
                const shouldRouteCheck = initialRoutePendingRef.current || routeCheckPendingRef.current;
                if (licenceResult.status === 'rejected') {
                    // A failed status lookup is not proof of expiry/revocation. Preserve
                    // the last confirmed entitlement and show a service warning instead.
                    setLicenceStatusUnavailable(true);
                    setError(`Account information loaded, but license service is temporarily unavailable: ${getError(licenceResult.reason)}`);
                    if (shouldRouteCheck) {
                        initialRoutePendingRef.current = false;
                        routeCheckPendingRef.current = false;
                        routeFromAccounts(rows, entitlement, true, true);
                    }
                    // The account list did refresh successfully. Keep the licence
                    // service warning visible, but do not label the whole refresh
                    // as failed solely because the secondary status endpoint failed.
                    return true;
                }
                const status = licenceResult.value;
                setLicenceStatusUnavailable(false);
                setEntitlement(status);
                // An active server entitlement alone must NOT unlock this visit.
                // A returning user passes automatically only when a saved account
                // has fresh, server-confirmed RUNNING telemetry. Manual activation
                // remains the other way to unlock the current visit.
                if (status?.active !== true)
                    setLicenseUnlocked(false);
                if (shouldRouteCheck) {
                    initialRoutePendingRef.current = false;
                    routeCheckPendingRef.current = false;
                    routeFromAccounts(rows, status, false, true);
                }
                return true;
            }
            catch (e) {
                const message = getError(e);
                lastLoadErrorRef.current = message;
                setError(message);
                return false;
            }
            finally {
                setLoading(false);
                loadPromiseRef.current = null;
            }
        })();
        loadPromiseRef.current = request;
        return request;
    }, [authenticated, entitlement, routeFromAccounts]);
    useEffect(() => {
        let alive = true;
        (async () => {
            try {
                const valid = await restoreSession();
                if (alive) {
                    if (valid) {
                        const resume = resumeCandidateRef.current;
                        const resumeAge = resume ? Date.now() - resume.awayAt : Number.POSITIVE_INFINITY;
                        if (resume && resumeAge >= 0 && resumeAge < UI_RESUME_LIMIT_MS) {
                            // Short absence: restore the previous screen exactly;
                            // do not run the ten-minute licence-gateway decision.
                            initialRoutePendingRef.current = false;
                            setPage(resume.page);
                            setSelectedId(resume.selectedId);
                            setLicenseUnlocked(resume.licenseUnlocked);
                        } else {
                            initialRoutePendingRef.current = true;
                        }
                        resumeCandidateRef.current = null;
                        try { window.localStorage.removeItem(UI_RESUME_KEY); } catch { /* storage may be unavailable */ }
                    } else {
                        resumeCandidateRef.current = null;
                        try { window.localStorage.removeItem(UI_RESUME_KEY); } catch { /* storage may be unavailable */ }
                    }
                    setAuthenticated(valid);
                }
            }
            catch {
                if (alive)
                    setAuthenticated(false);
            }
            finally {
                if (alive)
                    setChecking(false);
            }
        })();
        return () => { alive = false; };
    }, []);
    useEffect(() => { if (authenticated)
        void loadData(); }, [authenticated, loadData]);
    useEffect(() => {
        const timer = window.setInterval(() => setClockNow(Date.now()), 1000);
        return () => window.clearInterval(timer);
    }, []);
    const loadConnectorLogHistory = useCallback(async (workerId: string) => {
        const current = connectorLogHistory[workerId];
        if (current?.loading || (current?.loaded && current.before == null)) return;
        setConnectorLogHistory(prev => ({ ...prev, [workerId]: { logs: prev[workerId]?.logs || [], before: prev[workerId]?.before ?? null, beforeId: prev[workerId]?.beforeId ?? null, loaded: prev[workerId]?.loaded || false, loading: true } }));
        try {
            const before = current?.loaded && current.before != null ? `&before=${encodeURIComponent(String(current.before))}&before_id=${encodeURIComponent(String(current.beforeId || ''))}` : '';
            const result = await api<any>(`/api/admin/workers/${encodeURIComponent(workerId)}/logs?limit=500${before}`);
            const rows = Array.isArray(result?.logs) ? result.logs : [];
            setConnectorLogHistory(prev => {
                const prior = prev[workerId];
                return { ...prev, [workerId]: { logs: prior?.loaded ? [...rows, ...(prior.logs || [])] : rows, before: result?.next_before ?? null, beforeId: result?.next_before_id ?? null, loaded: true, loading: false } };
            });
        } catch (e) {
            setConnectorLogHistory(prev => ({ ...prev, [workerId]: { logs: prev[workerId]?.logs || [], before: prev[workerId]?.before ?? null, beforeId: prev[workerId]?.beforeId ?? null, loaded: prev[workerId]?.loaded || false, loading: false } }));
            setNotice(getError(e)); setNoticeOk(false);
        }
    }, [connectorLogHistory]);
    const loadConnectors = useCallback(async () => {
        if (!authenticated) return;
        try {
            const [connectorResult, licenceResult] = await Promise.all([
                api<any>('/api/admin/connectors'), api<any>('/api/admin/entitlements')
            ]);
            setConnectors(Array.isArray(connectorResult?.connectors) ? connectorResult.connectors : []);
            setAdminLicenceUsers(Array.isArray(licenceResult?.entitlements) ? licenceResult.entitlements : []);
        } catch {
            // 403 means this authenticated user is not an administrator. Do not
            // expose an admin control or trust a client-side email comparison.
            setConnectors([]);
            setAdminLicenceUsers(null);
        }
    }, [authenticated]);
    useEffect(() => { if (authenticated && ownerAdminAuthorized) void loadConnectors(); }, [authenticated, ownerAdminAuthorized, loadConnectors]);
    useEffect(() => { let live = true; if (!authenticated) { setOwnerAdminAuthorized(false); return; } api<any>('/api/admin/owner/session').then(() => { if (live) { setOwnerAdminAuthorized(true); if (window.location.pathname === '/admin') setPage('admin'); } }).catch(() => { if (live) setOwnerAdminAuthorized(false); }); return () => { live = false; }; }, [authenticated]);
    useEffect(() => {
        if (!authenticated)
            return;
        const interval = window.setInterval(() => { void loadData(); if (ownerAdminAuthorized) void loadConnectors(); }, 15000);
        return () => window.clearInterval(interval);
    }, [authenticated, ownerAdminAuthorized, loadData, loadConnectors]);
    // A short absence (under ten minutes) restores the exact last screen.
    // At ten minutes or longer, run the established account-based gateway
    // decision: any running account opens the dashboard; none opens activation.
    // This never clears authentication or changes the server-side licence.
    const wasAwayRef = useRef(false);
    const returnCheckTimerRef = useRef<number | null>(null);
    useEffect(() => {
        if (!authenticated)
            return;
        const persistLastScreen = (awayAt: number) => {
            const snapshot = currentUiRef.current;
            const record: UiResumeSnapshot = {
                page: snapshot.page,
                selectedId: snapshot.selectedId,
                licenseUnlocked: snapshot.licenseUnlocked,
                awayAt,
            };
            try { window.localStorage.setItem(UI_RESUME_KEY, JSON.stringify(record)); } catch { /* storage may be unavailable */ }
        };
        const markAway = () => {
            if (wasAwayRef.current)
                return;
            wasAwayRef.current = true;
            awayAtRef.current = Date.now();
            persistLastScreen(awayAtRef.current);
        };
        const reconcileOnReturn = () => {
            if (!wasAwayRef.current)
                return;
            wasAwayRef.current = false;
            const awayAt = awayAtRef.current ?? Date.now();
            const awayDuration = Math.max(0, Date.now() - awayAt);
            awayAtRef.current = null;
            if (returnCheckTimerRef.current !== null)
                window.clearTimeout(returnCheckTimerRef.current);
            if (awayDuration >= UI_RESUME_LIMIT_MS) {
                initialRoutePendingRef.current = true;
                returnCheckTimerRef.current = window.setTimeout(() => {
                    returnCheckTimerRef.current = null;
                    // The existing route check applies only after ten minutes away.
                    void loadData();
                }, 250);
            } else {
                // Keep the current page and selection for brief app switches.
                // Refresh account data without changing the current route.
                try { window.localStorage.removeItem(UI_RESUME_KEY); } catch { /* storage may be unavailable */ }
                returnCheckTimerRef.current = window.setTimeout(() => {
                    returnCheckTimerRef.current = null;
                    void loadData(false);
                }, 250);
            }
        };
        const onVisibilityChange = () => {
            if (document.visibilityState === 'hidden')
                markAway();
            else
                reconcileOnReturn();
        };
        window.addEventListener('pagehide', markAway);
        window.addEventListener('pageshow', reconcileOnReturn);
        window.addEventListener('focus', reconcileOnReturn);
        document.addEventListener('visibilitychange', onVisibilityChange);
        return () => {
            window.removeEventListener('pagehide', markAway);
            window.removeEventListener('pageshow', reconcileOnReturn);
            window.removeEventListener('focus', reconcileOnReturn);
            document.removeEventListener('visibilitychange', onVisibilityChange);
            if (returnCheckTimerRef.current !== null)
                window.clearTimeout(returnCheckTimerRef.current);
            returnCheckTimerRef.current = null;
        };
    }, [authenticated, loadData]);
    useEffect(() => {
        if (!selected) {
            setCredentials(DEFAULT_CREDENTIALS);
            setAccountMode('demo');
            setLiveRiskAcknowledged(false);
            return;
        }
        setCredentials(current => ({ ...current, label: selected.label || 'My MT5 Account', login: String(selected.login || ''), server: selected.server || '', broker: selected.broker || 'Exness', symbol: selected.symbol || 'XAUUSD', password: '' }));
        if (!showCreate) {
            setAccountMode(selected.mode || 'demo');
            setLiveRiskAcknowledged(selected.live_risk_acknowledged === true);
        }
    }, [selected, showCreate]);
    const setLicenceUserAccess = (userId: string, code: string, allowed: boolean) => run(`licence-user-${userId}-${code}`, async () => {
        await api(`/api/admin/licence-users/${encodeURIComponent(userId)}/${encodeURIComponent(code)}/access`, 'POST', { allowed });
        await loadConnectors();
        say(`${code} ${allowed ? 'access allowed' : 'restricted'} for ${userId}.`, true);
    });
    const run = async (key: string, action: () => Promise<void>) => {
        // Check and set the ref synchronously: rapid taps can arrive before
        // the busyAction state update has caused a React re-render.
        if (busyActionLockRef.current)
            return;
        busyActionLockRef.current = true;
        setBusyAction(key);
        setNotice('');
        setError('');
        try {
            await action();
        }
        catch (e) {
            say(getError(e));
        }
        finally {
            setBusyAction('');
            busyActionLockRef.current = false;
        }
    };
    const deleteSavedAccount = (account: Account) => run(`delete-account-${account.id}`, async () => {
        const removal = await api<{ removed?: boolean; reconciliation_pending?: boolean; message?: string }>(
            `/api/accounts/${encodeURIComponent(String(account.id))}`, 'DELETE'
        );
        if (removal?.removed !== true)
            throw new Error(removal?.message || 'The server did not confirm account removal.');
        setDeleteAccountId(null);
        // The DELETE response is authoritative. Remove the item locally now;
        // the normal 15-second poll will reconcile the full list afterward.
        const rows = accounts.filter(a => String(a.id) !== String(account.id));
        setAccounts(rows);
        if (String(selectedId) === String(account.id)) {
            setSelectedId(rows[0]?.id ?? null);
            if (rows.length === 0) {
                setPage('activation');
                setLicenseUnlocked(false);
            }
        }
        if (removal.reconciliation_pending) {
            say(`Saved account ${account.label || account.login} was removed from your list. The connector will continue safe position management and broker reconciliation in the background; its MT5 identity remains reserved until a fresh flat snapshot is confirmed.`, true);
        } else {
            say(`Saved account ${account.label || account.login} deleted.`, true);
        }
    });
    const clearAccountHold = () => {
        if (accountHoldTimerRef.current !== null) window.clearTimeout(accountHoldTimerRef.current);
        accountHoldTimerRef.current = null;
    };
    const beginAccountHold = (id: string | number) => {
        clearAccountHold();
        accountLongPressRef.current = false;
        accountHoldTimerRef.current = window.setTimeout(() => {
            accountLongPressRef.current = true;
            setDeleteAccountId(id);
        }, 1000);
    };
    const finishAccountHold = () => clearAccountHold();
    const activateLicense = () => run('license', async () => {
        const code = license.trim().toUpperCase();
        if (!code)
            throw new Error('Enter your license key.');
        // Keep one stable key until success. The WEB bridge and BOT share this
        // idempotency key across their own service failover/retry attempts.
        if (!activationAttemptRef.current || activationAttemptRef.current.code !== code) {
            const id = (typeof crypto !== 'undefined' && crypto.randomUUID)
                ? crypto.randomUUID().replace(/-/g, '') : `${Date.now()}_${Math.random().toString(36).slice(2, 18)}`;
            activationAttemptRef.current = { code, id };
        }
        const activationId = activationAttemptRef.current.id;
        const result = await api<any>('/api/licences/activate', 'POST', { code, activation_id: activationId });
        if (result?.active !== true)
            throw new Error(result?.error || result?.message || 'The server did not confirm an active licence.');

        // The activation response itself is authoritative proof of success.
        // Follow-up reads refresh dates/countdowns when available, but a slow
        // status/accounts endpoint cannot reverse or hide the successful result.
        const confirmedStatus = result as Entitlement;
        setEntitlement(confirmedStatus);
        setLicenceStatusUnavailable(true);
        setLicenseUnlocked(true);
        setLicense('');
        activationAttemptRef.current = null;

        // Finish the user interaction immediately from the successful activation
        // response. Status/account refreshes run in the background and cannot keep
        // the button spinning or replace success with a timeout message.
        routeFromAccounts(accounts, confirmedStatus, false);
        say(`Licence ${result.code || code} activated successfully.`, true);
        void (async () => {
            const [statusResult, accountResult] = await Promise.allSettled([
                api<Entitlement>('/api/licences/status'),
                api<any>('/api/accounts'),
            ]);
            const freshStatus = statusResult.status === 'fulfilled' && statusResult.value?.active === true
                ? statusResult.value : confirmedStatus;
            if (statusResult.status === 'fulfilled' && statusResult.value?.active === true) {
                setEntitlement(statusResult.value);
                setLicenceStatusUnavailable(false);
            } else {
                setLicenceStatusUnavailable(true);
            }
            if (accountResult.status === 'fulfilled') {
                const rows: Account[] = Array.isArray(accountResult.value?.accounts)
                    ? accountResult.value.accounts.filter((a: Account) => a && !a.is_deleted && a.id !== undefined) : [];
                setAccounts(rows);
                routeFromAccounts(rows, freshStatus, statusResult.status === 'rejected');
            } else {
                routeFromAccounts(accounts, freshStatus, true);
            }
        })();
    });
    const createAccount = () => run('account', async () => {
        if (!hasEntitlement)
            throw new Error('Activate a license before connecting MT5.');
        const login = credentials.login.trim(), server = credentials.server.trim(), password = credentials.password;
        if (!/^\d+$/.test(login))
            throw new Error('MT5 login ID must contain numbers only.');
        if (!server)
            throw new Error('Enter your broker server.');
        if (!password)
            throw new Error('Enter your MT5 trading password.');
        if (accountMode === 'live' && !liveRiskAcknowledged)
            throw new Error('Confirm the REAL-account risk warning before saving this account.');
        const result = await api<any>('/api/accounts', 'POST', { label: credentials.label.trim() || 'My MT5 Account', login, server, broker: credentials.broker.trim() || 'MT5', symbol: credentials.symbol.trim() || 'XAUUSD', mt5_password: password, mode: accountMode, live_risk_acknowledged: accountMode === 'live' && liveRiskAcknowledged });
        if (result?.account?.id === undefined && result?.account_id === undefined)
            throw new Error('The server did not return the newly created account ID.');
        const id = result.account?.id ?? result.account_id;
        setCredentials(c => ({ ...c, password: '' }));
        setShowCreate(false);
        setLiveRiskAcknowledged(false);
        await loadData();
        setSelectedId(id);
        say('MT5 account registration was accepted. Waiting for the connector to connect and report its broker status.', true);
    });
    const saveCredentials = () => run('credentials', async () => {
        if (!selected)
            throw new Error('Select an MT5 account first.');
        if (!credentials.password)
            throw new Error('Enter the new MT5 password. The BOT API requires a password for credential updates.');
        if (credentials.login.trim() !== String(selected.login) || credentials.server.trim() !== selected.server || credentials.symbol.trim() !== selected.symbol)
            throw new Error('This account cannot be changed to a different login, server, or symbol. Register the correct MT5 account as a new account instead.');
        const result = await api<any>(`/api/accounts/${encodeURIComponent(String(selected.id))}/credentials`, 'PUT', { mt5_password: credentials.password });
        if (result?.ok === false)
            throw new Error(result.message || 'Password update failed.');
        setCredentials(c => ({ ...c, password: '' }));
        await loadData();
        say('MT5 password update was accepted by the server.', true);
    });
    const waitForCommand = async (accountId: string | number, commandId: string) => {
        let latest: any = null;
        for (let attempt = 0; attempt < 90; attempt += 1) {
            latest = await api<any>(`/api/accounts/${encodeURIComponent(String(accountId))}/commands/${encodeURIComponent(commandId)}`);
            if (latest?.status === 'DONE') {
                if (latest.broker_confirmed !== true)
                    throw new Error('The command was marked complete without broker confirmation.');
                if (latest.result?.accepted === false)
                    throw new Error(latest.result.reason || 'The execution server rejected the command.');
                return latest;
            }
            if (latest?.status === 'FAILED' || latest?.status === 'CANCELLED')
                throw new Error(latest.result?.message || latest.user_message || 'The execution server failed to complete the command.');
            const progress = latest?.user_message || (latest?.stage ? `START status: ${String(latest.stage).replace(/_/g, ' ').toLowerCase()}.` : 'Waiting for connector confirmation.');
            say(progress, false);
            await new Promise<void>(resolve => window.setTimeout(resolve, 1000));
        }
        throw new Error(latest?.user_message || 'The command is still waiting for connector confirmation. Open the dashboard to inspect the latest connection status.');
    };
    const command = (name: CommandName) => run(name, async () => {
        if (!selected)
            throw new Error('Connect an MT5 account first.');
        if ((name === 'START' || name === 'RESET') && !hasEntitlement)
            throw new Error('An active license is required for this operation.');
        if (name === 'CLOSE_ALL' && !window.confirm('Close all open positions on this MT5 account? This action cannot be undone.'))
            return;
        const accountId = selected.id;
        const result = await api<any>(`/api/accounts/${encodeURIComponent(String(accountId))}/commands`, 'POST', { command: name, payload: {} });
        const commandId = result?.command_id;
        if (typeof commandId !== 'string' || !commandId.trim())
            throw new Error('The server did not return a valid command ID.');
        say(`${name.replace(/_/g, ' ')} submitted. Waiting for connector confirmation.`, false);
        await waitForCommand(accountId, commandId);
        await loadData();
        if (name === 'STOP') {
            // STOP must not force the user back to the licence gate immediately.
            // Refresh authoritative runtime state and switch to another confirmed-running
            // account if one exists. If none remain, keep this dashboard open for the
            // current visit; the next full web entry/session restore will show activation.
            const fresh = await api<any>('/api/accounts');
            const rows: Account[] = Array.isArray(fresh?.accounts) ? fresh.accounts.filter((a: Account) => a && !a.is_deleted) : [];
            setAccounts(rows);
            const otherRunning = rows.find(a => String(a.id) !== String(accountId) && isAccountRunning(a));
            if (otherRunning) {
                setSelectedId(otherRunning.id);
                setPage('home');
            }
            else {
                setSelectedId(rows.find(a => String(a.id) === String(accountId))?.id ?? rows[0]?.id ?? null);
            }
            say('STOP was confirmed. New entries are disabled; existing positions remain under position management. The licence gate will be checked the next time you enter the web.', true);
        }
        else if (name === 'START')
            say('START was confirmed by the BOT command service and connector.', true);
        else if (name === 'CLOSE_ALL')
            say('CLOSE ALL was confirmed by the execution service. Check the latest broker position report.', true);
        else
            say('RESET was confirmed by the execution service.', true);
    });
    const doLogout = () => run('logout', async () => {
        await logout();
        try { window.localStorage.removeItem(UI_RESUME_KEY); } catch { /* storage may be unavailable */ }
        resumeCandidateRef.current = null;
        setAuthenticated(false);
        setAccounts([]);
        setEntitlement(null);
        setLicenseUnlocked(false);
        setSelectedId(null);
        setPage('activation');
        setNotice('');
        setError('');
        initialRoutePendingRef.current = false;
    });
    const handlePasswordChanged = () => {
        setAuthNotice('Your password was changed successfully. Sign in using your new password.');
        setAccounts([]);
        setEntitlement(null);
        setLicenseUnlocked(false);
        setSelectedId(null);
        setNotice('');
        setError('');
        setPage('activation');
        setAuthenticated(false);
        initialRoutePendingRef.current = false;
    };
    const refresh = () => run('refresh', async () => {
        const ok = await loadData(true);
        if (!ok)
            throw new Error(lastLoadErrorRef.current || 'Account information could not be refreshed. Please try again.');
        say('Information refreshed.', true);
    });
    if (checking)
        return <div className="loading-screen"><Loader2 className="spin"/>Loading GOLD MOBILE EA...</div>;
    if (!authenticated)
        return <div className="app-frame"><Auth initialNotice={authNotice} onAuthed={() => { setAuthNotice(''); initialRoutePendingRef.current = true; setAuthenticated(true); setPage('activation'); }}/></div>;
    if (page === 'admin') return <AdminPortal onClose={() => { window.history.pushState({}, '', '/'); setPage('home'); }} onSignOut={() => void doLogout()}/>;
    const telemetry = selected?.telemetry;
    const connected = Boolean(telemetry?.connected_to_broker ?? telemetry?.mt5_connected);
    const entriesEnabled = Boolean(telemetry?.entries_enabled);
    const running = selected ? isAccountRunning(selected) : false;
    const botStatus = running ? (entriesEnabled ? 'RUNNING' : selected?.actual_state || 'RUNNING') : 'STOPPED';
    const positionsCount = telemetry?.open_positions_count;
    const updateCredential = (key: keyof Credentials, value: string) => setCredentials(c => ({ ...c, [key]: value }));
    const renderAccountForm = (heading: string) => <div className="panel stack"><h2>{heading}</h2>
    <Field label="ACCOUNT LABEL" value={credentials.label} onChange={v => updateCredential('label', v)}/>
    <Field label="MT5 LOGIN ID" value={credentials.login} onChange={v => updateCredential('login', v)} inputMode="numeric" placeholder="Enter MT5 login ID"/>
    <Field label="BROKER SERVER" value={credentials.server} onChange={v => updateCredential('server', v)} placeholder="e.g. Exness-MT5Trial"/>
    <Field label="BROKER" value={credentials.broker} onChange={v => updateCredential('broker', v)}/>
    <Field label="GOLD SYMBOL" value={credentials.symbol} onChange={v => updateCredential('symbol', v)} placeholder="XAUUSD"/>
    <div className="field"><span>ACCOUNT TYPE</span><div className="segmented"><button type="button" className={accountMode === 'demo' ? 'selected' : ''} onClick={() => { setAccountMode('demo'); setLiveRiskAcknowledged(false); }}>DEMO</button><button type="button" className={accountMode === 'live' ? 'selected' : ''} onClick={() => { if (accountMode === 'live' && liveRiskAcknowledged) return; const confirmed = window.confirm('REAL ACCOUNT CONFIRMATION\n\nThis is a real-money Exness MT5 account. Gold Scalper AI can place trades that may lose real funds. Confirm that you intentionally want to register this REAL account.'); if (confirmed) { setAccountMode('live'); setLiveRiskAcknowledged(true); } }}>REAL</button></div></div>
    {accountMode === 'live' && liveRiskAcknowledged && <Message text="REAL-account risk confirmation recorded. The broker-reported account mode must still match REAL before START is allowed."/>}
    <Field label="MT5 TRADING PASSWORD" value={credentials.password} onChange={v => updateCredential('password', v)} secret placeholder="Enter MT5 trading password"/>
    <Button busy={busyAction === 'account'} disabled={Boolean(busyAction) || (accountMode === 'live' && !liveRiskAcknowledged)} onClick={() => void createAccount()}>Save MT5 Account</Button>
    <p className="muted small">Your MT5 password is sent to the backend over HTTPS. It must be encrypted and must never be returned to the browser or stored in browser storage.</p>
  </div>;
    return <div className="app-frame">
    <header className="topbar"><div className="brand"><BrandMark /><b>GOLD MOBILE EA</b></div><div className="header-actions"><button className="round-icon" onClick={() => void refresh()} aria-label="Refresh" title="Refresh dashboard" disabled={Boolean(busyAction)}>{busyAction === 'refresh' ? <Loader2 className="spin" size={17}/> : <RotateCcw size={17}/>}</button><span className={`connection-dot ${connected ? 'on' : ''}`} title={connected ? 'MT5 connected' : 'MT5 disconnected'}><Zap size={17}/></span></div></header>
    <main className="main-content">
      {page === 'activation' && <section className="stack">
        <div className="page-heading"><Plug /><h1>Account Activation</h1></div>
        {error && <Message text={error}/>}{notice && <Message text={notice} ok={noticeOk}/>}
        <div className={`panel license-panel ${hasEntitlement ? 'active' : ''}`}>
          <div className="row"><span className="icon-bubble"><LockKeyhole /></span><div><h2>{hasEntitlement ? 'License Active' : 'Enter License Key'}</h2><p className="muted">{hasEntitlement ? `Your ${entitlement?.code || 'license'} is active.` : 'Enter a license key to continue.'}</p></div></div>
          {hasEntitlement && <div className="license-meta"><span>STATUS</span><b>ACTIVE</b><span>LICENSE</span><b>{entitlement?.code || 'ACTIVE'}</b><span>EXPIRES</span><b>{formatTime(entitlement?.expires_at)}</b></div>}
          {entitlement?.active && entitlement?.code?.toUpperCase() === 'BOSSMODE01D' && entitlement?.trial_uses_remaining !== undefined && <div className="license-meta"><span>TRIAL USES REMAINING</span><b>{entitlement.trial_uses_remaining}</b></div>}
          {isTrialLicence && <div className="license-meta"><span>TRIAL TIME REMAINING</span><b>{entitlement?.active && secondsUntil(entitlement?.expires_at) > 0 ? countdown(secondsUntil(entitlement?.expires_at)) : 'EXPIRED'}</b><span>TRIAL ACTIVATIONS LEFT</span><b>{entitlement?.trial_uses_remaining ?? '—'}</b>{secondsUntil(entitlement?.trial_cooldown_until) > 0 && <><span>NEXT TRIAL AVAILABLE</span><b>{countdown(secondsUntil(entitlement?.trial_cooldown_until))}</b></>}</div>}
          {/* Always show the code field, including when another licence is active. */}
          <Field label="LICENSE KEY" value={license} onChange={setLicense} placeholder="Enter your license key"/>
          <Button busy={busyAction === 'license'} disabled={Boolean(busyAction) || busyActionLockRef.current} onClick={() => void activateLicense()} icon={<KeyRound size={18}/>}>{busyAction === 'license' ? 'Activating… Please wait' : hasEntitlement ? 'Activate Another Licence' : 'Activate / Continue'}</Button>
          <p className="muted small">Your licence is verified by the server. Only authorized licence codes can be activated. Activating another code does not erase your trial history.</p>
        </div>
        {hasEntitlement && <>
          <div className="row-between"><h2>MT5 Connection</h2><span className={`pill ${connected ? 'pill-green' : ''}`}>{connected ? 'CONNECTED' : 'NOT CONNECTED'}</span></div>
          {accounts.length > 0 && <div className="panel stack"><h3>Saved MT5 Accounts</h3><p className="muted small">Press and hold an account for one second to reveal its delete controls.</p>{accounts.map(a => <div key={a.id} className="stack"><button type="button" className={`account-choice ${String(selected?.id) === String(a.id) ? 'selected' : ''} ${a.telemetry?.connected_to_broker ? 'connected' : ''}`} onPointerDown={() => beginAccountHold(a.id)} onPointerUp={finishAccountHold} onPointerLeave={finishAccountHold} onPointerCancel={finishAccountHold} onContextMenu={event => { event.preventDefault(); setDeleteAccountId(a.id); }} onClick={() => { if (accountLongPressRef.current) { accountLongPressRef.current = false; return; } setSelectedId(a.id); }}><b>{a.label}</b><span>{a.mode.toUpperCase()} · {a.login}</span></button>{String(deleteAccountId) === String(a.id) && <div className="row" style={{gap:8,flexWrap:'wrap'}}><Button kind="danger" busy={busyAction === `delete-account-${a.id}`} disabled={Boolean(busyAction)} onClick={() => void deleteSavedAccount(a)}>Delete</Button><Button kind="outline" disabled={Boolean(busyAction)} onClick={() => setDeleteAccountId(null)}>Cancel</Button></div>}</div>)}<Button kind="outline" onClick={() => { const next = !showCreate; setShowCreate(next); if (next) { setAccountMode('demo'); setLiveRiskAcknowledged(false); setCredentials(DEFAULT_CREDENTIALS); } }}>{showCreate ? 'Cancel' : 'Add another MT5 account'}</Button></div>}
          {(!selected || showCreate) && renderAccountForm(selected ? 'Add MT5 Account' : 'Connect MT5 Account')}
          {selected && !showCreate && <div className="panel stack"><h3>Selected MT5 Account</h3><Info label="LOGIN ID" value={selected.login}/><Info label="SERVER" value={selected.server}/><Info label="SYMBOL" value={selected.symbol}/><Info label="MODE" value={selected.mode.toUpperCase()}/><Info label="CONNECTION" value={connected ? 'CONNECTED' : 'WAITING FOR MT5'}/><p className="muted small">The BOT API allows password updates on an existing account. To change the MT5 login, server or symbol, register the correct account separately.</p><Field label="NEW MT5 PASSWORD" value={credentials.password} onChange={v => updateCredential('password', v)} secret placeholder="Enter new password"/><Button kind="outline" busy={busyAction === 'credentials'} disabled={Boolean(busyAction)} onClick={() => void saveCredentials()}>Update MT5 Password</Button></div>}
          <Button kind="outline" onClick={() => setPage('home')} icon={<House size={18}/>}>Open Dashboard</Button>
        </>}
      </section>}
      {page === 'home' && <section className="stack"><h1>Trading Dashboard</h1>
        {error && <Message text={error}/>}{notice && <Message text={notice} ok={noticeOk}/>}
        {!hasEntitlement && (licenceStatusUnavailable
          ? <Message text="The licence service is temporarily unavailable. Your previous licence has not been marked inactive. Reconnect or retry the status check before starting new trading."/>
          : <Message text="No active licence is currently confirmed. Enter one of your existing licence keys to activate access. The three existing licence types and their original validity, trial and activation rules remain unchanged."/>)}
        <div className="metric-grid"><Metric label="MT5 Connection" value={!selected ? 'NO ACCOUNT' : loading ? 'CHECKING' : connected ? 'CONNECTED' : 'DISCONNECTED'} icon={<Plug />} good={connected}/><Metric label="Bot Status" value={!selected ? 'NO ACCOUNT' : botStatus} icon={<Bot />} good={entriesEnabled}/><Metric label="Balance" value={selected ? money(telemetry?.balance) : 'NO ACCOUNT'} icon={<Wallet />}/><Metric label="Equity" value={selected ? money(telemetry?.equity) : 'NO ACCOUNT'} icon={<TrendingUp />}/><Metric label="Open Positions" value={selected ? String(positionsCount ?? '—') : 'NO ACCOUNT'} icon={<Layers />} wide/></div>
        {accounts.length > 1 && <label className="field"><span>SELECT MT5 ACCOUNT</span><select value={selected?.id ?? ''} onChange={e => setSelectedId(e.target.value)}>{accounts.map(a => <option key={a.id} value={a.id}>{a.label} · {a.mode.toUpperCase()} · {a.login}</option>)}</select></label>}
        <div className="stack controls"><Button disabled={!selected || !hasEntitlement || running || Boolean(busyAction)} busy={busyAction === 'START'} onClick={() => void command('START')} icon={<Power size={19}/>}>Start Bot</Button><Button kind="outline" disabled={!selected || !running || Boolean(busyAction)} busy={busyAction === 'STOP'} onClick={() => void command('STOP')} icon={<Square size={18}/>}>Stop Bot</Button><Button kind="outline" disabled={!selected || !connected || Boolean(busyAction)} busy={busyAction === 'CLOSE_ALL'} onClick={() => void command('CLOSE_ALL')} icon={<Layers size={18}/>}>Close All Positions</Button><Button kind="outline" disabled={!selected || !hasEntitlement || Boolean(busyAction)} busy={busyAction === 'RESET'} onClick={() => void command('RESET')} icon={<RotateCcw size={18}/>}>Reset</Button></div>
        {newToken && <div className="token-panel"><b>One-time EA token</b><p>Copy this token and store it securely.</p><code>{newToken}</code><button className="text-button" onClick={() => { void navigator.clipboard?.writeText(newToken).then(() => say('Token copied.', true)).catch(() => say('Could not copy the token.')); }}>Copy token</button><button className="text-button" onClick={() => setNewToken('')}>Dismiss</button></div>}
        <div className="subtle-card"><div className="row-between"><b>Account Status</b><span className={`pill ${connected ? 'pill-green' : ''}`}>{selected?.desired_state || 'NO ACCOUNT'}</span></div><p className="muted">{selected ? `${selected.broker} · ${selected.server} · ${selected.mode.toUpperCase()}` : 'No MT5 account connected'}</p><p className="muted small">Last update: {formatTime(telemetry?.updated_at || selected?.last_seen)}</p>{typeof telemetry?.age_seconds === 'number' && <p className="muted small">Telemetry age: {Math.max(0, Math.round(telemetry.age_seconds))} seconds</p>}</div>
      </section>}
      {page === 'settings' && <section className="stack"><h1>Settings</h1>{ownerAdminAuthorized && <div className="panel stack"><div className="row"><span className="icon-bubble"><ShieldCheck/></span><div><h3>OWNER ADMINISTRATION</h3><p className="muted small">Private control center for your GOLD SCALPER platform.</p></div></div><button type="button" className="btn primary" onClick={() => { window.history.pushState({}, '', '/admin'); setPage('admin'); }}><Settings size={18}/> USER ADMIN SETTINGS</button><OwnerMfaSetup/></div>}<div className="panel stack"><h3>ACCOUNT</h3><Info label="Email session" value="Authenticated"/><Info label="License" value={entitlement?.code || 'NONE'}/><Info label="License status" value={hasEntitlement ? 'ACTIVE' : 'INACTIVE'}/><Info label="Expiry" value={formatTime(entitlement?.expires_at)}/></div><PasswordChangeForm onChanged={handlePasswordChanged}/><div className="panel stack"><h3>MT5 ACCOUNT</h3><Info label="Login ID" value={selected?.login || '—'}/><Info label="Broker server" value={selected?.server || '—'}/><Info label="Mode" value={selected?.mode?.toUpperCase() || '—'}/></div>{false && ownerAdminAuthorized && connectors !== null && <div className="panel stack"><button type="button" className="btn outline" aria-expanded={adminUserSettingsOpen} onClick={() => setAdminUserSettingsOpen(v => !v)} style={{display:"flex",alignItems:"center",justifyContent:"space-between",width:"100%"}}><span style={{display:"flex",alignItems:"center",gap:10,fontWeight:850}}><Settings size={18}/><span style={{display:'inline-block',width:9,height:9,borderRadius:99,background:(activeConnectorCount > 0 || activeLicenceUserCount > 0) ? '#16a34a' : '#8b929c',boxShadow:(activeConnectorCount > 0 || activeLicenceUserCount > 0) ? '0 0 0 3px rgba(22,163,74,.14)' : 'none'}}/><span>ADMIN USER SETTINGS</span></span></button>{adminUserSettingsOpen && <><div className="panel stack"><h3>CONNECTORS</h3><button type="button" className="btn outline" onClick={() => { setConnectorsOpen(v => !v); void loadConnectors(); }}><Monitor size={18}/><span style={{fontWeight:800,color:activeConnectorCount ? '#16834a' : '#2369b5'}}>{activeConnectorCount ? 'ACTIVE' : 'INACTIVE'}</span><span> · {connectors.length} registered computer{connectors.length === 1 ? '' : 's'}</span></button>{connectorsOpen && <div className="stack">{connectors.length === 0 ? <p className="muted">No connector computers have registered yet.</p> : connectors.map(c => { const connectorIssue = c.info?.connector_issue; const displayConnectorLogs = connectorLogHistory[c.id]?.loaded ? connectorLogHistory[c.id].logs.map(row => `[${row.source}] ${row.content}`) : (c.info?.connector_logs || []); const activeAccountIssues = (c.info?.account_issues || []).filter(issue => issue.status === 'ACTIVE'); const inactiveReason = c.revoked ? 'This connector installation was revoked by the administrator.' : connectorIssue?.status === 'ACTIVE' ? `${connectorIssue.category || 'Connector error'}: ${connectorIssue.message || 'No diagnostic message supplied'}` : activeAccountIssues.length ? activeAccountIssues.map(issue => `${issue.account_login || issue.account_id || 'MT5 account'}: ${issue.category || 'connection error'} — ${issue.message || 'No diagnostic message supplied'}`).join(' | ') : c.last_seen == null ? 'The connector has registered, but the server has never received a successful heartbeat. The computer may be offline, the connector may not have started, or its network/API configuration may be incorrect.' : !c.active ? `No fresh heartbeat has reached the server for ${c.last_heartbeat_age_seconds == null ? 'an unknown period' : `${Math.floor(c.last_heartbeat_age_seconds)} seconds`}. The computer may be offline, Windows may be asleep, the connector may have stopped, or the network may be unavailable. ${connectorIssue?.message ? `Last reported diagnostic: ${connectorIssue.message}` : 'No more specific error was received before it went offline.'}` : ''; return <div className="subtle-card" key={c.id}><div className="row-between"><b>{c.hostname || 'Windows computer'}</b><span className={`pill ${c.active && !c.revoked ? 'pill-green' : ''}`}>{c.active && !c.revoked ? 'ACTIVE' : 'INACTIVE'}</span></div><Info label="COMPUTER / CONNECTOR ID" value={c.installation_id || c.id}/><Info label="CONNECTOR VERSION" value={c.version || 'Unknown'}/><Info label="LAST SUCCESSFUL RENDER HEARTBEAT" value={c.last_seen ? formatTime(new Date(c.last_seen * 1000).toISOString()) : 'Never received'}/><Info label="HEARTBEAT AGE" value={c.last_heartbeat_age_seconds == null ? 'Never received' : `${Math.floor(c.last_heartbeat_age_seconds)} seconds ago`}/><Info label="ASSIGNED ACCOUNTS" value={String(c.assigned_account_count ?? 0)}/>{(!c.active || c.revoked) && <div className="subtle-card" style={{borderColor:'#d69a32'}}><b style={{color:'#a96b12'}}>WHY THIS CONNECTOR IS INACTIVE</b><p className="small" style={{marginBottom:0}}>{inactiveReason}</p></div>}{connectorIssue && <div className="subtle-card"><div className="row-between"><b>{connectorIssue.status === 'ACTIVE' ? 'CONNECTOR CONNECTION ISSUE' : 'LAST CONNECTOR ISSUE'}</b><span className={`pill ${connectorIssue.status === 'RESOLVED' ? 'pill-green' : ''}`}>{connectorIssue.status || 'REPORTED'}</span></div><Info label="ERROR CATEGORY" value={connectorIssue.category || 'unknown'}/><Info label="EXACT DIAGNOSTIC" value={connectorIssue.message || 'No diagnostic message supplied'}/><Info label="FIRST REPORTED" value={connectorIssue.occurred_at ? formatTime(new Date(connectorIssue.occurred_at * 1000).toISOString()) : '—'}/>{connectorIssue.resolved_at && <Info label="RECOVERED" value={formatTime(new Date(connectorIssue.resolved_at * 1000).toISOString())}/>}</div>}{(c.info?.account_issues || []).map((issue, idx) => <div className="subtle-card" key={`${issue.account_id || issue.account_login || 'account'}-${idx}`}><div className="row-between"><b>{issue.status === 'RESOLVED' ? 'LAST MT5 ACCOUNT ISSUE' : 'MT5 ACCOUNT ISSUE'}</b><span className={`pill ${issue.status === 'RESOLVED' ? 'pill-green' : ''}`}>{issue.status || 'ACTIVE'}</span></div><Info label="ACCOUNT" value={`${issue.account_login || 'Unknown login'} · ${issue.broker_server || 'Unknown server'}`}/><Info label="ERROR CATEGORY" value={issue.category || 'unknown'}/><Info label="EXACT DIAGNOSTIC" value={issue.message || 'No diagnostic message supplied'}/><Info label="FIRST REPORTED" value={issue.occurred_at ? formatTime(new Date(issue.occurred_at * 1000).toISOString()) : '—'}/>{issue.resolved_at && <Info label="RECOVERED" value={formatTime(new Date(issue.resolved_at * 1000).toISOString())}/>}</div>)}<details className="subtle-card" style={{marginTop:10}}><summary style={{cursor:'pointer',fontWeight:850,display:'flex',alignItems:'center',justifyContent:'space-between',gap:8}}>CONNECTOR LOGS · {displayConnectorLogs.length} synced lines</summary><div style={{maxHeight:280,overflowY:'auto',marginTop:10,padding:8,borderRadius:8,background:'rgba(0,0,0,.16)'}}>{displayConnectorLogs.length ? <div style={{display:'grid',gap:6}}>{displayConnectorLogs.map((line, logIndex) => <div key={`${c.id}-log-${logIndex}`} style={{fontFamily:'ui-monospace,SFMono-Regular,monospace',fontSize:11,lineHeight:1.45,whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{line}</div>)}</div> : <p className="small" style={{margin:0}}>No remote logs have arrived yet. The connector must complete a successful Render heartbeat before its local logs can be uploaded. On Windows, open the Gold Scalper AI notification-area icon and choose “Open connector logs”.</p>}</div>{c.info?.connector_logs_generated_at ? <p className="muted" style={{fontSize:11,margin:'6px 0 0'}}>Log snapshot: {formatTime(new Date(c.info.connector_logs_generated_at * 1000).toISOString())}</p> : null}</details><button type="button" className="btn outline" disabled={Boolean(connectorLogHistory[c.id]?.loading) || (connectorLogHistory[c.id]?.loaded && connectorLogHistory[c.id]?.before == null)} onClick={() => void loadConnectorLogHistory(c.id)}>{connectorLogHistory[c.id]?.loading ? 'Loading logs…' : connectorLogHistory[c.id]?.loaded ? (connectorLogHistory[c.id]?.before == null ? 'All retained logs loaded' : 'Load older logs') : 'Load full replicated log history'}</button>{(c.assigned_accounts || []).map(a => <div className="subtle-card" key={a.account_id}><Info label="CUSTOMER USER ID" value={a.user_id}/><Info label="MT5 ACCOUNT" value={`${a.broker || 'MT5'} · ${a.login} · ${a.mode?.toUpperCase()}`}/><Info label="BROKER SERVER" value={a.server}/></div>)}</div>; })}</div>}</div><div className="panel stack"><h3>LICENSE USERS</h3><button type="button" className="btn outline" onClick={() => { setLicenceUsersOpen(v => !v); void loadConnectors(); }}><span style={{fontWeight:800,color:activeLicenceUserCount ? '#16834a' : '#14a9c7'}}>LICENSE USERS</span><span> · {activeLicenceUserCount} active user{activeLicenceUserCount === 1 ? '' : 's'}</span></button>{licenceUsersOpen && <div className="stack">{licenceGroups.map(group => <div className="subtle-card" key={group.code}><button type="button" className="btn outline" onClick={() => setExpandedLicenceCode(current => current === group.code ? null : group.code)}><span style={{fontWeight:800,color:group.activeCount ? '#16834a' : '#14a9c7'}}>{group.code}</span><span> · {group.activeCount} active / {group.users.length} registered</span></button>{expandedLicenceCode === group.code && <div className="stack" style={{marginTop:10}}>{group.users.length === 0 ? <p className="muted">No users have activated this licence yet.</p> : group.users.map(user => <div className="subtle-card" key={`${group.code}-${user.user_id}`}><div className="row-between"><b>{user.user_email || 'SIGN-IN EMAIL NOT AVAILABLE'}</b><span className={`pill ${user.active ? 'pill-green' : ''}`}>{user.active ? 'ACTIVE' : user.status || 'INACTIVE'}</span></div><Info label="SIGN-IN EMAIL" value={user.user_email || 'Not supplied by the trusted WEB sign-in identity yet'}/><Info label="ACCOUNT USER ID" value={user.user_id}/><Info label="LICENSE" value={group.code}/><Info label="ACTIVATED" value={user.activated_at ? formatTime(new Date(user.activated_at * 1000).toISOString()) : '—'}/><Info label="EXPIRES" value={user.expires_at ? formatTime(new Date(user.expires_at * 1000).toISOString()) : 'Never'}/><div className="row" style={{gap:8,flexWrap:'wrap'}}><Button kind="outline" busy={busyAction === `licence-user-${user.user_id}-${group.code}`} disabled={Boolean(busyAction) || user.active} onClick={() => void setLicenceUserAccess(user.user_id, group.code, true)}>Allow this user</Button><Button kind="outline" busy={busyAction === `licence-user-${user.user_id}-${group.code}`} disabled={Boolean(busyAction) || !user.active} onClick={() => { if (window.confirm(`Restrict ${user.user_email || user.user_id} from using ${group.code}? Other users of this licence will not be affected.`)) void setLicenceUserAccess(user.user_id, group.code, false); }}>Restrict access</Button></div></div>)}</div>}</div>)}</div>}</div></>}</div>}<Button kind="outline" busy={busyAction === 'logout'} disabled={Boolean(busyAction)} onClick={() => void doLogout()} icon={<LogOut size={18}/>}>Sign Out</Button>{notice && <Message text={notice} ok={noticeOk}/>}</section>}
    </main>
    <nav className="bottom-nav"><button className={page === 'home' ? 'active' : ''} onClick={() => { if (selected && isAccountRunning(selected))
        setPage('home');
    else
        setPage('activation'); }}><House /><span>Home</span></button><button className={page === 'activation' ? 'active' : ''} onClick={() => setPage('activation')}><Plug /><span>Activation</span></button><button className={page === 'settings' ? 'active' : ''} onClick={() => setPage('settings')}><Settings /><span>Settings</span></button><div className="nav-brand">GOLD MOBILE EA</div></nav>
  </div>;
}
