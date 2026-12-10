import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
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
  ShieldAlert,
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

type CommandName =
  | 'START'
  | 'STOP'
  | 'CLOSE_ALL'
  | 'EMERGENCY_STOP'
  | 'RESET';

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
};

type Credentials = {
  label: string;
  login: string;
  server: string;
  broker: string;
  symbol: string;
  password: string;
};

const DEFAULT_CREDENTIALS: Credentials = {
  label: 'My MT5 Account',
  login: '',
  server: '',
  broker: 'Exness',
  symbol: 'XAUUSD',
  password: '',
};

/*
 * A bot is considered running only when the account's actual execution
 * state or its live entries telemetry confirms it.
 *
 * entries_allowed is deliberately excluded because permission to trade
 * does not prove that the bot is currently running.
 */
const isAccountRunning = (account: Account): boolean =>
  account.desired_state === 'RUNNING' ||
  account.actual_state === 'RUNNING' ||
  account.telemetry?.entries_enabled === true;

const money = (value: unknown): string => {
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

const formatTime = (value?: string | null): string => {
  if (!value) return '—';

  const date = new Date(value);

  return Number.isNaN(date.getTime())
    ? '—'
    : date.toLocaleString();
};

const getError = (error: unknown): string =>
  error instanceof Error
    ? error.message
    : 'Something went wrong. Please try again.';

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

function Field({
  label,
  value,
  onChange,
  type = 'text',
  placeholder = '',
  secret = false,
  inputMode,
  autoComplete,
  disabled = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  placeholder?: string;
  secret?: boolean;
  inputMode?: 'text' | 'email' | 'numeric';
  autoComplete?: string;
  disabled?: boolean;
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
          disabled={disabled}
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

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setMessage('');

    if (!currentPassword || !newPassword) {
      setMessage('Enter your current and new passwords.');
      return;
    }

    if (newPassword.length < 8) {
      setMessage('Your new password must contain at least 8 characters.');
      return;
    }

    if (newPassword === currentPassword) {
      setMessage('Your new password must differ from your current password.');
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

      clearAuthTokens();
      onChanged();
    } catch (error) {
      setMessage(getError(error));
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
          autoComplete="current-password"
        />

        <Field
          label="NEW PASSWORD"
          value={newPassword}
          onChange={setNewPassword}
          secret
          autoComplete="new-password"
        />

        <Field
          label="CONFIRM NEW PASSWORD"
          value={confirmPassword}
          onChange={setConfirmPassword}
          secret
          autoComplete="new-password"
        />

        {message && <Message text={message} />}

        <button className="btn primary" type="submit" disabled={busy}>
          {busy && <Loader2 className="spin" size={19} />}
          {busy ? 'Changing Password...' : 'Change Password'}
        </button>
      </form>
    </div>
  );
}

function Auth({
  onAuthed,
  initialNotice = '',
}: {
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

  const clearMessage = () => {
    setMessage('');
    setSuccess(false);
  };

  const acceptTokens = (result: any) => {
    if (
      typeof result?.access_token !== 'string' ||
      !result.access_token.trim() ||
      typeof result?.refresh_token !== 'string' ||
      !result.refresh_token.trim()
    ) {
      throw new Error(
        'The authentication server did not return a complete login session.'
      );
    }

    saveTokens(result.access_token, result.refresh_token);
    onAuthed();
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();

    if (busy) return;

    setBusy(true);
    clearMessage();

    const normalizedEmail = email.trim().toLowerCase();

    try {
      if (!normalizedEmail) {
        throw new Error('Enter your email address.');
      }

      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalizedEmail)) {
        throw new Error('Enter a valid email address.');
      }

      if (mode === 'login' || mode === 'register') {
        if (!password) {
          throw new Error('Enter your password.');
        }

        if (mode === 'register' && password.length < 8) {
          throw new Error('Password must contain at least 8 characters.');
        }

        const result = await api<any>(
          `/api/auth/${mode}`,
          'POST',
          {
            email: normalizedEmail,
            password,
          },
          false
        );

        if (result?.access_token && result?.refresh_token) {
          acceptTokens(result);
        } else if (mode === 'register') {
          setMode('verify');
          setMessage(
            result?.message ||
              'Your account was created. Check your email for the verification code.'
          );
          setSuccess(true);
        } else {
          throw new Error('The server did not return a login session.');
        }
      } else {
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

        acceptTokens(result);
      }
    } catch (error) {
      setMessage(getError(error));
      setSuccess(false);
    } finally {
      setBusy(false);
    }
  };

  const resendCode = async () => {
    if (resending || busy) return;

    const normalizedEmail = email.trim().toLowerCase();

    if (!normalizedEmail) {
      setMessage('Enter your email address first.');
      setSuccess(false);
      return;
    }

    setResending(true);
    clearMessage();

    try {
      await api(
        '/api/auth/verification/resend',
        'POST',
        { email: normalizedEmail },
        false
      );

      setMessage('A new verification code was requested. Check your email.');
      setSuccess(true);
    } catch (error) {
      setMessage(getError(error));
      setSuccess(false);
    } finally {
      setResending(false);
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

        <button className="btn primary" type="submit" disabled={busy}>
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
            disabled={resending || busy}
            onClick={() => void resendCode()}
          >
            {resending ? 'Requesting new code...' : 'Resend verification code'}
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

  const [credentials, setCredentials] =
    useState<Credentials>(DEFAULT_CREDENTIALS);

  // Prevent polling and manual refreshes from overlapping.
  const loadingRef = useRef(false);

  // Only the first successful login/session restoration controls the
  // initial route. Background polling must never redirect the user.
  const initialRoutePendingRef = useRef(false);

  const selected = useMemo(
    () =>
      accounts.find(
        (account) => String(account.id) === String(selectedId)
      ) ||
      accounts[0] ||
      null,
    [accounts, selectedId]
  );

  const hasEntitlement = Boolean(
    entitlement?.active && licenseUnlocked
  );

  const say = useCallback((text: string, ok = false) => {
    setNotice(text);
    setNoticeOk(ok);
  }, []);

  /*
   * Load account and licence information independently.
   *
   * On initial login only:
   * - A running account takes the user to the dashboard.
   * - No running account takes the user to activation.
   *
   * Normal polling and manual refresh do not change the current page.
   */
  const loadData = useCallback(async (): Promise<boolean> => {
    if (!authenticated || loadingRef.current) {
      return false;
    }

    loadingRef.current = true;
    setLoading(true);
    setError('');

    try {
      const [accountResult, licenceResult] = await Promise.allSettled([
        api<any>('/api/accounts'),
        api<Entitlement>('/api/licences/status'),
      ]);

      if (accountResult.status === 'rejected') {
        throw accountResult.reason;
      }

      const accountPayload = accountResult.value;

      const rows: Account[] = (
        Array.isArray(accountPayload?.accounts)
          ? accountPayload.accounts
          : []
      ).filter(
        (account: Account) =>
          account && !account.is_deleted && account.id !== undefined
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

      /*
       * If the licence-status request fails, account information can
       * still determine the initial route. We do not assume that a
       * licence is active when the server cannot confirm its status.
       */
      if (licenceResult.status === 'rejected') {
        setError(
          `Account information loaded, but license status could not be checked: ${getError(
            licenceResult.reason
          )}`
        );

        if (initialRoutePendingRef.current) {
          initialRoutePendingRef.current = false;

          const runningAccount = rows.find(isAccountRunning);

          if (runningAccount) {
            setSelectedId(runningAccount.id);
            setPage('home');
          } else {
            setPage('activation');
          }
        }

        return false;
      }

      const licence = licenceResult.value;

      setEntitlement(licence);

      if (licence?.active === true) {
        setLicenseUnlocked(true);
      } else {
        setLicenseUnlocked(false);
      }

      if (initialRoutePendingRef.current) {
        initialRoutePendingRef.current = false;

        const runningAccount = rows.find(isAccountRunning);

        if (runningAccount) {
          setSelectedId(runningAccount.id);
          setPage('home');
        } else {
          setPage('activation');
        }
      }

      return true;
    } catch (requestError) {
      setError(getError(requestError));

      /*
       * If account loading itself fails, there is no reliable account
       * state on which to base a dashboard redirect. Keep the user on
       * activation and let them refresh.
       */
      if (initialRoutePendingRef.current) {
        initialRoutePendingRef.current = false;
        setPage('activation');
      }

      return false;
    } finally {
      loadingRef.current = false;
      setLoading(false);
    }
  }, [authenticated]);

  /*
   * Restore an existing login session.
   * Mark the first account/licence load as responsible for routing.
   */
  useEffect(() => {
    let alive = true;

    (async () => {
      try {
        const valid = await restoreSession();

        if (alive) {
          if (valid) {
            initialRoutePendingRef.current = true;
          }

          setAuthenticated(valid);
        }
      } catch {
        if (alive) {
          setAuthenticated(false);
        }
      } finally {
        if (alive) {
          setChecking(false);
        }
      }
    })();

    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    if (authenticated) {
      void loadData();
    }
  }, [authenticated, loadData]);

  /*
   * Background polling updates information but does not decide which
   * page the user should see.
   */
  useEffect(() => {
    if (!authenticated) return;

    const interval = window.setInterval(() => {
      void loadData();
    }, 15000);

    return () => window.clearInterval(interval);
  }, [authenticated, loadData]);

  useEffect(() => {
    if (!selected) {
      setCredentials(DEFAULT_CREDENTIALS);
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

    setAccountMode(selected.mode || 'demo');
  }, [selected?.id]);

  const run = async (
    key: string,
    action: () => Promise<void>
  ) => {
    if (busyAction) return;

    setBusyAction(key);
    setNotice('');

    try {
      await action();
    } catch (actionError) {
      say(getError(actionError));
    } finally {
      setBusyAction('');
    }
  };

  /*
   * After a licence activation, inspect the real account states again.
   *
   * A running account opens the dashboard.
   * If no account is running, activation remains visible so the user
   * can use the same key or enter a different authorized key.
   *
   * The MT5 setup section remains available when the licence is active.
   */
  const navigateAfterEntitlement = async () => {
    const result = await api<any>('/api/accounts');

    const rows: Account[] = Array.isArray(result?.accounts)
      ? result.accounts.filter(
          (account: Account) =>
            account &&
            !account.is_deleted &&
            account.id !== undefined
        )
      : [];

    setAccounts(rows);

    const runningAccount = rows.find(isAccountRunning);

    if (runningAccount) {
      setSelectedId(runningAccount.id);
      setPage('home');
    } else {
      setSelectedId(rows[0]?.id ?? null);
      setPage('activation');
    }
  };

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

      if (result?.active !== true) {
        throw new Error(
          result?.error ||
            result?.message ||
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

      await navigateAfterEntitlement();

      say(
        `License ${result.code || code} was accepted by the server.`,
        true
      );
    });

  const createAccount = () =>
    run('account', async () => {
      if (!hasEntitlement) {
        throw new Error('Activate a license before connecting MT5.');
      }

      const login = credentials.login.trim();
      const server = credentials.server.trim();
      const password = credentials.password;

      if (!/^\d+$/.test(login)) {
        throw new Error('MT5 login ID must contain numbers only.');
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
        broker: credentials.broker.trim() || 'MT5',
        symbol: credentials.symbol.trim() || 'XAUUSD',
        mt5_password: password,
        mode: accountMode,
      });

      if (
        result?.account?.id === undefined &&
        result?.account_id === undefined
      ) {
        throw new Error(
          'The server did not return the newly created account ID.'
        );
      }

      const accountId = result.account?.id ?? result.account_id;

      setCredentials((current) => ({
        ...current,
        password: '',
      }));

      setShowCreate(false);

      await loadData();
      setSelectedId(accountId);

      say(
        'MT5 account registration was accepted. Waiting for the connector to connect and report its broker status.',
        true
      );
    });

  /*
   * BOT v5.7.0 permits password updates on an existing account.
   * Login, server, and symbol remain immutable for that record.
   */
  const saveCredentials = () =>
    run('credentials', async () => {
      if (!selected) {
        throw new Error('Select an MT5 account first.');
      }

      if (!credentials.password) {
        throw new Error(
          'Enter the new MT5 password. The BOT API requires a password for credential updates.'
        );
      }

      if (
        credentials.login.trim() !== String(selected.login) ||
        credentials.server.trim() !== selected.server ||
        credentials.symbol.trim() !== selected.symbol
      ) {
        throw new Error(
          'This account cannot be changed to a different login, server, or symbol. Register the correct MT5 account as a new account instead.'
        );
      }

      const result = await api<any>(
        `/api/accounts/${encodeURIComponent(String(selected.id))}/credentials`,
        'PUT',
        {
          mt5_password: credentials.password,
        }
      );

      if (result?.ok === false) {
        throw new Error(result.message || 'Password update failed.');
      }

      setCredentials((current) => ({
        ...current,
        password: '',
      }));

      await loadData();

      say('MT5 password update was accepted by the server.', true);
    });

  /*
   * Command IDs are opaque strings. Never convert them to numbers.
   */
  const waitForCommand = async (
    accountId: string | number,
    commandId: string
  ) => {
    for (let attempt = 0; attempt < 45; attempt += 1) {
      const status = await api<any>(
        `/api/accounts/${encodeURIComponent(
          String(accountId)
        )}/commands/${encodeURIComponent(commandId)}`
      );

      if (status?.status === 'DONE') {
        if (status.broker_confirmed !== true) {
          throw new Error(
            'The command was marked complete without broker confirmation.'
          );
        }

        if (status.result?.accepted === false) {
          throw new Error(
            status.result.reason ||
              'The execution server rejected the command.'
          );
        }

        return status;
      }

      if (
        status?.status === 'FAILED' ||
        status?.status === 'CANCELLED'
      ) {
        throw new Error(
          status.result?.message ||
            'The execution server failed to complete the command.'
        );
      }

      await new Promise<void>((resolve) => {
        window.setTimeout(resolve, 1000);
      });
    }

    throw new Error(
      'The command is still awaiting connector confirmation. Refresh the dashboard to check its latest status.'
    );
  };

  const command = (name: CommandName) =>
    run(name, async () => {
      if (!selected) {
        throw new Error('Connect an MT5 account first.');
      }

      if (
        (name === 'START' || name === 'RESET') &&
        !hasEntitlement
      ) {
        throw new Error(
          'An active license is required for this operation.'
        );
      }

      if (
        name === 'CLOSE_ALL' &&
        !window.confirm(
          'Close all open positions on this MT5 account? This action cannot be undone.'
        )
      ) {
        return;
      }

      if (
        name === 'EMERGENCY_STOP' &&
        !window.confirm(
          'Emergency stop will disable new entries. Existing positions remain under the position-management system. Continue?'
        )
      ) {
        return;
      }

      const accountId = selected.id;

      const result = await api<any>(
        `/api/accounts/${encodeURIComponent(String(accountId))}/commands`,
        'POST',
        {
          command: name,
          payload: {},
        }
      );

      const commandId = result?.command_id;

      if (
        typeof commandId !== 'string' ||
        !commandId.trim()
      ) {
        throw new Error(
          'The server did not return a valid command ID.'
        );
      }

      say(
        `${name.replace(/_/g, ' ')} submitted. Waiting for connector confirmation.`,
        false
      );

      await waitForCommand(accountId, commandId);

      /*
       * Reload the accounts after the broker/connector confirms the
       * command. Do not assume the command itself proves the new state.
       */
      const refreshed = await api<any>('/api/accounts');

      const rows: Account[] = Array.isArray(refreshed?.accounts)
        ? refreshed.accounts.filter(
            (account: Account) =>
              account &&
              !account.is_deleted &&
              account.id !== undefined
          )
        : [];

      setAccounts(rows);

      const runningAccounts = rows.filter(isAccountRunning);

      if (name === 'STOP') {
        if (runningAccounts.length > 0) {
          const nextAccount =
            runningAccounts.find(
              (account) =>
                String(account.id) !== String(accountId)
            ) || runningAccounts[0];

          setSelectedId(nextAccount.id);
          setPage('home');
        } else {
          setSelectedId(
            rows.find(
              (account) => String(account.id) === String(accountId)
            )?.id ?? rows[0]?.id ?? null
          );

          setPage('activation');
        }
      } else {
        const refreshedSelected = rows.find(
          (account) => String(account.id) === String(accountId)
        );

        if (refreshedSelected) {
          setSelectedId(refreshedSelected.id);
        }
      }

      /*
       * Refresh licence and account telemetry after the command.
       * This refresh does not perform initial-login routing.
       */
      await loadData();

      if (name === 'START') {
        say(
          'START was confirmed by the BOT command service and connector.',
          true
        );
      } else if (name === 'STOP') {
        if (runningAccounts.length > 0) {
          say(
            'STOP was confirmed. Another running MT5 account is now selected.',
            true
          );
        } else {
          say(
            'STOP was confirmed. No running MT5 account was found. The licence panel is now available.',
            true
          );
        }
      } else if (name === 'CLOSE_ALL') {
        say(
          'CLOSE ALL was confirmed by the execution service. Check the latest broker position report.',
          true
        );
      } else if (name === 'EMERGENCY_STOP') {
        say(
          'EMERGENCY STOP was confirmed. New entries are disabled; this command does not itself close open positions.',
          true
        );
      } else {
        say('RESET was confirmed by the execution service.', true);
      }
    });

  const doLogout = () =>
    run('logout', async () => {
      await logout();

      initialRoutePendingRef.current = false;

      setAuthenticated(false);
      setAccounts([]);
      setEntitlement(null);
      setLicenseUnlocked(false);
      setSelectedId(null);
      setPage('activation');
      setNotice('');
      setError('');
      setLicense('');
    });

  const handlePasswordChanged = () => {
    initialRoutePendingRef.current = false;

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

  const refresh = () =>
    run('refresh', async () => {
      const refreshed = await loadData();

      if (refreshed) {
        say('Information refreshed.', true);
      } else {
        say('Refresh was not completed. Check the error message.', false);
      }
    });

  if (checking) {
    return (
      <div className="loading-screen">
        <Loader2 className="spin" />
        Loading GOLD MOBILE EA...
      </div>
    );
  }

  if (!authenticated) {
    return (
      <div className="app-frame">
        <Auth
          initialNotice={authNotice}
          onAuthed={() => {
            setAuthNotice('');

            // The first account check after this login decides the page.
            initialRoutePendingRef.current = true;

            setAuthenticated(true);
            setPage('activation');
          }}
        />
      </div>
    );
  }

  const telemetry = selected?.telemetry;

  const connected = Boolean(
    telemetry?.connected_to_broker ??
      telemetry?.mt5_connected
  );

  const entriesEnabled = Boolean(
    telemetry?.entries_enabled ??
      selected?.entries_allowed
  );

  /*
   * Permission to trade is not proof of a running bot.
   */
  const running = selected ? isAccountRunning(selected) : false;

  const botStatus = running
    ? entriesEnabled
      ? 'RUNNING'
      : 'STARTING'
    : 'STOPPED';

  const positionsCount = telemetry?.open_positions_count;

  return (
    <div className="app-frame">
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
            disabled={Boolean(busyAction)}
          >
            {busyAction === 'refresh' ? (
              <Loader2 className="spin" size={17} />
            ) : (
              <RotateCcw size={17} />
            )}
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

              {hasEntitlement && (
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

                  <p className="muted small">
                    You can use your current licence again or enter another
                    authorized licence key below.
                  </p>
                </>
              )}

              <Field
                label={
                  hasEntitlement
                    ? 'ENTER ANOTHER LICENSE KEY'
                    : 'LICENSE KEY'
                }
                value={license}
                onChange={setLicense}
                placeholder={
                  hasEntitlement
                    ? 'Enter the same or another authorized license key'
                    : 'Enter your license key'
                }
              />

              <Button
                busy={busyAction === 'license'}
                disabled={Boolean(busyAction)}
                onClick={() => void activateLicense()}
                icon={<KeyRound size={18} />}
              >
                {hasEntitlement
                  ? 'Activate Another Licence'
                  : 'Activate / Continue'}
              </Button>

              <p className="muted small">
                Your licence is verified by the server. Only authorized
                licence codes can be activated.
              </p>
            </div>

            {hasEntitlement && (
              <>
                <div className="row-between">
                  <h2>MT5 Connection</h2>

                  <span className={`pill ${connected ? 'pill-green' : ''}`}>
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
                          account.telemetry?.connected_to_broker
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
                      {selected ? 'Add MT5 Account' : 'Connect MT5 Account'}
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
                        text="You selected a real MT5 account. The BOT and connector must verify the broker-reported login, server and account mode before trading can start."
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
                      disabled={Boolean(busyAction)}
                      onClick={() => void createAccount()}
                    >
                      Save MT5 Account
                    </Button>

                    <p className="muted small">
                      Your MT5 password is sent to the backend over HTTPS.
                      It must be encrypted and must never be returned to
                      the browser or stored in browser storage.
                    </p>
                  </div>
                )}

                {selected && !showCreate && (
                  <div className="panel stack">
                    <h3>Selected MT5 Account</h3>

                    <Info label="LOGIN ID" value={selected.login} />
                    <Info label="SERVER" value={selected.server} />
                    <Info label="SYMBOL" value={selected.symbol} />
                    <Info label="MODE" value={selected.mode.toUpperCase()} />
                    <Info
                      label="CONNECTION"
                      value={connected ? 'CONNECTED' : 'WAITING FOR MT5'}
                    />

                    <p className="muted small">
                      The BOT API allows password updates on an existing
                      account. To change the MT5 login, server or symbol,
                      register the correct account separately.
                    </p>

                    <Field
                      label="NEW MT5 PASSWORD"
                      value={credentials.password}
                      onChange={(value) =>
                        setCredentials((current) => ({
                          ...current,
                          password: value,
                        }))
                      }
                      secret
                      placeholder="Enter new password"
                    />

                    <Button
                      kind="outline"
                      busy={busyAction === 'credentials'}
                      disabled={Boolean(busyAction)}
                      onClick={() => void saveCredentials()}
                    >
                      Update MT5 Password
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

        {page === 'home' && (
          <section className="stack">
            <h1>Trading Dashboard</h1>

            {error && <Message text={error} />}
            {notice && <Message text={notice} ok={noticeOk} />}

            {!hasEntitlement && (
              <Message text="Your licence is inactive. New trading cannot be started until an authorized licence is active. Existing positions should continue to be managed by the execution system." />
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
                value={selected ? money(telemetry?.balance) : 'NO ACCOUNT'}
                icon={<Wallet />}
              />

              <Metric
                label="Equity"
                value={selected ? money(telemetry?.equity) : 'NO ACCOUNT'}
                icon={<TrendingUp />}
              />

              <Metric
                label="Open Positions"
                value={
                  selected
                    ? String(positionsCount ?? '—')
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
                  onChange={(event) => setSelectedId(event.target.value)}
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
                disabled={
                  !selected ||
                  !hasEntitlement ||
                  running ||
                  Boolean(busyAction)
                }
                busy={busyAction === 'START'}
                onClick={() => void command('START')}
                icon={<Power size={19} />}
              >
                Start Bot
              </Button>

              <Button
                kind="outline"
                disabled={
                  !selected ||
                  !running ||
                  Boolean(busyAction)
                }
                busy={busyAction === 'STOP'}
                onClick={() => void command('STOP')}
                icon={<Square size={18} />}
              >
                Stop Bot
              </Button>

              <Button
                kind="outline"
                disabled={
                  !selected ||
                  !connected ||
                  Boolean(busyAction)
                }
                busy={busyAction === 'CLOSE_ALL'}
                onClick={() => void command('CLOSE_ALL')}
                icon={<Layers size={18} />}
              >
                Close All Positions
              </Button>

              <Button
                kind="danger"
                disabled={!selected || Boolean(busyAction)}
                busy={busyAction === 'EMERGENCY_STOP'}
                onClick={() => void command('EMERGENCY_STOP')}
                icon={<ShieldAlert size={18} />}
              >
                Emergency Stop
              </Button>

              <Button
                kind="outline"
                disabled={
                  !selected ||
                  !hasEntitlement ||
                  Boolean(busyAction)
                }
                busy={busyAction === 'RESET'}
                onClick={() => void command('RESET')}
                icon={<RotateCcw size={18} />}
              >
                Reset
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
                    void navigator.clipboard
                      ?.writeText(newToken)
                      .then(() => say('Token copied.', true))
                      .catch(() => say('Could not copy the token.'));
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

                <span className={`pill ${connected ? 'pill-green' : ''}`}>
                  {selected?.desired_state || 'NO ACCOUNT'}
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

              {typeof telemetry?.age_seconds === 'number' && (
                <p className="muted small">
                  Telemetry age:{' '}
                  {Math.max(0, Math.round(telemetry.age_seconds))} seconds
                </p>
              )}
            </div>
          </section>
        )}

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
              disabled={Boolean(busyAction)}
              onClick={() => void doLogout()}
              icon={<LogOut size={18} />}
            >
              Sign Out
            </Button>

            {notice && <Message text={notice} ok={noticeOk} />}
          </section>
        )}
      </main>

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
