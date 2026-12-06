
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
  Monitor,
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
    floating_profit?: number;
    floating_pl?: number;
    profit?: number;
    open_positions_count?: number;
    entries_enabled?: boolean;
    updated_at?: string;
    connector_connected?: boolean;
    computer_connected?: boolean;
    computer_name?: string;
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

type Computer = {
  id: string | number;
  name?: string;
  status?: string;
  connected?: boolean;
  last_seen?: string | null;
  accounts?: number;
};

type ComputerStatus = {
  computers?: Computer[];
  connected?: boolean;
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

const formatTime = (value?: string | null) => {
  if (!value) return '—';

  const date = new Date(value);

  return Number.isNaN(date.getTime())
    ? '—'
    : date.toLocaleString();
};

const getError = (error: unknown) =>
  error instanceof Error
    ? error.message
    : 'Something went wrong. Please try again.';

const normalizeEmail = (value: string) =>
  value.trim().toLowerCase();

/* =========================================================
   GOLD MOBILE EA BRAND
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
   REUSABLE FORM FIELD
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
   REUSABLE BUTTON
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

    if (newPassword.length < 8) {
      setMessage('Your new password must contain at least 8 characters.');
      return;
    }

    if (newPassword === currentPassword) {
      setMessage('Your new password must be different from your current password.');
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
            Update the password used to sign in.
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

/* =========================================================
   AUTHENTICATION

   Supports:
   - Registration
   - Login
   - Email verification
   - Forgot password
   - Password reset
========================================================= */

type AuthMode =
  | 'login'
  | 'register'
  | 'verify'
  | 'forgot'
  | 'reset';

function Auth({
  onAuthed,
  initialNotice = '',
}: {
  onAuthed: () => void;
  initialNotice?: string;
}) {
  const [mode, setMode] = useState<AuthMode>('login');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [code, setCode] = useState('');

  const [resetToken, setResetToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(initialNotice);
  const [success, setSuccess] = useState(Boolean(initialNotice));

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const token = params.get('reset_token');

    if (token) {
      setResetToken(token);
      setMode('reset');
      window.history.replaceState(
        {},
        document.title,
        window.location.pathname
      );
    }
  }, []);

  const clearMessage = () => {
    setMessage('');
    setSuccess(false);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();

    setBusy(true);
    clearMessage();

    const normalizedEmail = normalizeEmail(email);

    try {
      if (mode === 'login' || mode === 'register') {
        if (!normalizedEmail) {
          throw new Error('Enter your email address.');
        }

        if (!password) {
          throw new Error('Enter your password.');
        }

        if (mode === 'register' && password.length < 8) {
          throw new Error('Password must contain at least 8 characters.');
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
          throw new Error('The server did not return a login session.');
        }
      }

      if (mode === 'verify') {
        if (!normalizedEmail || !code.trim()) {
          throw new Error('Enter your email and verification code.');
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

        if (!result.access_token) {
          throw new Error('Email verification did not return a login session.');
        }

        saveTokens(result.access_token, result.refresh_token);
        onAuthed();
      }

      if (mode === 'forgot') {
        if (!normalizedEmail) {
          throw new Error('Enter your registered email address.');
        }

        await api(
          '/api/auth/password-reset/request',
          'POST',
          { email: normalizedEmail },
          false
        );

        setMessage(
          'If an account exists for this email, password reset instructions have been sent.'
        );
        setSuccess(true);
      }

      if (mode === 'reset') {
        if (!resetToken) {
          throw new Error('The password reset link is invalid or incomplete.');
        }

        if (password.length < 8) {
          throw new Error('Your new password must contain at least 8 characters.');
        }

        if (password !== confirmPassword) {
          throw new Error('The new passwords do not match.');
        }

        await api(
          '/api/auth/password-reset/confirm',
          'POST',
          {
            token: resetToken,
            new_password: password,
          },
          false
        );

        setPassword('');
        setConfirmPassword('');
        setResetToken('');
        setMode('login');
        setMessage('Password reset successfully. Sign in with your new password.');
        setSuccess(true);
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
        : mode === 'verify'
          ? 'Verify Email'
          : mode === 'forgot'
            ? 'Forgot Password'
            : 'Reset Password';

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
        {mode !== 'reset' && (
          <Field
            label="EMAIL ADDRESS"
            value={email}
            onChange={setEmail}
            type="email"
            inputMode="email"
            placeholder="Enter your registered email"
            autoComplete="email"
          />
        )}

        {(mode === 'login' || mode === 'register' || mode === 'reset') && (
          <Field
            label={mode === 'reset' ? 'NEW PASSWORD' : 'PASSWORD'}
            value={password}
            onChange={setPassword}
            secret
            placeholder={
              mode === 'register'
                ? 'Create a password'
                : mode === 'reset'
                  ? 'Enter your new password'
                  : 'Enter your password'
            }
            autoComplete={
              mode === 'login' ? 'current-password' : 'new-password'
            }
          />
        )}

        {mode === 'reset' && (
          <Field
            label="CONFIRM NEW PASSWORD"
            value={confirmPassword}
            onChange={setConfirmPassword}
            secret
            autoComplete="new-password"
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

          {busy
            ? 'Please wait...'
            : mode === 'login'
              ? 'Sign In'
              : mode === 'register'
                ? 'Create Account'
                : mode === 'verify'
                  ? 'Verify Email'
                  : mode === 'forgot'
                    ? 'Send Reset Instructions'
                    : 'Reset Password'}
        </button>
      </form>

      {message && <Message text={message} ok={success} />}

      <div className="auth-links">
        {mode === 'login' && (
          <>
            <button
              type="button"
              onClick={() => {
                setMode('register');
                clearMessage();
              }}
            >
              New here? Create an account
            </button>

            <button
              type="button"
              onClick={() => {
                setMode('forgot');
                clearMessage();
              }}
            >
              Forgot your password?
            </button>
          </>
        )}

        {mode === 'verify' && (
          <button
            type="button"
            onClick={async () => {
              setBusy(true);
              clearMessage();

              try {
                await api(
                  '/api/auth/verification/resend',
                  'POST',
                  { email: normalizeEmail(email) },
                  false
                );

                setMessage('A new verification code was requested.');
                setSuccess(true);
              } catch (error) {
                setMessage(getError(error));
              } finally {
                setBusy(false);
              }
            }}
          >
            Resend verification code
          </button>
        )}

        {mode !== 'login' && (
          <button
            type="button"
            onClick={() => {
              setMode('login');
              setCode('');
              setPassword('');
              setConfirmPassword('');
              clearMessage();
            }}
          >
            Back to Sign In
          </button>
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

  const [computers, setComputers] = useState<Computer[]>([]);
  const [pairingCode, setPairingCode] = useState('');
  const [pairingExpiresAt, setPairingExpiresAt] = useState<string | null>(null);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [noticeOk, setNoticeOk] = useState(false);
  const [busyAction, setBusyAction] = useState('');

  const [authNotice, setAuthNotice] = useState('');
  const [license, setLicense] = useState('');

  const [showCreate, setShowCreate] = useState(false);

  const [accountMode, setAccountMode] = useState<'demo' | 'live'>('demo');
  const [liveTradingEnabled, setLiveTradingEnabled] = useState(false);
  const [liveTradingStatusKnown, setLiveTradingStatusKnown] = useState(false);

  const [credentials, setCredentials] = useState<Credentials>({
    label: 'My MT5 Account',
    login: '',
    server: '',
    broker: 'Exness',
    symbol: 'XAUUSD',
    password: '',
  });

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

  /* Keep account form synchronized with selection. */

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

    setAccountMode(selected.mode || 'demo');
  }, [selected?.id]);

  /* =======================================================
     LOAD ACCOUNTS, LICENCE AND CONNECTED COMPUTERS

     Backend contract:
     GET /api/accounts
     GET /api/licences/status
     GET /api/computers
  ======================================================= */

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
      setEntitlement(licenceResult);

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

      if (licenceResult.active) {
        setLicenseUnlocked(true);

        if (page === 'activation' && rows.length > 0) {
          setPage('home');
        }
      } else {
        setLicenseUnlocked(false);
        setPage('activation');
      }

      /* Computer status is supplementary.
         A computer-status failure must not hide account data. */

      try {
        const computerResult = await api<ComputerStatus>(
          '/api/computers'
        );

        setComputers(computerResult.computers || []);
      } catch {
        setComputers([]);
      }
    } catch (error) {
      setError(getError(error));
    } finally {
      setLoading(false);
    }
  }, [authenticated, page]);

  /* =======================================================
     RESTORE LOGIN SESSION
  ======================================================= */

  useEffect(() => {
    let alive = true;

    (async () => {
      try {
        const valid = await restoreSession();

        if (alive) {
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

  /* =======================================================
     LOAD INITIAL DATA
  ======================================================= */

  useEffect(() => {
    if (authenticated) {
      void loadData();
    }
  }, [authenticated, loadData]);

  /* =======================================================
     CHECK LIVE TRADING AUTHORIZATION
  ======================================================= */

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

  /* =======================================================
     AUTOMATIC DASHBOARD REFRESH
  ======================================================= */

  useEffect(() => {
    if (!authenticated) return;

    const interval = window.setInterval(() => {
      void loadData();
    }, 15000);

    return () => window.clearInterval(interval);
  }, [authenticated, loadData]);

  /* =======================================================
     ACTION RUNNER
  ======================================================= */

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

  /* =======================================================
     ACTIVATE LICENCE

     Accepted codes are validated by the server.
     The browser is not the licence authority.
  ======================================================= */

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

      say(
        `License ${result.code || code} was accepted by the server.`,
        true
      );

      setPage('home');
    });

  /* =======================================================
     CREATE MT5 ACCOUNT

     No EA token is created or displayed.
     Credentials are submitted to the secure backend.
  ======================================================= */

  const createAccount = () =>
    run('account', async () => {
      const login = credentials.login.trim();
      const server = credentials.server.trim();
      const password = credentials.password;

      if (!hasEntitlement) {
        throw new Error('Activate a license before connecting MT5.');
      }

      if (!/^\d+$/.test(login)) {
        throw new Error('MT5 login ID must contain numbers only.');
      }

      if (!server) {
        throw new Error('Enter your broker server.');
      }

      if (!password) {
        throw new Error('Enter your MT5 trading password.');
      }

      if (accountMode === 'live' && !liveTradingEnabled) {
        throw new Error('Live trading is not authorized by the backend.');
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
        'MT5 account submitted successfully. The Windows connector must connect before the account can trade.',
        true
      );
    });

  /* =======================================================
     UPDATE EXISTING MT5 ACCOUNT
  ======================================================= */

  const saveCredentials = () =>
    run('credentials', async () => {
      if (!selected) {
        throw new Error('Select an MT5 account first.');
      }

      const login = credentials.login.trim();
      const server = credentials.server.trim();
      const symbol = credentials.symbol.trim() || 'XAUUSD';

      if (!/^\d+$/.test(login)) {
        throw new Error('MT5 login ID must contain numbers only.');
      }

      if (!server) {
        throw new Error('Enter your broker server.');
      }

      const identityChanged =
        login !== String(selected.login) ||
        server !== selected.server;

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
          ? 'MT5 account details and password saved securely.'
          : 'MT5 account details saved securely.',
        true
      );
    });

  /* =======================================================
     GENERATE COMPUTER PAIRING CODE

     Backend contract:
     POST /api/computers/pairing-code

     The connector will redeem this code during enrollment.
     The code must be short-lived and single-use.
  ======================================================= */

  const generatePairingCode = () =>
    run('pair', async () => {
      const result = await api<any>(
        '/api/computers/pairing-code',
        'POST',
        {}
      );

      if (!result.code) {
        throw new Error('The server did not return a pairing code.');
      }

      setPairingCode(String(result.code));
      setPairingExpiresAt(result.expires_at || null);

      say(
        'Computer pairing code generated. Enter it in the Windows connector.',
        true
      );
    });

  /* =======================================================
     WAIT FOR ACCOUNT STATE

     This polls account telemetry. It does not assume that
     a queued command means the broker has completed it.
  ======================================================= */

  const waitForAccountState = async (
    accountId: string | number,
    expectedRunning: boolean
  ) => {
    for (let attempt = 0; attempt < 20; attempt += 1) {
      const response = await api<any>('/api/accounts');

      const account: Account | undefined = (
        response.accounts || []
      ).find(
        (item: Account) => String(item.id) === String(accountId)
      );

      if (account) {
        const telemetry = account.telemetry;
        const updatedAt = telemetry?.updated_at
          ? new Date(telemetry.updated_at).getTime()
          : 0;

        const fresh =
          updatedAt > 0 &&
          Number.isFinite(updatedAt) &&
          Date.now() - updatedAt <= 30000;

        const entriesMatch =
          typeof telemetry?.entries_enabled === 'boolean' &&
          telemetry.entries_enabled === expectedRunning;

        const stateMatch = expectedRunning
          ? account.desired_state === 'RUNNING'
          : account.desired_state === 'STOPPED';

        if (fresh && entriesMatch && stateMatch) {
          return account;
        }
      }

      await new Promise<void>((resolve) =>
        window.setTimeout(resolve, 1000)
      );
    }

    return null;
  };

  /* =======================================================
     START / STOP

     START requires active entitlement.
     STOP only disables new entries.
     STOP must not close existing positions.
  ======================================================= */

  const command = (name: 'START' | 'STOP') =>
    run(name, async () => {
      if (!selected) {
        throw new Error('Connect an MT5 account first.');
      }

      if (name === 'START' && !hasEntitlement) {
        throw new Error('An active license is required to start the bot.');
      }

      if (name === 'START' && !computers.some(
        (computer) => computer.connected || computer.status === 'ONLINE'
      )) {
        throw new Error(
          'No Windows connector is currently online. Connect your computer before starting the bot.'
        );
      }

      const result = await api<any>(
        `/api/accounts/${selected.id}/commands`,
        'POST',
        {
          command: name,
          payload: {},
        }
      );

      if (
        result.command_id === undefined ||
        result.command_id === null
      ) {
        throw new Error('The server did not return a command ID.');
      }

      say(
        `${name} command accepted by the server. Waiting for fresh connector and broker confirmation.`,
        true
      );

      const confirmed = await waitForAccountState(
        selected.id,
        name === 'START'
      );

      await loadData();

      if (!confirmed) {
        say(
          name === 'START'
            ? 'The START command was submitted, but fresh broker telemetry has not confirmed that entries are enabled. Do not assume the bot is running.'
            : 'The STOP command was submitted, but fresh broker telemetry has not confirmed that entries are disabled. Existing positions must remain under management.',
          false
        );

        return;
      }

      say(
        name === 'START'
          ? 'Bot start confirmed by fresh connector and broker telemetry.'
          : 'Bot stop confirmed. New entries are disabled; existing positions remain under position management.',
        true
      );
    });

  /* =======================================================
     LOGOUT
  ======================================================= */

  const doLogout = () =>
    run('logout', async () => {
      await logout();

      setAuthenticated(false);
      setAccounts([]);
      setComputers([]);
      setEntitlement(null);
      setLicenseUnlocked(false);
      setSelectedId(null);
      setPairingCode('');
      setPage('activation');
    });

  /* =======================================================
     PASSWORD CHANGE CALLBACK
  ======================================================= */

  const handlePasswordChanged = () => {
    setAuthNotice(
      'Your password was changed successfully. Sign in using your new password.'
    );

    setAccounts([]);
    setComputers([]);
    setEntitlement(null);
    setLicenseUnlocked(false);
    setSelectedId(null);
    setNotice('');
    setError('');
    setPage('activation');
    setAuthenticated(false);
  };

  /* =======================================================
     MANUAL REFRESH
  ======================================================= */

  const refresh = () =>
    run('refresh', async () => {
      await loadData();
      say('Information refreshed.', true);
    });

  /* =======================================================
     LOADING SCREEN
  ======================================================= */

  if (checking) {
    return (
      <div className="loading-screen">
        <Loader2 className="spin" />
        Loading GOLD MOBILE EA...
      </div>
    );
  }

  /* =======================================================
     AUTHENTICATION SCREEN
  ======================================================= */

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

  /* =======================================================
     DASHBOARD STATUS VALUES
  ======================================================= */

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

  const floatingProfit =
    telemetry?.floating_profit ??
    telemetry?.floating_pl ??
    telemetry?.profit;

  const connectedComputers = computers.filter(
    (computer) =>
      computer.connected || computer.status === 'ONLINE'
  );

  /* =======================================================
     MAIN APPLICATION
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
              Activate your license and connect your Windows computer.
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
                      : 'Enter your authorized VIP key or trial key.'}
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
                    Continue to Dashboard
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
                    Activate License
                  </Button>

                  <p className="muted small">
                    Your licence is verified by the server.
                    Only authorized licence codes can be activated.
                  </p>
                </>
              )}
            </div>

            {hasEntitlement && (
              <>
                {/* WINDOWS CONNECTOR */}

                <div className="panel stack">
                  <div className="row">
                    <span className="icon-bubble">
                      <Monitor />
                    </span>

                    <div>
                      <h3>WINDOWS CONNECTOR</h3>
                      <p className="muted small">
                        Your computer runs the Python trading engine locally through MT5.
                      </p>
                    </div>
                  </div>

                  <div className="info-row">
                    <span>CONNECTED COMPUTERS</span>
                    <b>{connectedComputers.length}</b>
                  </div>

                  {computers.length > 0 ? (
                    computers.map((computer) => (
                      <div className="account-choice" key={computer.id}>
                        <b>{computer.name || 'Windows Computer'}</b>
                        <span>
                          {computer.connected || computer.status === 'ONLINE'
                            ? 'ONLINE'
                            : 'OFFLINE'}
                        </span>
                        <span className="muted small">
                          Last seen: {formatTime(computer.last_seen)}
                        </span>
                      </div>
                    ))
                  ) : (
                    <p className="muted small">
                      No registered Windows connector is currently shown.
                    </p>
                  )}

                  <Button
                    kind="outline"
                    busy={busyAction === 'pair'}
                    onClick={() => void generatePairingCode()}
                    icon={<Monitor size={18} />}
                  >
                    Connect a Windows Computer
                  </Button>

                  {pairingCode && (
                    <div className="subtle-card">
                      <b>Computer Pairing Code</b>
                      <p className="muted small">
                        Enter this code in the Gold Scalper Windows connector.
                      </p>

                      <code>{pairingCode}</code>

                      <p className="muted small">
                        Expires: {formatTime(pairingExpiresAt)}
                      </p>

                      <button
                        className="text-button"
                        type="button"
                        onClick={() => {
                          void navigator.clipboard?.writeText(pairingCode);
                          say('Pairing code copied.', true);
                        }}
                      >
                        Copy pairing code
                      </button>
                    </div>
                  )}

                  <p className="muted small">
                    The Windows computer must be running and connected
                    for local trading execution. Broker-side protective
                    stop-loss and take-profit orders should remain at
                    the broker if the computer disconnects.
                  </p>
                </div>

                {/* MT5 ACCOUNTS */}

                <div className="row-between">
                  <h2>MT5 Accounts</h2>

                  <span
                    className={`pill ${connected ? 'pill-green' : ''}`}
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
                          className={accountMode === 'demo' ? 'selected' : ''}
                          onClick={() => setAccountMode('demo')}
                        >
                          DEMO
                        </button>

                        <button
                          type="button"
                          className={accountMode === 'live' ? 'selected' : ''}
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
                            ? 'Backend live-account authorization is enabled. The server must still validate the account and execution safeguards.'
                            : liveTradingStatusKnown
                              ? 'Live-account creation is disabled by the backend.'
                              : 'Live-account authorization could not be confirmed. The backend must authorize it before creation.'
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
                      Your MT5 credentials are submitted to the backend
                      for encrypted storage. They must never be exposed
                      in browser storage or returned in API responses.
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
                      Stop new entries before changing account credentials.
                      Existing positions must remain protected and managed.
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
              <Message text="Your license is inactive. New entries cannot be started." />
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
                label="Floating P/L"
                value={selected ? money(floatingProfit) : 'NO ACCOUNT'}
                icon={<TrendingUp />}
                profit={Number(floatingProfit) > 0}
                loss={Number(floatingProfit) < 0}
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

            {accounts.length > 0 && (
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
                      {account.label} · {account.mode.toUpperCase()} · {account.login}
                    </option>
                  ))}
                </select>
              </label>
            )}

            <div className="panel stack">
              <div className="row-between">
                <b>Windows Connector</b>

                <span
                  className={`pill ${
                    connectedComputers.length > 0 ? 'pill-green' : ''
                  }`}
                >
                  {connectedComputers.length > 0 ? 'ONLINE' : 'OFFLINE'}
                </span>
              </div>

              <p className="muted small">
                Connected computers: {connectedComputers.length}
              </p>

              {connectedComputers.map((computer) => (
                <Info
                  key={computer.id}
                  label="COMPUTER"
                  value={computer.name || 'Windows Computer'}
                />
              ))}

              {connectedComputers.length === 0 && (
                <p className="muted small">
                  Connect your Windows computer before starting trading.
                </p>
              )}

              <Button
                kind="outline"
                onClick={() => setPage('activation')}
                icon={<Monitor size={18} />}
              >
                Computer and Account Setup
              </Button>
            </div>

            <div className="stack controls">
              <Button
                disabled={
                  !selected ||
                  !hasEntitlement ||
                  running ||
                  connectedComputers.length === 0
                }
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

              <p className="muted small">
                STOP disables new entries. Existing positions must continue
                to be managed by the execution engine.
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

            {error && <Message text={error} />}
            {notice && <Message text={notice} ok={noticeOk} />}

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

            <div className="panel stack">
              <h3>WINDOWS CONNECTOR</h3>

              <Info
                label="Connected computers"
                value={String(connectedComputers.length)}
              />

              <Info
                label="Connector status"
                value={
                  connectedComputers.length > 0
                    ? 'ONLINE'
                    : 'OFFLINE'
                }
              />

              <Button
                kind="outline"
                onClick={() => setPage('activation')}
                icon={<Monitor size={18} />}
              >
                Manage Computer Connection
              </Button>
            </div>

            <PasswordChangeForm
              onChanged={handlePasswordChanged}
            />

            <div className="panel stack">
              <h3>SELECTED MT5 ACCOUNT</h3>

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

              <Info
                label="Symbol"
                value={selected?.symbol || '—'}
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
  profit = false,
  loss = false,
}: {
  label: string;
  value: string;
  icon: React.ReactNode;
  good?: boolean;
  wide?: boolean;
  profit?: boolean;
  loss?: boolean;
}) {
  const valueClass = [
    good ? 'good' : '',
    profit ? 'good' : '',
    loss ? 'loss' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div className={`metric ${wide ? 'wide' : ''}`}>
      <div className="metric-top">
        <span>{label}</span>
        {icon}
      </div>

      <b className={valueClass}>{value}</b>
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
