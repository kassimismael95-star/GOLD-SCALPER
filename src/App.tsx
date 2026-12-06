
import React, {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type FormEvent,
} from 'react';

import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  Eye,
  EyeOff,
  House,
  KeyRound,
  Layers,
  Loader2,
  LockKeyhole,
  LogOut,
  Plug,
  Power,
  RotateCcw,
  Settings,
  Square,
  TrendingUp,
  Wallet,
  Zap,
} from 'lucide-react';

import {
  api,
  clearAuthTokens,
  logout,
  restoreSession,
  saveTokens,
} from '@/lib/api';

import './index.css';

type Page = 'activation' | 'home' | 'settings';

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
  is_deleted?: boolean;
  last_seen?: string | null;
  telemetry?: {
    connected_to_broker?: boolean;
    balance?: number;
    equity?: number;
    open_positions_count?: number;
    entries_enabled?: boolean;
    updated_at?: string;
  };
};

type Entitlement = {
  active: boolean;
  code: string | null;
  expires_at: string | null;
  trial_uses?: number;
  trial_uses_remaining?: number;
};

type Credentials = {
  label: string;
  login: string;
  server: string;
  broker: string;
  symbol: string;
  password: string;
};

const money = (value: unknown) => {
  if (value === null || value === undefined || value === '') {
    return '—';
  }

  const number = Number(value);

  return Number.isFinite(number)
    ? number.toLocaleString(undefined, {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      })
    : '—';
};

const formatTime = (value?: string | null) =>
  value ? new Date(value).toLocaleString() : '—';

const getError = (error: unknown) =>
  error instanceof Error
    ? error.message
    : 'Something went wrong. Please try again.';

/* =========================================================
   GOLD MOBILE EA BRAND MARK
========================================================= */

function BrandMark() {
  return (
    <span className="brand-icon" aria-label="GOLD MOBILE EA logo">
      <svg
        viewBox="0 0 48 48"
        role="img"
        aria-hidden="true"
        width="30"
        height="30"
        fill="none"
      >
        <path
          d="M24 3.5 43 14.25v19.5L24 44.5 5 33.75v-19.5L24 3.5Z"
          fill="#123F68"
          stroke="#E6BD62"
          strokeWidth="2"
        />

        <path
          d="m13 29 7-10 5 6 4-5 6 9"
          stroke="#FFE3A0"
          strokeWidth="3"
          strokeLinecap="round"
          strokeLinejoin="round"
        />

        <path
          d="M13 34h22"
          stroke="#FFE3A0"
          strokeWidth="2.5"
          strokeLinecap="round"
        />

        <path
          d="m20 19 4-5 4 5"
          stroke="#E6BD62"
          strokeWidth="2.5"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    </span>
  );
}

/* =========================================================
   FORM FIELD
========================================================= */

function Field({
  label,
  value,
  onChange,
  type = 'text',
  placeholder = '',
  secret = false,
  inputMode,
  autoComplete,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  placeholder?: string;
  secret?: boolean;
  inputMode?: 'text' | 'email' | 'numeric';
  autoComplete?: string;
}) {
  const [visible, setVisible] = useState(false);

  return (
    <label className="field">
      <span>{label}</span>

      <div className="field-wrap">
        <input
          value={value}
          onChange={(event) => onChange(event.target.value)}
          type={secret ? (visible ? 'text' : 'password') : type}
          placeholder={placeholder}
          inputMode={inputMode}
          autoComplete={
            autoComplete || (secret ? 'new-password' : 'off')
          }
        />

        {secret && (
          <button
            type="button"
            className="eye"
            onClick={() => setVisible((current) => !current)}
            aria-label={visible ? 'Hide password' : 'Show password'}
          >
            {visible ? <EyeOff size={19} /> : <Eye size={19} />}
          </button>
        )}
      </div>
    </label>
  );
}

/* =========================================================
   MESSAGE
========================================================= */

function Message({
  text,
  ok = false,
}: {
  text: string;
  ok?: boolean;
}) {
  return (
    <div
      className={`message ${ok ? 'success' : 'error'}`}
      role={ok ? 'status' : 'alert'}
    >
      {ok ? <CheckCircle2 size={18} /> : <AlertTriangle size={18} />}
      <span>{text}</span>
    </div>
  );
}

/* =========================================================
   BUTTON
========================================================= */

function Button({
  children,
  onClick,
  kind = 'primary',
  busy = false,
  disabled = false,
  compact = false,
  icon,
}: {
  children: React.ReactNode;
  onClick?: () => void;
  kind?: 'primary' | 'outline' | 'danger';
  busy?: boolean;
  disabled?: boolean;
  compact?: boolean;
  icon?: React.ReactNode;
}) {
  return (
    <button
      type="button"
      className={`btn ${kind} ${compact ? 'compact' : ''}`}
      onClick={onClick}
      disabled={disabled || busy}
    >
      {busy ? <Loader2 className="spin" size={19} /> : icon}
      {children}
    </button>
  );
}

/* =========================================================
   AUTHENTICATED PASSWORD CHANGE
========================================================= */

function PasswordChangeForm({
  onChanged,
}: {
  onChanged: () => void;
}) {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [success, setSuccess] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();

    setMessage('');
    setSuccess(false);

    if (!currentPassword) {
      setMessage('Enter your current password.');
      return;
    }

    if (!newPassword) {
      setMessage('Enter your new password.');
      return;
    }

    if (newPassword.length < 8) {
      setMessage('Your new password must contain at least 8 characters.');
      return;
    }

    if (newPassword === currentPassword) {
      setMessage(
        'Your new password must be different from your current password.'
      );
      return;
    }

    if (newPassword !== confirmPassword) {
      setMessage('The new passwords do not match.');
      return;
    }

    setBusy(true);

    try {
      await api(
        '/api/auth/password/change',
        'POST',
        {
          current_password: currentPassword,
          new_password: newPassword,
        },
        true
      );

      /*
       * The backend changes the password and invalidates the
       * current session. Clear the local tokens and return to
       * the sign-in screen.
       */
      clearAuthTokens();
      onChanged();
    } catch (error) {
      setMessage(getError(error));
      setSuccess(false);
      setBusy(false);
    }
  };

  return (
    <div className="panel stack">
      <div className="row">
        <span className="icon-bubble">
          <LockKeyhole />
        </span>

        <div>
          <h3>CHANGE PASSWORD</h3>
          <p className="muted small">
            Update the password used to sign in to GOLD MOBILE EA.
          </p>
        </div>
      </div>

      <form onSubmit={submit} className="stack">
        <Field
          label="CURRENT PASSWORD"
          value={currentPassword}
          onChange={setCurrentPassword}
          secret
          placeholder="Enter your current password"
          autoComplete="current-password"
        />

        <Field
          label="NEW PASSWORD"
          value={newPassword}
          onChange={setNewPassword}
          secret
          placeholder="Enter your new password"
          autoComplete="new-password"
        />

        <Field
          label="CONFIRM NEW PASSWORD"
          value={confirmPassword}
          onChange={setConfirmPassword}
          secret
          placeholder="Enter your new password again"
          autoComplete="new-password"
        />

        <div className="subtle-card">
          <div className="row">
            <LockKeyhole size={19} />
            <b>Password security</b>
          </div>

          <p className="muted small">
            Your current password is verified by the server.
            Your new password must contain at least 8 characters.
            After changing it, you will need to sign in again.
          </p>
        </div>

        {message && <Message text={message} ok={success} />}

        <button
          className="btn primary"
          type="submit"
          disabled={busy}
        >
          {busy && <Loader2 className="spin" size={19} />}
          {busy ? 'Changing Password...' : 'Change Password'}
        </button>
      </form>
    </div>
  );
}

/* =========================================================
   AUTHENTICATION
========================================================= */

function Auth({
  onAuthed,
  initialNotice = '',
}: {
  onAuthed: () => void;
  initialNotice?: string;
}) {
  const [mode, setMode] = useState<
    'login' | 'register' | 'verify'
  >('login');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');

  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(initialNotice);
  const [success, setSuccess] = useState(Boolean(initialNotice));

  const clearMessage = () => {
    setMessage('');
    setSuccess(false);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();

    setBusy(true);
    clearMessage();

    const normalizedEmail = email.trim().toLowerCase();

    try {
      if (mode === 'login' || mode === 'register') {
        if (!normalizedEmail) {
          throw new Error('Enter your email address.');
        }

        if (!password) {
          throw new Error('Enter your password.');
        }

        if (mode === 'register' && password.length < 4) {
          throw new Error(
            'Password must contain at least 4 characters.'
          );
        }

        const result = await api<any>(
          `/api/auth/${mode === 'login' ? 'login' : 'register'}`,
          'POST',
          {
            email: normalizedEmail,
            password,
          },
          false
        );

        if (result.access_token) {
          saveTokens(result.access_token, result.refresh_token);
          onAuthed();
        } else if (mode === 'register') {
          setMode('verify');
          setMessage('Check your email for the verification code.');
          setSuccess(true);
        } else {
          throw new Error(
            'The server did not return a login session.'
          );
        }
      } else if (mode === 'verify') {
        if (!normalizedEmail) {
          throw new Error('Enter your email address.');
        }

        if (!code.trim()) {
          throw new Error('Enter the verification code.');
        }

        const result = await api<any>(
          '/api/auth/verify-email',
          'POST',
          {
            email: normalizedEmail,
            code: code.trim(),
          },
          false
        );

        saveTokens(result.access_token, result.refresh_token);
        onAuthed();
      }
    } catch (error) {
      setMessage(getError(error));
      setSuccess(false);
    } finally {
      setBusy(false);
    }
  };

  const title =
    mode === 'login'
      ? 'Welcome Back'
      : mode === 'register'
        ? 'Create Account'
        : 'Verify Email';

  return (
    <div className="auth-screen">
      <div className="brand">
        <BrandMark />
        <b>GOLD MOBILE EA</b>
      </div>

      <h1>{title}</h1>

      <p className="muted auth-sub">
        Secure access to your personal MT5 control panel.
      </p>

      <form onSubmit={submit} className="stack">
        <Field
          label="EMAIL ADDRESS"
          value={email}
          onChange={setEmail}
          type="email"
          inputMode="email"
          placeholder="Enter your registered email"
          autoComplete="email"
        />

        {(mode === 'login' || mode === 'register') && (
          <Field
            label="PASSWORD"
            value={password}
            onChange={setPassword}
            secret
            placeholder={
              mode === 'register'
                ? 'Create a password'
                : 'Enter your password'
            }
            autoComplete={
              mode === 'login' ? 'current-password' : 'new-password'
            }
          />
        )}

        {mode === 'verify' && (
          <Field
            label="VERIFICATION CODE"
            value={code}
            onChange={setCode}
            placeholder="Enter the code from your email"
            inputMode="numeric"
          />
        )}

        <button
          className="btn primary"
          type="submit"
          disabled={busy}
        >
          {busy && <Loader2 className="spin" size={19} />}

          {mode === 'login'
            ? 'Sign In'
            : mode === 'register'
              ? 'Create Account'
              : 'Verify Email'}
        </button>
      </form>

      {message && <Message text={message} ok={success} />}

      <div className="auth-links">
        {mode === 'login' && (
          <button
            type="button"
            onClick={() => {
              setMode('register');
              clearMessage();
            }}
          >
            New here? Create an account
          </button>
        )}

        {mode !== 'login' && (
          <button
            type="button"
            onClick={() => {
              setMode('login');
              setCode('');
              clearMessage();
            }}
          >
            Back to Sign In
          </button>
        )}

        {mode === 'verify' && (
          <button
            type="button"
            onClick={async () => {
              try {
                await api(
                  '/api/auth/verification/resend',
                  'POST',
                  { email: email.trim().toLowerCase() },
                  false
                );

                setMessage(
                  'A new verification code was requested.'
                );
                setSuccess(true);
              } catch (error) {
                setMessage(getError(error));
                setSuccess(false);
              }
            }}
          >
            Resend verification code
          </button>
        )}

        {mode === 'login' && (
          <p className="muted small">
            To change your password, sign in and open Settings.
          </p>
        )}
      </div>
    </div>
  );
}

/* =========================================================
   MAIN APPLICATION
========================================================= */

export default function App() {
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
  const [liveTradingEnabled, setLiveTradingEnabled] = useState(false);
  const [liveTradingStatusKnown, setLiveTradingStatusKnown] = useState(false);

  const [credentials, setCredentials] = useState<Credentials>(() => ({
    label: 'My MT5 Account',
    login: '',
    server: '',
    broker: 'Exness',
    symbol: 'XAUUSD',
    password: '',
  }));

  const selected = useMemo(
    () =>
      accounts.find(
        (account) => String(account.id) === String(selectedId)
      ) ||
      accounts[0] ||
      null,
    [accounts, selectedId]
  );

  useEffect(() => {
    if (!selected) {
      setCredentials((current) => ({
        ...current,
        login: '',
        server: '',
        symbol: 'XAUUSD',
        password: '',
      }));

      return;
    }

    setCredentials((current) => ({
      ...current,
      label: selected.label || 'My MT5 Account',
      login: String(selected.login || ''),
      server: selected.server || '',
      broker: selected.broker || 'Exness',
      symbol: selected.symbol || 'XAUUSD',
      password: '',
    }));
  }, [selected?.id]);

  const hasEntitlement = Boolean(
    entitlement?.active && licenseUnlocked
  );

  const say = useCallback((text: string, ok = false) => {
    setNotice(text);
    setNoticeOk(ok);
  }, []);

  const navigateAfterEntitlement = useCallback(async () => {
    try {
      const result = await api<any>('/api/accounts');

      const rows: Account[] = (result.accounts || []).filter(
        (account: Account) => !account.is_deleted
      );

      if (rows.length) {
        setSelectedId(rows[0].id);
        setPage('home');
      } else {
        setPage('activation');
      }
    } catch {
      setPage('activation');
    }
  }, []);

  const loadData = useCallback(async () => {
    if (!authenticated) return;

    setLoading(true);
    setError('');

    try {
      const [accountResult, licenceResult] = await Promise.all([
        api<any>('/api/accounts'),
        api<Entitlement>('/api/licences/status'),
      ]);

      const rows: Account[] = (accountResult.accounts || []).filter(
        (account: Account) => !account.is_deleted
      );

      setAccounts(rows);

      setSelectedId((current) => {
        if (
          current !== null &&
          rows.some(
            (account) => String(account.id) === String(current)
          )
        ) {
          return current;
        }

        return rows[0]?.id ?? null;
      });

      setEntitlement(licenceResult);

      if (licenceResult.active) {
        setLicenseUnlocked(true);

        const runningAccount = rows.find(
          (account) => account.desired_state === 'RUNNING'
        );

        if (runningAccount) {
          setSelectedId(runningAccount.id);
          setPage('home');
        }
      } else {
        setLicenseUnlocked(false);
        setPage('activation');
      }
    } catch (error) {
      setError(getError(error));
    } finally {
      setLoading(false);
    }
  }, [authenticated]);

  /* Restore saved login session */

  useEffect(() => {
    let alive = true;

    (async () => {
      try {
        const valid = await restoreSession();

        if (!alive) return;

        setAuthenticated(valid);
      } catch {
        if (!alive) return;

        setAuthenticated(false);
      } finally {
        if (alive) setChecking(false);
      }
    })();

    return () => {
      alive = false;
    };
  }, []);

  /* Initial account and licence loading */

  useEffect(() => {
    if (authenticated) {
      void loadData();
    }
  }, [authenticated, loadData]);

  /* Backend live trading authorization */

  useEffect(() => {
    if (!authenticated) return;

    let active = true;

    api<any>('/api/health/ready', 'GET', undefined, false)
      .then((result) => {
        if (!active) return;

        setLiveTradingEnabled(Boolean(result.live_trading_enabled));
        setLiveTradingStatusKnown(true);
      })
      .catch(() => {
        if (!active) return;

        setLiveTradingEnabled(false);
        setLiveTradingStatusKnown(false);
      });

    return () => {
      active = false;
    };
  }, [authenticated]);

  /* Automatic dashboard refresh */

  useEffect(() => {
    if (!authenticated) return;

    const interval = window.setInterval(() => {
      void loadData();
    }, 15000);

    return () => window.clearInterval(interval);
  }, [authenticated, loadData]);

  const run = async (
    key: string,
    action: () => Promise<void>
  ) => {
    setBusyAction(key);
    setNotice('');

    try {
      await action();
    } catch (error) {
      say(getError(error));
    } finally {
      setBusyAction('');
    }
  };

  /* Licence activation - backend remains authoritative */

  const activateLicense = () =>
    run('license', async () => {
      const code = license.trim().toUpperCase();

      if (!code) {
        throw new Error('Enter your license key.');
      }

      const result = await api<any>(
        '/api/licences/activate',
        'POST',
        { code }
      );

      if (result.active !== true) {
        throw new Error(
          result.error ||
            result.message ||
            'The server did not confirm an active license.'
        );
      }

      setLicense('');

      setEntitlement({
        active: true,
        code: result.code || code,
        expires_at: result.expires_at || null,
        trial_uses: result.trial_uses,
        trial_uses_remaining: result.trial_uses_remaining,
      });

      setLicenseUnlocked(true);

      await loadData();
      await navigateAfterEntitlement();

      say(
        `License ${result.code || code} was accepted by the server.`,
        true
      );
    });

  /* Create MT5 account */

  const createAccount = () =>
    run('account', async () => {
      const login = credentials.login.trim();
      const server = credentials.server.trim();
      const password = credentials.password;

      if (!hasEntitlement) {
        throw new Error(
          'Activate a license before connecting MT5.'
        );
      }

      if (!/^\d+$/.test(login)) {
        throw new Error(
          'MT5 login ID must contain numbers only.'
        );
      }

      if (!server) {
        throw new Error('Enter your broker server.');
      }

      if (!password) {
        throw new Error('Enter your MT5 trading password.');
      }

      const result = await api<any>('/api/accounts', 'POST', {
        label: credentials.label.trim() || 'My MT5 Account',
        login,
        server,
        broker: credentials.broker.trim() || 'Exness',
        symbol: credentials.symbol.trim() || 'XAUUSD',
        mt5_password: password,
        mode: accountMode,
      });

      if (result.ea_token) {
        setNewToken(result.ea_token);
      }

      if (
        result.account?.id !== undefined &&
        result.account?.id !== null
      ) {
        setSelectedId(result.account.id);
      }

      setCredentials((current) => ({
        ...current,
        password: '',
      }));

      setShowCreate(false);

      await loadData();

      say(
        'The MT5 account details were submitted to the backend.',
        true
      );
    });

  /* Update existing MT5 account credentials */

  const saveCredentials = () =>
    run('credentials', async () => {
      if (!selected) {
        throw new Error('Select an MT5 account first.');
      }

      const login = credentials.login.trim();
      const server = credentials.server.trim();
      const symbol = credentials.symbol.trim() || 'XAUUSD';

      const identityChanged =
        login !== String(selected.login) ||
        server !== selected.server;

      if (!/^\d+$/.test(login)) {
        throw new Error(
          'MT5 login ID must contain numbers only.'
        );
      }

      if (!server) {
        throw new Error('Enter your broker server.');
      }

      if (identityChanged && !credentials.password) {
        throw new Error(
          'Enter the MT5 password for the account you are connecting.'
        );
      }

      const result = await api<any>(
        `/api/accounts/${selected.id}/credentials`,
        'PUT',
        {
          login,
          server,
          broker: credentials.broker.trim() || 'Exness',
          symbol,
          mt5_password: credentials.password,
        }
      );

      setCredentials((current) => ({
        ...current,
        password: '',
      }));

      await loadData();

      say(
        result.password_updated
          ? 'MT5 account details and password saved securely. The account remains stopped until you start it again.'
          : 'MT5 account details saved securely. The account remains stopped until you start it again.',
        true
      );
    });

  /* Wait for execution server command acknowledgement */

  const waitForCommand = async (
    accountId: number,
    commandId: number
  ) => {
    for (let attempt = 0; attempt < 30; attempt += 1) {
      const status = await api<any>(
        `/api/accounts/${accountId}/commands/${commandId}`
      );

      if (status.status === 'DONE') {
        const result = status.result || {};

        if (result.accepted === false) {
          throw new Error(
            result.reason ||
              'The execution server rejected the command.'
          );
        }

        return status;
      }

      if (
        status.status === 'FAILED' ||
        status.status === 'CANCELLED'
      ) {
        throw new Error(
          'The execution server did not complete the command.'
        );
      }

      await new Promise<void>((resolve) =>
        window.setTimeout(resolve, 1000)
      );
    }

    throw new Error(
      'The execution server has not acknowledged the command yet.'
    );
  };

  /* Wait for a fresh broker heartbeat */

  const waitForEntriesState = async (
    accountId: number,
    enabled: boolean
  ) => {
    for (let attempt = 0; attempt < 15; attempt += 1) {
      const response = await api<any>('/api/accounts');

      const account = (response.accounts || []).find(
        (item: Account) => String(item.id) === String(accountId)
      );

      const telemetry = account?.telemetry;

      const updatedAt = telemetry?.updated_at
        ? new Date(telemetry.updated_at).getTime()
        : 0;

      const fresh =
        Number.isFinite(updatedAt) &&
        Date.now() - updatedAt <= 30000;

      if (
        account &&
        telemetry &&
        typeof telemetry.entries_enabled === 'boolean' &&
        fresh &&
        telemetry.entries_enabled === enabled
      ) {
        return account;
      }

      await new Promise<void>((resolve) =>
        window.setTimeout(resolve, 1000)
      );
    }

    return null;
  };

  /* Normal START and STOP commands only */

  const command = (name: 'START' | 'STOP') =>
    run(name, async () => {
      if (!selected) {
        throw new Error('Connect an MT5 account first.');
      }

      if (name === 'START' && !hasEntitlement) {
        throw new Error(
          'An active license is required to start the bot.'
        );
      }

      const result = await api<any>(
        `/api/accounts/${selected.id}/commands`,
        'POST',
        { command: name, payload: {} }
      );

      if (!Number.isInteger(Number(result.command_id))) {
        throw new Error(
          'The server did not return a command ID.'
        );
      }

      await loadData();

      const acknowledged = await waitForCommand(
        Number(selected.id),
        Number(result.command_id)
      );

      if (name === 'START') {
        const account = await waitForEntriesState(
          Number(selected.id),
          true
        );

        await loadData();

        if (!account) {
          say(
            'START was acknowledged, but the latest broker heartbeat has not confirmed entries are enabled. Check the account connection and live authorization.',
            false
          );

          return;
        }

        say(
          'START confirmed by the execution server and broker heartbeat.',
          true
        );
      } else {
        const account = await waitForEntriesState(
          Number(selected.id),
          false
        );

        await loadData();

        if (!account) {
          say(
            'STOP was acknowledged, but a fresh broker heartbeat has not yet confirmed entries are disabled. The server has set the account to STOPPED; check the execution connection.',
            false
          );

          return;
        }

        say(
          'STOP confirmed by the execution server and broker heartbeat. Existing positions remain under position management.',
          true
        );
      }

      return acknowledged;
    });

  /* Logout */

  const doLogout = () =>
    run('logout', async () => {
      await logout();

      setAuthenticated(false);
      setAccounts([]);
      setEntitlement(null);
      setLicenseUnlocked(false);
      setSelectedId(null);
      setPage('activation');
    });

  /* Password changed successfully */

  const handlePasswordChanged = () => {
    setAuthNotice(
      'Your password was changed successfully. Sign in using your new password.'
    );

    setAccounts([]);
    setEntitlement(null);
    setLicenseUnlocked(false);
    setSelectedId(null);
    setNotice('');
    setError('');
    setPage('activation');
    setAuthenticated(false);
  };

  /* Manual refresh */

  const refresh = () =>
    run('refresh', async () => {
      await loadData();
      say('Information refreshed.', true);
    });

  /* Loading screen */

  if (checking) {
    return (
      <div className="loading-screen">
        <Loader2 className="spin" />
        Loading GOLD MOBILE EA...
      </div>
    );
  }

  /* Authentication screen */

  if (!authenticated) {
    return (
      <div className="app-frame">
        <Auth
          initialNotice={authNotice}
          onAuthed={() => {
            setAuthNotice('');
            setAuthenticated(true);
            setPage('activation');
          }}
        />
      </div>
    );
  }

  const connected = Boolean(
    selected?.telemetry?.connected_to_broker &&
      selected?.actual_state !== 'STALE'
  );

  const entriesEnabled = Boolean(
    selected?.telemetry?.entries_enabled
  );

  const running = Boolean(
    selected?.desired_state === 'RUNNING' ||
      selected?.actual_state === 'RUNNING' ||
      entriesEnabled
  );

  const botStatus = running
    ? entriesEnabled
      ? 'RUNNING'
      : selected?.desired_state === 'RUNNING'
        ? 'STARTING'
        : 'STOPPING'
    : 'STOPPED';

  const telemetry = selected?.telemetry;

  /* =======================================================
     MAIN DASHBOARD
  ======================================================= */

  return (
    <div className="app-frame">

      {/* HEADER */}

      <header className="topbar">
        <div className="brand">
          <BrandMark />
          <b>GOLD MOBILE EA</b>
        </div>

        <div className="header-actions">
          <button
            className="round-icon"
            onClick={() => void refresh()}
            aria-label="Refresh"
            title="Refresh dashboard"
          >
            <RotateCcw size={17} />
          </button>

          <span
            className={`connection-dot ${connected ? 'on' : ''}`}
            title={connected ? 'MT5 connected' : 'MT5 disconnected'}
          >
            <Zap size={17} />
          </span>
        </div>
      </header>

      <main className="main-content">

        {/* =================================================
            ACTIVATION PAGE
        ================================================= */}

        {page === 'activation' && (
          <section className="stack">

            <div className="page-heading">
              <Plug />
              <h1>Account Activation</h1>
            </div>

            <p className="muted">
              Activate your license before connecting your MT5 account.
            </p>

            {error && <Message text={error} />}
            {notice && <Message text={notice} ok={noticeOk} />}

            <div
              className={`panel license-panel ${
                hasEntitlement ? 'active' : ''
              }`}
            >
              <div className="row">
                <span className="icon-bubble">
                  <LockKeyhole />
                </span>

                <div>
                  <h2>
                    {hasEntitlement
                      ? 'License Active'
                      : 'Enter License Key'}
                  </h2>

                  <p className="muted">
                    {hasEntitlement
                      ? `Your ${entitlement?.code || 'license'} is active.`
                      : 'Enter your VIP key or trial key.'}
                  </p>
                </div>
              </div>

              {hasEntitlement ? (
                <>
                  <div className="license-meta">
                    <span>STATUS</span>
                    <b>ACTIVE</b>

                    <span>LICENSE</span>
                    <b>{entitlement?.code || 'ACTIVE'}</b>

                    <span>EXPIRES</span>
                    <b>{formatTime(entitlement?.expires_at)}</b>
                  </div>

                  {entitlement?.trial_uses_remaining !== undefined && (
                    <div className="license-meta">
                      <span>TRIAL USES REMAINING</span>
                      <b>{entitlement.trial_uses_remaining}</b>
                    </div>
                  )}

                  <Button
                    onClick={() => setPage('home')}
                    icon={<CheckCircle2 size={18} />}
                  >
                    Continue to MT5 Setup
                  </Button>
                </>
              ) : (
                <>
                  <Field
                    label="LICENSE KEY"
                    value={license}
                    onChange={setLicense}
                    placeholder="Enter your license key"
                  />

                  <Button
                    busy={busyAction === 'license'}
                    onClick={() => void activateLicense()}
                    icon={<KeyRound size={18} />}
                  >
                    Activate / Continue
                  </Button>

                  <p className="muted small">
                    Your licence is verified securely by the licence server.
                    Only authorized licence codes can be activated.
                  </p>
                </>
              )}
            </div>

            {hasEntitlement && (
              <>
                <div className="row-between">
                  <h2>MT5 Connection</h2>

                  <span
                    className={`pill ${
                      connected ? 'pill-green' : ''
                    }`}
                  >
                    {connected ? 'CONNECTED' : 'NOT CONNECTED'}
                  </span>
                </div>

                {accounts.length > 0 && (
                  <div className="panel stack">
                    <h3>Saved MT5 Accounts</h3>

                    {accounts.map((account) => (
                      <button
                        type="button"
                        key={account.id}
                        className={`account-choice ${
                          String(selected?.id) === String(account.id)
                            ? 'selected'
                            : ''
                        } ${
                          account.telemetry?.connected_to_broker &&
                          account.actual_state !== 'STALE'
                            ? 'connected'
                            : ''
                        }`}
                        onClick={() => setSelectedId(account.id)}
                      >
                        <b>{account.label}</b>

                        <span>
                          {account.mode.toUpperCase()} · {account.login}
                        </span>
                      </button>
                    ))}

                    <Button
                      kind="outline"
                      onClick={() => setShowCreate((value) => !value)}
                    >
                      {showCreate
                        ? 'Cancel'
                        : 'Add another MT5 account'}
                    </Button>
                  </div>
                )}

                {(!selected || showCreate) && (
                  <div className="panel stack">
                    <h2>
                      {selected
                        ? 'Add MT5 Account'
                        : 'Connect MT5 Account'}
                    </h2>

                    <Field
                      label="ACCOUNT LABEL"
                      value={credentials.label}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          label: value,
                        }))
                      }
                    />

                    <Field
                      label="MT5 LOGIN ID"
                      value={credentials.login}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          login: value,
                        }))
                      }
                      inputMode="numeric"
                      placeholder="Enter MT5 login ID"
                    />

                    <Field
                      label="BROKER SERVER"
                      value={credentials.server}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          server: value,
                        }))
                      }
                      placeholder="e.g. Exness-MT5Trial"
                    />

                    <Field
                      label="BROKER"
                      value={credentials.broker}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          broker: value,
                        }))
                      }
                    />

                    <Field
                      label="GOLD SYMBOL"
                      value={credentials.symbol}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          symbol: value,
                        }))
                      }
                      placeholder="XAUUSD"
                    />

                    <div className="field">
                      <span>ACCOUNT TYPE</span>

                      <div className="segmented">
                        <button
                          type="button"
                          className={
                            accountMode === 'demo' ? 'selected' : ''
                          }
                          onClick={() => setAccountMode('demo')}
                        >
                          DEMO
                        </button>

                        <button
                          type="button"
                          className={
                            accountMode === 'live' ? 'selected' : ''
                          }
                          onClick={() => setAccountMode('live')}
                        >
                          REAL
                        </button>
                      </div>
                    </div>

                    {accountMode === 'live' && (
                      <Message
                        text={
                          liveTradingEnabled
                            ? 'Live-account authorization is enabled on the backend. The MT5 broker login and real-account terminal must still be verified.'
                            : liveTradingStatusKnown
                              ? 'Live-account creation is disabled on the Render backend. Enable live trading only after confirming the live execution safeguards.'
                              : 'Checking the backend live-trading authorization. If unavailable, the server will reject real-account creation until authorization is enabled.'
                        }
                        ok={liveTradingEnabled}
                      />
                    )}

                    <Field
                      label="MT5 TRADING PASSWORD"
                      value={credentials.password}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          password: value,
                        }))
                      }
                      secret
                      placeholder="Enter MT5 trading password"
                    />

                    <Button
                      busy={busyAction === 'account'}
                      onClick={() => void createAccount()}
                    >
                      Save MT5 Account
                    </Button>

                    <p className="muted small">
                      Your MT5 account details are saved to your
                      signed-in account on the server. Your password
                      is encrypted and is never returned to the browser
                      or saved in browser storage.
                    </p>
                  </div>
                )}

                {selected && !showCreate && (
                  <div className="panel stack">
                    <h3>Selected MT5 Account</h3>

                    <Info label="LOGIN ID" value={selected.login} />
                    <Info label="SERVER" value={selected.server} />
                    <Info label="SYMBOL" value={selected.symbol} />

                    <Info
                      label="MODE"
                      value={selected.mode.toUpperCase()}
                    />

                    <Info
                      label="CONNECTION"
                      value={
                        connected ? 'CONNECTED' : 'WAITING FOR MT5'
                      }
                    />

                    <Field
                      label="LOGIN ID"
                      value={credentials.login}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          login: value,
                        }))
                      }
                      inputMode="numeric"
                      placeholder="MT5 login ID"
                    />

                    <Field
                      label="BROKER SERVER"
                      value={credentials.server}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          server: value,
                        }))
                      }
                      placeholder="Exact MT5 server name"
                    />

                    <Field
                      label="BROKER"
                      value={credentials.broker}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          broker: value,
                        }))
                      }
                      placeholder="Broker name"
                    />

                    <Field
                      label="GOLD SYMBOL"
                      value={credentials.symbol}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          symbol: value,
                        }))
                      }
                      placeholder="XAUUSD"
                    />

                    <Field
                      label="MT5 PASSWORD (OPTIONAL)"
                      value={credentials.password}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          password: value,
                        }))
                      }
                      secret
                      placeholder="Leave blank to keep current password"
                    />

                    <p className="muted small">
                      Stop the bot first. If the account has open
                      positions, wait until the broker confirms the
                      account is flat before changing its login or
                      server. Updating credentials never closes trades.
                    </p>

                    <Button
                      kind="outline"
                      busy={busyAction === 'credentials'}
                      onClick={() => void saveCredentials()}
                    >
                      Update Credentials
                    </Button>
                  </div>
                )}

                <Button
                  kind="outline"
                  onClick={() => setPage('home')}
                  icon={<House size={18} />}
                >
                  Open Dashboard
                </Button>
              </>
            )}
          </section>
        )}

        {/* =================================================
            HOME DASHBOARD
        ================================================= */}

        {page === 'home' && (
          <section className="stack">
            <h1>Trading Dashboard</h1>

            {error && <Message text={error} />}
            {notice && <Message text={notice} ok={noticeOk} />}

            {!hasEntitlement && (
              <Message text="Activate your license before using the trading controls." />
            )}

            <div className="metric-grid">
              <Metric
                label="MT5 Connection"
                value={
                  !selected
                    ? 'NO ACCOUNT'
                    : loading
                      ? 'CHECKING'
                      : connected
                        ? 'CONNECTED'
                        : 'DISCONNECTED'
                }
                icon={<Plug />}
                good={connected}
              />

              <Metric
                label="Bot Status"
                value={!selected ? 'NO ACCOUNT' : botStatus}
                icon={<Bot />}
                good={entriesEnabled}
              />

              <Metric
                label="Balance"
                value={
                  selected ? money(telemetry?.balance) : 'NO ACCOUNT'
                }
                icon={<Wallet />}
              />

              <Metric
                label="Equity"
                value={
                  selected ? money(telemetry?.equity) : 'NO ACCOUNT'
                }
                icon={<TrendingUp />}
              />

              <Metric
                label="Open Positions"
                value={
                  selected
                    ? String(telemetry?.open_positions_count ?? '—')
                    : 'NO ACCOUNT'
                }
                icon={<Layers />}
                wide
              />
            </div>

            {accounts.length > 1 && (
              <label className="field">
                <span>SELECT MT5 ACCOUNT</span>

                <select
                  value={selected?.id ?? ''}
                  onChange={(event) =>
                    setSelectedId(event.target.value)
                  }
                >
                  {accounts.map((account) => (
                    <option key={account.id} value={account.id}>
                      {account.label} · {account.mode.toUpperCase()} ·{' '}
                      {account.login}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <div className="stack controls">
              <Button
                disabled={!selected || !hasEntitlement || running}
                busy={busyAction === 'START'}
                onClick={() => void command('START')}
                icon={<Power size={19} />}
              >
                Start Bot
              </Button>

              <Button
                kind="outline"
                disabled={!selected || !running}
                busy={busyAction === 'STOP'}
                onClick={() => void command('STOP')}
                icon={<Square size={18} />}
              >
                Stop Bot
              </Button>
            </div>

            {newToken && (
              <div className="token-panel">
                <b>One-time EA token</b>

                <p>Copy this token and store it securely.</p>

                <code>{newToken}</code>

                <button
                  className="text-button"
                  onClick={() => {
                    void navigator.clipboard?.writeText(newToken);
                    say('Token copied.', true);
                  }}
                >
                  Copy token
                </button>

                <button
                  className="text-button"
                  onClick={() => setNewToken('')}
                >
                  Dismiss
                </button>
              </div>
            )}

            <div className="subtle-card">
              <div className="row-between">
                <b>Account Status</b>

                <span
                  className={`pill ${connected ? 'pill-green' : ''}`}
                >
                  {selected?.actual_state || 'NO ACCOUNT'}
                </span>
              </div>

              <p className="muted">
                {selected
                  ? `${selected.broker} · ${selected.server} · ${selected.mode.toUpperCase()}`
                  : 'No MT5 account connected'}
              </p>

              <p className="muted small">
                Last update:{' '}
                {formatTime(
                  telemetry?.updated_at || selected?.last_seen
                )}
              </p>
            </div>
          </section>
        )}

        {/* =================================================
            SETTINGS
        ================================================= */}

        {page === 'settings' && (
          <section className="stack">
            <h1>Settings</h1>

            <div className="panel stack">
              <h3>ACCOUNT</h3>

              <Info label="Email session" value="Authenticated" />

              <Info
                label="License"
                value={entitlement?.code || 'NONE'}
              />

              <Info
                label="License status"
                value={hasEntitlement ? 'ACTIVE' : 'INACTIVE'}
              />

              <Info
                label="Expiry"
                value={formatTime(entitlement?.expires_at)}
              />
            </div>

            <PasswordChangeForm
              onChanged={handlePasswordChanged}
            />

            <div className="panel stack">
              <h3>MT5 ACCOUNT</h3>

              <Info
                label="Login ID"
                value={selected?.login || '—'}
              />

              <Info
                label="Broker server"
                value={selected?.server || '—'}
              />

              <Info
                label="Mode"
                value={selected?.mode?.toUpperCase() || '—'}
              />
            </div>

            <Button
              kind="outline"
              busy={busyAction === 'logout'}
              onClick={() => void doLogout()}
              icon={<LogOut size={18} />}
            >
              Sign Out
            </Button>

            {notice && <Message text={notice} ok={noticeOk} />}
          </section>
        )}
      </main>

      {/* =====================================================
          BOTTOM NAVIGATION
      ===================================================== */}

      <nav className="bottom-nav">
        <button
          className={page === 'home' ? 'active' : ''}
          onClick={() => setPage('home')}
        >
          <House />
          <span>Home</span>
        </button>

        <button
          className={page === 'activation' ? 'active' : ''}
          onClick={() => setPage('activation')}
        >
          <Plug />
          <span>Activation</span>
        </button>

        <button
          className={page === 'settings' ? 'active' : ''}
          onClick={() => setPage('settings')}
        >
          <Settings />
          <span>Settings</span>
        </button>

        <div className="nav-brand">GOLD MOBILE EA</div>
      </nav>
    </div>
  );
}

/* =========================================================
   DASHBOARD METRIC
========================================================= */

function Metric({
  label,
  value,
  icon,
  good = false,
  wide = false,
}: {
  label: string;
  value: string;
  icon: React.ReactNode;
  good?: boolean;
  wide?: boolean;
}) {
  return (
    <div className={`metric ${wide ? 'wide' : ''}`}>
      <div className="metric-top">
        <span>{label}</span>
        {icon}
      </div>

      <b className={good ? 'good' : ''}>{value}</b>
    </div>
  );
}

/* =========================================================
   INFORMATION ROW
========================================================= */

function Info({
  label,
  value,
}: {
  label: string;
  value: string;
}) {
  return (
    <div className="info-row">
      <span>{label}</span>
      <b>{value}</b>
    </div>
  );
}
