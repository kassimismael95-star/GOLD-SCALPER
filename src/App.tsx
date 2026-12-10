import React, { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { AlertTriangle, Bot, CheckCircle2, Eye, EyeOff, House, KeyRound, Layers, Loader2, LockKeyhole, LogOut, Plug, Power, RotateCcw, Settings, ShieldAlert, Square, TrendingUp, Wallet, Zap, } from 'lucide-react';
import { api, clearAuthTokens, logout, restoreSession, saveTokens } from '@/lib/api';
import './index.css';
type Page = 'activation' | 'home' | 'settings';
type CommandName = 'START' | 'STOP' | 'CLOSE_ALL' | 'EMERGENCY_STOP' | 'RESET';
type Account = {
    id: string | number;
    label: string;
    broker: string;
    login: string;
    server: string;
    mode: 'demo' | 'live';
    symbol: string;
    desired_state?: string;
    actual_state?: string;
    runtime_confirmed?: boolean;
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
        engine_state?: string;
        broker_reconciled?: boolean;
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
    trial_last_activated_at?: number | null;
    trial_last_expires_at?: number | null;
    trial_cooldown_until?: number | null;
    trial_cooldown_remaining_seconds?: number;
    trial_activation_allowed?: boolean;
    trial_activation_block_reason?: string | null;
};
type Credentials = {
    label: string;
    login: string;
    server: string;
    broker: string;
    symbol: string;
    password: string;
};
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
// Automatic entry routing requires an independently confirmed live engine state.
// Desired state, saved credentials, MT5 connection, STARTING and management-only
// supervision are deliberately NOT treated as a running trading engine.
const isAccountRunning = (a: Account): boolean =>
    String(a.actual_state || '').toUpperCase() === 'RUNNING' &&
    a.runtime_confirmed === true;
const hasManagedPositions = (a: Account): boolean => {
    const count = Number(a.telemetry?.open_positions_count ?? 0);
    return Number.isFinite(count) && count > 0;
};
const isAccountOperational = (a: Account): boolean =>
    isAccountRunning(a) || hasManagedPositions(a);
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
    const inputType = secret ? (visible ? 'text' : 'password') : type;
    return <label className="field">
      <span>{label}</span>
      <div className="field-wrap">
        <input
          type={inputType}
          value={value ?? ''}
          onChange={event => onChange(event.currentTarget.value)}
          placeholder={placeholder}
          inputMode={inputMode}
          autoComplete={autoComplete || (secret ? 'current-password' : 'off')}
          autoCapitalize={label.toUpperCase().includes('LICENSE') ? 'characters' : 'off'}
          autoCorrect="off"
          spellCheck={false}
          enterKeyHint="done"
          disabled={disabled}
        />
        {secret && <button type="button" className="eye" onClick={() => setVisible(current => !current)} aria-label={visible ? 'Hide password' : 'Show password'}>{visible ? <EyeOff size={19}/> : <Eye size={19}/>}</button>}
      </div>
    </label>;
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
function Auth({ onAuthed, initialNotice = '' }: {
    onAuthed: () => void;
    initialNotice?: string;
}) {
    const [mode, setMode] = useState<'login' | 'register' | 'verify'>('login');
    const [email, setEmail] = useState('');
    const [password, setPassword] = useState('');
    const [code, setCode] = useState('');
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
                const r = await api<any>(`/api/auth/${mode}`, 'POST', { email: normalizedEmail, password }, false);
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
    return <div className="auth-screen"><div className="brand"><BrandMark /><b>GOLD MOBILE EA</b></div><h1>{title}</h1><p className="muted auth-sub">Secure access to your personal MT5 control panel.</p><form onSubmit={submit} className="stack"><Field label="EMAIL ADDRESS" value={email} onChange={setEmail} type="email" inputMode="email" placeholder="Enter your registered email" autoComplete="email"/>{(mode === 'login' || mode === 'register') && <Field label="PASSWORD" value={password} onChange={setPassword} secret placeholder={mode === 'register' ? 'Create a password' : 'Enter your password'} autoComplete={mode === 'login' ? 'current-password' : 'new-password'}/>}{mode === 'verify' && <Field label="VERIFICATION CODE" value={code} onChange={setCode} placeholder="Enter the code from your email" inputMode="numeric"/>}<button className="btn primary" type="submit" disabled={busy}>{busy && <Loader2 className="spin" size={19}/>}{mode === 'login' ? 'Sign In' : mode === 'register' ? 'Create Account' : 'Verify Email'}</button></form>{message && <Message text={message} ok={success}/>}<div className="auth-links">{mode === 'login' && <button type="button" onClick={() => { setMode('register'); clearMessage(); }}>New here? Create an account</button>}{mode !== 'login' && <button type="button" onClick={() => { setMode('login'); setCode(''); clearMessage(); }}>Back to Sign In</button>}{mode === 'verify' && <button type="button" disabled={resending || busy} onClick={() => void resendCode()}>{resending ? 'Requesting new code...' : 'Resend verification code'}</button>}{mode === 'login' && <p className="muted small">To change your password, sign in and open Settings.</p>}</div></div>;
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
class AppRenderBoundary extends React.Component<React.PropsWithChildren, { failed: boolean }> {
    state = { failed: false };
    static getDerivedStateFromError() { return { failed: true }; }
    componentDidCatch(error: Error) {
        // Keep the diagnostic in the browser console without exposing account data.
        console.error('GOLD MOBILE EA render failure:', error);
    }
    render() {
        if (this.state.failed) {
            return <main className="app-frame" role="alert" style={{ minHeight: '100dvh', padding: 24, color: '#f4f7fb', background: '#071c2b' }}>
                <h1>GOLD MOBILE EA could not display this screen</h1>
                <p>Please reload the app. Your licence and account records have not been changed by this display error.</p>
            </main>;
        }
        return this.props.children;
    }
}

function AppContent() {
    const [authenticated, setAuthenticated] = useState(false);
    const [checking, setChecking] = useState(true);
    const [page, setPage] = useState<Page>('activation');
    const [accounts, setAccounts] = useState<Account[]>([]);
    const [selectedId, setSelectedId] = useState<string | number | null>(null);
    const [entitlement, setEntitlement] = useState<Entitlement | null>(null);
    const [licenseUnlocked, setLicenseUnlocked] = useState(false);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [notice, setNotice] = useState('');
    const [noticeOk, setNoticeOk] = useState(false);
    const [busyAction, setBusyAction] = useState('');
    const [authNotice, setAuthNotice] = useState('');
    const [license, setLicense] = useState('');
    const [showCreate, setShowCreate] = useState(false);
    const [newToken, setNewToken] = useState('');
    const [accountMode, setAccountMode] = useState<'demo' | 'live'>('demo');
    const [credentials, setCredentials] = useState<Credentials>(DEFAULT_CREDENTIALS);
    const loadingRef = useRef(false);
    const initialRoutePendingRef = useRef(false);
    const selected = useMemo(() => accounts.find(a => String(a.id) === String(selectedId)) || accounts[0] || null, [accounts, selectedId]);
    const hasEntitlement = Boolean(entitlement?.active && licenseUnlocked);
    const say = useCallback((text: string, ok = false) => { setNotice(text); setNoticeOk(ok); }, []);
    const routeFromAccounts = useCallback((rows: Account[]) => {
        const runningAccount = rows.find(isAccountRunning);
        if (runningAccount) {
            setSelectedId(runningAccount.id);
            setPage('home');
        }
        else {
            setSelectedId(rows[0]?.id ?? null);
            setPage('activation');
        }
    }, []);
    const loadData = useCallback(async (): Promise<boolean> => {
        if (!authenticated || loadingRef.current)
            return false;
        loadingRef.current = true;
        setLoading(true);
        setError('');
        try {
            const [accountResult, licenceResult] = await Promise.allSettled([api<any>('/api/accounts'), api<Entitlement>('/api/licences/status')]);
            if (accountResult.status === 'rejected')
                throw accountResult.reason;
            const payload = accountResult.value;
            const rows: Account[] = (Array.isArray(payload?.accounts) ? payload.accounts : []).filter((a: Account) => a && !a.is_deleted && a.id !== undefined);
            setAccounts(rows);
            setSelectedId(current => current !== null && rows.some(a => String(a.id) === String(current)) ? current : rows[0]?.id ?? null);
            if (licenceResult.status === 'rejected') {
                setError(`Account information loaded, but license status could not be checked: ${getError(licenceResult.reason)}`);
                if (initialRoutePendingRef.current) {
                    initialRoutePendingRef.current = false;
                    setLicenseUnlocked(false);
                    setLicense('');
                    const runningAccount = rows.find(isAccountRunning);
                    if (runningAccount) {
                        setSelectedId(runningAccount.id);
                        setPage('home');
                    } else {
                        setSelectedId(rows[0]?.id ?? null);
                        setPage('activation');
                    }
                }
                return false;
            }
            const status = licenceResult.value;
            setEntitlement(status); // retains authoritative licence/trial metadata in memory only
            if (initialRoutePendingRef.current) {
                initialRoutePendingRef.current = false;
                const runningAccount = rows.find(isAccountRunning);
                if (runningAccount) {
                    setSelectedId(runningAccount.id);
                    setLicenseUnlocked(status?.active === true);
                    setPage('home');
                } else {
                    // Fresh gateway presentation only: never expose or prefill the old key/details.
                    setLicenseUnlocked(false);
                    setLicense('');
                    setSelectedId(rows[0]?.id ?? null);
                    setPage('activation');
                }
            }
            return true;
        }
        catch (e) {
            setError(getError(e));
            return false;
        }
        finally {
            loadingRef.current = false;
            setLoading(false);
        }
    }, [authenticated, routeFromAccounts]);
    useEffect(() => {
        let alive = true;
        (async () => {
            try {
                const valid = await restoreSession();
                if (alive) {
                    if (valid)
                        initialRoutePendingRef.current = true;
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
        if (!authenticated)
            return;
        const interval = window.setInterval(() => { void loadData(); }, 15000);
        return () => window.clearInterval(interval);
    }, [authenticated, loadData]);
    useEffect(() => {
        if (!selected) {
            setCredentials(DEFAULT_CREDENTIALS);
            return;
        }
        setCredentials(current => ({ ...current, label: selected.label || 'My MT5 Account', login: String(selected.login || ''), server: selected.server || '', broker: selected.broker || 'Exness', symbol: selected.symbol || 'XAUUSD', password: '' }));
        setAccountMode(selected.mode || 'demo');
    }, [selected?.id]);
    const run = async (key: string, action: () => Promise<void>) => {
        if (busyAction)
            return;
        setBusyAction(key);
        setNotice('');
        try {
            await action();
        }
        catch (e) {
            say(getError(e));
        }
        finally {
            setBusyAction('');
        }
    };
    const navigateAfterEntitlement = async () => {
        const result = await api<any>('/api/accounts');
        const rows: Account[] = Array.isArray(result?.accounts) ? result.accounts.filter((a: Account) => a && !a.is_deleted) : [];
        setAccounts(rows);
        routeFromAccounts(rows);
    };
    const activateLicense = () => run('license', async () => {
        const code = license.trim().toUpperCase();
        if (!code)
            throw new Error('Enter your license key.');
        const result = await api<any>('/api/licences/activate', 'POST', { code });
        if (result?.active !== true)
            throw new Error(result?.error || result?.message || 'The server did not confirm an active license.');
        setLicense('');
        setEntitlement({ active: true, code: result.code || code, expires_at: result.expires_at || null, trial_uses: result.trial_uses, trial_uses_remaining: result.trial_uses_remaining });
        setLicenseUnlocked(true);
        await navigateAfterEntitlement();
        say(`License ${result.code || code} was accepted by the server.`, true);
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
        const result = await api<any>('/api/accounts', 'POST', { label: credentials.label.trim() || 'My MT5 Account', login, server, broker: credentials.broker.trim() || 'MT5', symbol: credentials.symbol.trim() || 'XAUUSD', mt5_password: password, mode: accountMode });
        if (result?.account?.id === undefined && result?.account_id === undefined)
            throw new Error('The server did not return the newly created account ID.');
        const id = result.account?.id ?? result.account_id;
        setCredentials(c => ({ ...c, password: '' }));
        setShowCreate(false);
        await loadData();
        setSelectedId(id);
        setPage('home'); // registration saves only; START remains a separate customer action
        say('MT5 account saved. It has not been started. Review its broker status, then press START when ready.', true);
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
        for (let attempt = 0; attempt < 45; attempt += 1) {
            const status = await api<any>(`/api/accounts/${encodeURIComponent(String(accountId))}/commands/${encodeURIComponent(commandId)}`);
            if (status?.status === 'DONE') {
                if (status.broker_confirmed !== true)
                    throw new Error('The command was marked complete without broker confirmation.');
                if (status.result?.accepted === false)
                    throw new Error(status.result.reason || 'The execution server rejected the command.');
                return status;
            }
            if (status?.status === 'FAILED' || status?.status === 'CANCELLED')
                throw new Error(status.result?.message || 'The execution server failed to complete the command.');
            await new Promise<void>(resolve => window.setTimeout(resolve, 1000));
        }
        throw new Error('The command is still awaiting connector confirmation. Refresh the dashboard to check its latest status.');
    };
    const command = (name: CommandName) => run(name, async () => {
        if (!selected)
            throw new Error('Connect an MT5 account first.');
        if ((name === 'START' || name === 'RESET') && !hasEntitlement)
            throw new Error('An active license is required for this operation.');
        if (name === 'CLOSE_ALL' && !window.confirm('Close all open positions on this MT5 account? This action cannot be undone.'))
            return;
        if (name === 'EMERGENCY_STOP' && !window.confirm('Emergency stop will disable new entries. Existing positions remain under the position-management system. Continue?'))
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
            // Stay on the current page and keep the user's selected account unchanged.
            // STOP pauses entries; the connector continues supervising existing positions.
            say('STOP was confirmed. New entries are disabled; existing positions remain under position management. You remain in control of account selection.', true);
        }
        else if (name === 'START')
            say('START was confirmed by the BOT command service and connector.', true);
        else if (name === 'CLOSE_ALL')
            say('CLOSE ALL was confirmed by the execution service. Check the latest broker position report.', true);
        else if (name === 'EMERGENCY_STOP')
            say('EMERGENCY STOP was confirmed. New entries are disabled; this command does not itself close open positions.', true);
        else
            say('RESET was confirmed by the execution service.', true);
    });
    const doLogout = () => run('logout', async () => {
        await logout();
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
    const refresh = () => run('refresh', async () => { const ok = await loadData(); if (ok)
        say('Information refreshed.', true);
    else
        say('Refresh was not completed. Check the error message.', false); });
    if (checking)
        return <div className="loading-screen"><Loader2 className="spin"/>Loading GOLD MOBILE EA...</div>;
    if (!authenticated)
        return <div className="app-frame"><Auth initialNotice={authNotice} onAuthed={() => { setAuthNotice(''); initialRoutePendingRef.current = true; setAuthenticated(true); setPage('activation'); }}/></div>;
    const telemetry = selected?.telemetry;
    const connected = Boolean(telemetry?.connected_to_broker ?? telemetry?.mt5_connected);
    const entriesEnabled = Boolean(telemetry?.entries_enabled ?? selected?.entries_allowed);
    const running = selected ? isAccountRunning(selected) : false;
    const botStatus = running
        ? (entriesEnabled ? 'RUNNING' : String(selected?.actual_state || 'STARTING').toUpperCase())
        : Boolean(selected && hasManagedPositions(selected))
            ? 'MANAGING POSITIONS'
            : 'STOPPED';
    const positionsCount = telemetry?.open_positions_count;
    const updateCredential = (key: keyof Credentials, value: string) => setCredentials(c => ({ ...c, [key]: value }));
    const renderAccountForm = (heading: string) => <div className="panel stack"><h2>{heading}</h2>
    <Field label="ACCOUNT LABEL" value={credentials.label} onChange={v => updateCredential('label', v)}/>
    <Field label="MT5 LOGIN ID" value={credentials.login} onChange={v => updateCredential('login', v)} inputMode="numeric" placeholder="Enter MT5 login ID"/>
    <Field label="BROKER SERVER" value={credentials.server} onChange={v => updateCredential('server', v)} placeholder="e.g. Exness-MT5Trial"/>
    <Field label="BROKER" value={credentials.broker} onChange={v => updateCredential('broker', v)}/>
    <Field label="GOLD SYMBOL" value={credentials.symbol} onChange={v => updateCredential('symbol', v)} placeholder="XAUUSD"/>
    <div className="field"><span>ACCOUNT TYPE</span><div className="segmented"><button type="button" className={accountMode === 'demo' ? 'selected' : ''} onClick={() => setAccountMode('demo')}>DEMO</button><button type="button" className={accountMode === 'live' ? 'selected' : ''} onClick={() => setAccountMode('live')}>REAL</button></div></div>
    {accountMode === 'live' && <Message text="You selected a real MT5 account. The BOT and connector must verify the broker-reported login, server and account mode before trading can start."/>}
    <Field label="MT5 TRADING PASSWORD" value={credentials.password} onChange={v => updateCredential('password', v)} secret placeholder="Enter MT5 trading password"/>
    <Button busy={busyAction === 'account'} disabled={Boolean(busyAction)} onClick={() => void createAccount()}>Save MT5 Account</Button>
    <p className="muted small">Your MT5 password is sent to the backend over HTTPS. It must be encrypted and must never be returned to the browser or stored in browser storage.</p>
  </div>;
    return <div className="app-frame">
    <header className="topbar"><div className="brand"><BrandMark /><b>GOLD MOBILE EA</b></div><div className="header-actions"><button className="round-icon" onClick={() => void refresh()} aria-label="Refresh" title="Refresh dashboard" disabled={Boolean(busyAction)}>{busyAction === 'refresh' ? <Loader2 className="spin" size={17}/> : <RotateCcw size={17}/>}</button><span className={`connection-dot ${connected ? 'on' : ''}`} title={connected ? 'MT5 connected' : 'MT5 disconnected'}><Zap size={17}/></span></div></header>
    <main className="main-content">
      {page === 'activation' && <section className="stack">
        <div className="page-heading"><Plug /><h1>Account Activation</h1></div>
        <p className="muted">Activate your license before connecting your MT5 account.</p>
        {error && <Message text={error}/>}{notice && <Message text={notice} ok={noticeOk}/>}
        <div className={`panel license-panel ${hasEntitlement ? 'active' : ''}`}>
          <div className="row"><span className="icon-bubble"><LockKeyhole /></span><div><h2>{hasEntitlement ? 'License Active' : 'Enter License Key'}</h2><p className="muted">{hasEntitlement ? `Your ${entitlement?.code || 'license'} is active.` : 'Enter your VIP key or trial key.'}</p></div></div>
          {hasEntitlement && <div className="license-meta"><span>STATUS</span><b>ACTIVE</b><span>LICENSE</span><b>{entitlement?.code || 'ACTIVE'}</b><span>EXPIRES</span><b>{formatTime(entitlement?.expires_at)}</b></div>}
          {hasEntitlement && String(entitlement?.code || '').trim().toUpperCase() === 'BOSSMODE01D' && entitlement?.trial_uses_remaining !== undefined && <div className="license-meta"><span>TRIAL USES REMAINING</span><b>{entitlement.trial_uses_remaining}</b></div>}
          {/* Always show the code field, including when another licence is active. */}
          <Field label={hasEntitlement ? 'ENTER ANOTHER LICENSE KEY' : 'LICENSE KEY'} value={license} onChange={setLicense} placeholder="Enter your license key"/>
          <Button busy={busyAction === 'license'} disabled={Boolean(busyAction)} onClick={() => void activateLicense()} icon={<KeyRound size={18}/>}>{hasEntitlement ? 'Activate Another Licence' : 'Activate / Continue'}</Button>
          <p className="muted small">Your licence is verified by the server. Only authorized licence codes can be activated. Activating another code does not erase your trial history.</p>
        </div>
        {hasEntitlement && <>
          <div className="row-between"><h2>MT5 Connection</h2><span className={`pill ${connected ? 'pill-green' : ''}`}>{connected ? 'CONNECTED' : 'NOT CONNECTED'}</span></div>
          {accounts.length > 0 && <div className="panel stack"><h3>Saved MT5 Accounts</h3>{accounts.map(a => <button type="button" key={a.id} className={`account-choice ${String(selected?.id) === String(a.id) ? 'selected' : ''} ${a.telemetry?.connected_to_broker ? 'connected' : ''}`} onClick={() => { setSelectedId(a.id); setPage('home'); }}><b>{a.label}</b><span>{a.mode.toUpperCase()} · {a.login}</span></button>)}<Button kind="outline" onClick={() => setShowCreate(v => !v)}>{showCreate ? 'Cancel' : 'Add another MT5 account'}</Button></div>}
          {(!selected || showCreate) && renderAccountForm(selected ? 'Add MT5 Account' : 'Connect MT5 Account')}
          {selected && !showCreate && <div className="panel stack"><h3>Selected MT5 Account</h3><Info label="LOGIN ID" value={selected.login}/><Info label="SERVER" value={selected.server}/><Info label="SYMBOL" value={selected.symbol}/><Info label="MODE" value={selected.mode.toUpperCase()}/><Info label="CONNECTION" value={connected ? 'CONNECTED' : 'WAITING FOR MT5'}/><p className="muted small">The BOT API allows password updates on an existing account. To change the MT5 login, server or symbol, register the correct account separately.</p><Field label="NEW MT5 PASSWORD" value={credentials.password} onChange={v => updateCredential('password', v)} secret placeholder="Enter new password"/><Button kind="outline" busy={busyAction === 'credentials'} disabled={Boolean(busyAction)} onClick={() => void saveCredentials()}>Update MT5 Password</Button></div>}
          <Button kind="outline" onClick={() => setPage('home')} icon={<House size={18}/>}>Open Dashboard</Button>
        </>}
      </section>}
      {page === 'home' && <section className="stack"><h1>Trading Dashboard</h1>
        {error && <Message text={error}/>}{notice && <Message text={notice} ok={noticeOk}/>}
        {!hasEntitlement && <Message text="Your licence is inactive. New trading cannot be started until an authorized licence is active. Existing positions should continue to be managed by the execution system."/>}
        <div className="metric-grid"><Metric label="MT5 Connection" value={!selected ? 'NO ACCOUNT' : loading ? 'CHECKING' : connected ? 'CONNECTED' : 'DISCONNECTED'} icon={<Plug />} good={connected}/><Metric label="Bot Status" value={!selected ? 'NO ACCOUNT' : botStatus} icon={<Bot />} good={entriesEnabled}/><Metric label="Balance" value={selected ? money(telemetry?.balance) : 'NO ACCOUNT'} icon={<Wallet />}/><Metric label="Equity" value={selected ? money(telemetry?.equity) : 'NO ACCOUNT'} icon={<TrendingUp />}/><Metric label="Open Positions" value={selected ? String(positionsCount ?? '—') : 'NO ACCOUNT'} icon={<Layers />} wide/></div>
        {accounts.length > 1 && <label className="field"><span>SELECT MT5 ACCOUNT</span><select value={selected?.id ?? ''} onChange={e => setSelectedId(e.target.value)}>{accounts.map(a => <option key={a.id} value={a.id}>{a.label} · {a.mode.toUpperCase()} · {a.login}</option>)}</select></label>}
        <div className="stack controls"><Button disabled={!selected || !hasEntitlement || running || Boolean(busyAction)} busy={busyAction === 'START'} onClick={() => void command('START')} icon={<Power size={19}/>}>Start Bot</Button><Button kind="outline" disabled={!selected || !running || Boolean(busyAction)} busy={busyAction === 'STOP'} onClick={() => void command('STOP')} icon={<Square size={18}/>}>Stop Bot</Button><Button kind="outline" disabled={!selected || !connected || Boolean(busyAction)} busy={busyAction === 'CLOSE_ALL'} onClick={() => void command('CLOSE_ALL')} icon={<Layers size={18}/>}>Close All Positions</Button><Button kind="danger" disabled={!selected || Boolean(busyAction)} busy={busyAction === 'EMERGENCY_STOP'} onClick={() => void command('EMERGENCY_STOP')} icon={<ShieldAlert size={18}/>}>Emergency Stop</Button><Button kind="outline" disabled={!selected || !hasEntitlement || Boolean(busyAction)} busy={busyAction === 'RESET'} onClick={() => void command('RESET')} icon={<RotateCcw size={18}/>}>Reset</Button></div>
        {newToken && <div className="token-panel"><b>One-time EA token</b><p>Copy this token and store it securely.</p><code>{newToken}</code><button className="text-button" onClick={() => { void navigator.clipboard?.writeText(newToken).then(() => say('Token copied.', true)).catch(() => say('Could not copy the token.')); }}>Copy token</button><button className="text-button" onClick={() => setNewToken('')}>Dismiss</button></div>}
        <div className="subtle-card"><div className="row-between"><b>Account Status</b><span className={`pill ${connected ? 'pill-green' : ''}`}>{selected?.actual_state || selected?.desired_state || 'NO ACCOUNT'}</span></div><p className="muted">{selected ? `${selected.broker} · ${selected.server} · ${selected.mode.toUpperCase()}` : 'No MT5 account connected'}</p><p className="muted small">Last update: {formatTime(telemetry?.updated_at || selected?.last_seen)}</p>{typeof telemetry?.age_seconds === 'number' && <p className="muted small">Telemetry age: {Math.max(0, Math.round(telemetry.age_seconds))} seconds</p>}</div>
      </section>}
      {page === 'settings' && <section className="stack"><h1>Settings</h1><div className="panel stack"><h3>ACCOUNT</h3><Info label="Email session" value="Authenticated"/><Info label="License" value={entitlement?.code || 'NONE'}/><Info label="License status" value={hasEntitlement ? 'ACTIVE' : 'INACTIVE'}/><Info label="Expiry" value={formatTime(entitlement?.expires_at)}/></div><PasswordChangeForm onChanged={handlePasswordChanged}/><div className="panel stack"><h3>MT5 ACCOUNT</h3><Info label="Login ID" value={selected?.login || '—'}/><Info label="Broker server" value={selected?.server || '—'}/><Info label="Mode" value={selected?.mode?.toUpperCase() || '—'}/></div><Button kind="outline" busy={busyAction === 'logout'} disabled={Boolean(busyAction)} onClick={() => void doLogout()} icon={<LogOut size={18}/>}>Sign Out</Button>{notice && <Message text={notice} ok={noticeOk}/>}</section>}
    </main>
    <nav className="bottom-nav"><button className={page === 'home' ? 'active' : ''} onClick={() => { if (selected && isAccountOperational(selected))
        setPage('home');
    else
        setPage('activation'); }}><House /><span>Home</span></button><button className={page === 'activation' ? 'active' : ''} onClick={() => setPage('activation')}><Plug /><span>Activation</span></button><button className={page === 'settings' ? 'active' : ''} onClick={() => setPage('settings')}><Settings /><span>Settings</span></button><div className="nav-brand">GOLD MOBILE EA</div></nav>
  </div>;
}


export default function App() {
    return <AppRenderBoundary><AppContent /></AppRenderBoundary>;
}
