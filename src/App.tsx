import {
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
  Gem,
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

import { api, logout, restoreSession, saveTokens } from '@/lib/api';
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
  paid_subscription_active?: boolean;
};

type SubscriptionPlan = {
  plan_code: 'PLAN_15D' | 'PLAN_33D' | 'PLAN_70D';
  amount: number;
  currency: string;
  duration_days: number;
};

type Credentials = {
  label: string;
  login: string;
  server: string;
  broker: string;
  symbol: string;
  password: string;
};

const VALID_LICENSES = [
  'BOSSMODE98',
  'BOSSMODE99',
  'BOSSMODE01D',
  'BOSSMODE30D',
];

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

function Field({
  label,
  value,
  onChange,
  type = 'text',
  placeholder = '',
  secret = false,
  inputMode,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  placeholder?: string;
  secret?: boolean;
  inputMode?: 'text' | 'email' | 'numeric';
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
          autoComplete={secret ? 'new-password' : 'off'}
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

function Auth({ onAuthed }: { onAuthed: () => void }) {
  const [mode, setMode] = useState<
    'login' | 'register' | 'verify' | 'reset' | 'resetConfirm'
  >('login');

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [success, setSuccess] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();

    setBusy(true);
    setMessage('');
    setSuccess(false);

    const normalizedEmail = email.trim().toLowerCase();

    try {
      if (mode === 'login' || mode === 'register') {
        if (mode === 'register' && password.length < 4) {
          throw new Error('Password must contain at least 4 characters.');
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
      } else if (mode === 'verify') {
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
      } else if (mode === 'reset') {
        await api(
          '/api/auth/password-reset/request',
          'POST',
          { email: normalizedEmail },
          false
        );

        setMode('resetConfirm');
        setMessage('If the account exists, a reset code has been sent.');
        setSuccess(true);
      } else {
        await api(
          '/api/auth/password-reset/confirm',
          'POST',
          {
            email: normalizedEmail,
            code: code.trim(),
            new_password: password,
          },
          false
        );

        setMode('login');
        setMessage('Password reset. You can now sign in.');
        setSuccess(true);
      }
    } catch (error) {
      setMessage(getError(error));
    } finally {
      setBusy(false);
    }
  };

  const title =
    mode === 'login'
      ? 'Sign In'
      : mode === 'register'
        ? 'Create Account'
        : mode === 'verify'
          ? 'Verify Email'
          : mode === 'reset'
            ? 'Reset Password'
            : 'Confirm Password Reset';

  return (
    <div className="auth-screen">
      <div className="brand">
        <span className="brand-icon">
          <Gem />
        </span>
        <b>GOLD MOBILE EA</b>
      </div>

      <h1>{title}</h1>
      <p className="muted auth-sub">
        Secure access to your personal MT5 control panel.
      </p>

      <form onSubmit={submit} className="stack">
        <Field
          label="EMAIL"
          value={email}
          onChange={setEmail}
          type="email"
          inputMode="email"
          placeholder="Enter your email"
        />

        {(mode === 'login' ||
          mode === 'register' ||
          mode === 'resetConfirm') && (
          <Field
            label="PASSWORD"
            value={password}
            onChange={setPassword}
            secret
            placeholder="At least 4 characters"
          />
        )}

        {(mode === 'verify' || mode === 'resetConfirm') && (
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
              : mode === 'verify'
                ? 'Verify Email'
                : mode === 'reset'
                  ? 'Send Reset Code'
                  : 'Reset Password'}
        </button>
      </form>

      {message && <Message text={message} ok={success} />}

      <div className="auth-links">
        {mode === 'login' && (
          <>
            <button onClick={() => setMode('register')}>
              New here? Create an account
            </button>
            <button onClick={() => setMode('reset')}>
              Forgot password?
            </button>
          </>
        )}

        {mode !== 'login' && (
          <button
            onClick={() => {
              setMode('login');
              setMessage('');
            }}
          >
            Back to Sign In
          </button>
        )}

        {mode === 'verify' && (
          <button
            onClick={async () => {
              try {
                await api(
                  '/api/auth/verification/resend',
                  'POST',
                  { email: email.trim().toLowerCase() },
                  false
                );

                setMessage('A new verification code was requested.');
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
      </div>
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

  const [paymentMethod, setPaymentMethod] = useState<
    'CHECKOUT' | 'UGANDA_MOBILE_MONEY'
  >('CHECKOUT');
  const [mobileNetwork, setMobileNetwork] = useState<'MTN' | 'AIRTEL'>('MTN');
  const [mobileNumber, setMobileNumber] = useState('');
  const [momoQuote, setMomoQuote] = useState<{
    charge_amount: number;
    charge_currency: string;
    fx_rate: string;
  } | null>(null);
  const [momoQuoteError, setMomoQuoteError] = useState('');
  const [pendingPaymentRef, setPendingPaymentRef] = useState('');
  const [paymentWaiting, setPaymentWaiting] = useState(false);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [noticeOk, setNoticeOk] = useState(false);
  const [busyAction, setBusyAction] = useState('');

  const [license, setLicense] = useState('');
  const [availablePlans, setAvailablePlans] = useState<SubscriptionPlan[]>([]);
  const [selectedPlanCode, setSelectedPlanCode] =
    useState<SubscriptionPlan['plan_code']>('PLAN_15D');
  const [showPlanSelection, setShowPlanSelection] = useState(false);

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

  const hasEntitlement = Boolean(entitlement?.active && licenseUnlocked);

  const say = useCallback((text: string, ok = false) => {
    setNotice(text);
    setNoticeOk(ok);
  }, []);

  const openPaidPlanSelection = useCallback(async () => {
    try {
      const result = await api<any>(
        '/api/licences/activate',
        'POST',
        { code: 'BOSSMODE30D' }
      );

      if (result.requires_plan_selection && Array.isArray(result.plans)) {
        const plans = result.plans.filter((plan: SubscriptionPlan) =>
          ['PLAN_15D', 'PLAN_33D', 'PLAN_70D'].includes(plan.plan_code)
        );

        if (plans.length) {
          setAvailablePlans(plans);
          setSelectedPlanCode(plans[0].plan_code);
          setShowPlanSelection(true);
          setLicenseUnlocked(false);
          setPage('activation');
          return;
        }
      }

      if (result.active) {
        setEntitlement((current) => ({
          ...(current || { active: false, code: null, expires_at: null }),
          active: true,
          code: result.code || 'BOSSMODE30D',
          expires_at: result.expires_at || null,
        }));

        setLicenseUnlocked(true);
        setShowPlanSelection(false);
        setPage('activation');
      }
    } catch (error) {
      say(getError(error));
    }
  }, [say]);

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

      if (!licenceResult.active) {
        setLicenseUnlocked(false);
        setPage('activation');
      } else {
        const runningAccount = rows.find(
          (account) => account.desired_state === 'RUNNING'
        );

        if (runningAccount) {
          setSelectedId(runningAccount.id);
          setLicenseUnlocked(true);
          setPage('home');
        }
      }
    } catch (error) {
      setError(getError(error));
    } finally {
      setLoading(false);
    }
  }, [authenticated]);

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

  useEffect(() => {
    if (authenticated) {
      void loadData();
    }
  }, [authenticated, loadData]);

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

  useEffect(() => {
    if (!authenticated) return;

    const interval = window.setInterval(() => {
      void loadData();
    }, 15000);

    return () => window.clearInterval(interval);
  }, [authenticated, loadData]);

  useEffect(() => {
    if (
      !authenticated ||
      !showPlanSelection ||
      paymentMethod !== 'UGANDA_MOBILE_MONEY'
    ) {
      setMomoQuote(null);
      setMomoQuoteError('');
      return;
    }

    let active = true;

    setMomoQuote(null);
    setMomoQuoteError('');

    api<any>(
      `/api/payments/flutterwave/quote?plan_code=${encodeURIComponent(selectedPlanCode)}`
    )
      .then((quote) => {
        if (active) setMomoQuote(quote);
      })
      .catch((error) => {
        if (active) setMomoQuoteError(getError(error));
      });

    return () => {
      active = false;
    };
  }, [authenticated, showPlanSelection, paymentMethod, selectedPlanCode]);

  useEffect(() => {
    if (!authenticated) return;

    const url = new URL(window.location.href);
    const paymentState = url.searchParams.get('payment');
    const txRef = url.searchParams.get('tx_ref') || '';

    if (!paymentState) return;

    url.searchParams.delete('payment');
    url.searchParams.delete('tx_ref');

    window.history.replaceState(
      {},
      '',
      `${url.pathname}${url.search}${url.hash}`
    );

    if (paymentState === 'pending' && txRef) {
      setPendingPaymentRef(txRef);
      setPaymentWaiting(true);
      setPage('activation');

      say(
        'Payment is awaiting provider confirmation. Keep this page open or return later.',
        true
      );

      return;
    }

    if (paymentState === 'success' && txRef) {
      void (async () => {
        try {
          const payment = await api<any>(
            `/api/payments/flutterwave/status?tx_ref=${encodeURIComponent(txRef)}`
          );

          if (String(payment.status).toUpperCase() === 'SUCCESS') {
            setPendingPaymentRef('');
            setPaymentWaiting(false);
            setLicenseUnlocked(true);
            setShowPlanSelection(false);
            setAvailablePlans([]);

            const status = await api<Entitlement>('/api/licences/status');
            setEntitlement(status);

            await loadData();
            await navigateAfterEntitlement();

            say('Payment verified. Your subscription is active.', true);
          } else {
            setPendingPaymentRef(txRef);
            setPaymentWaiting(true);
            setPage('activation');

            say(
              'Payment received by the provider is still being verified.',
              true
            );
          }
        } catch {
          setPendingPaymentRef(txRef);
          setPaymentWaiting(true);
          setPage('activation');

          say(
            'Checking payment confirmation. Your license will activate after verification.',
            true
          );
        }
      })();

      return;
    }

    if (
      paymentState === 'verification_failed' ||
      paymentState === 'cancelled'
    ) {
      setPaymentWaiting(false);
      setPendingPaymentRef('');

      say('Payment was not confirmed. You can choose a payment method and try again.');

      void openPaidPlanSelection();
    }
  }, [
    authenticated,
    loadData,
    openPaidPlanSelection,
    navigateAfterEntitlement,
    say,
  ]);

  useEffect(() => {
    if (!authenticated || !pendingPaymentRef) return;

    let active = true;
    let attempts = 0;

    const poll = async () => {
      if (!active) return;

      try {
        const payment = await api<any>(
          `/api/payments/flutterwave/status?tx_ref=${encodeURIComponent(pendingPaymentRef)}`
        );

        const status = String(payment.status || '').toUpperCase();

        if (status === 'SUCCESS') {
          setPendingPaymentRef('');
          setPaymentWaiting(false);
          setLicenseUnlocked(true);
          setShowPlanSelection(false);
          setAvailablePlans([]);

          const entitlementResult = await api<Entitlement>(
            '/api/licences/status'
          );

          setEntitlement(entitlementResult);

          await loadData();

          setPage('home');
          say('Payment verified. Your subscription is active.', true);

          return;
        }

        if (status === 'FAILED' || status === 'INIT_FAILED') {
          setPendingPaymentRef('');
          setPaymentWaiting(false);

          say('The payment was not completed. Please choose a plan and try again.');

          await openPaidPlanSelection();
        }
      } catch {
        // Temporary provider/API errors are retried.
      }
    };

    void poll();

    const timer = window.setInterval(() => {
      attempts += 1;

      if (attempts >= 120) {
        window.clearInterval(timer);
        return;
      }

      void poll();
    }, 5000);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [
    authenticated,
    pendingPaymentRef,
    loadData,
    openPaidPlanSelection,
    navigateAfterEntitlement,
    say,
  ]);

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

  const activateLicense = () =>
    run('license', async () => {
      const code = license.trim().toUpperCase();

      if (!code) {
        throw new Error('Enter your license key.');
      }

      if (!VALID_LICENSES.includes(code)) {
        throw new Error('This license key is not recognized.');
      }

      const result = await api<any>(
        '/api/licences/activate',
        'POST',
        { code }
      );

      if (code === 'BOSSMODE30D') {
        if (result.status === 'ACTIVE' && result.already_active) {
          setLicense('');
          setLicenseUnlocked(true);
          setShowPlanSelection(false);
          setAvailablePlans([]);

          await loadData();
          await navigateAfterEntitlement();

          say(
            'Your paid subscription is already active. Welcome back.',
            true
          );

          return;
        }

        if (
          result.status === 'PLAN_SELECTION_REQUIRED' &&
          result.requires_plan_selection === true
        ) {
          if (!Array.isArray(result.plans) || result.plans.length === 0) {
            throw new Error(
              'The server did not return any available subscription plans.'
            );
          }

          const allowedPlans = result.plans.filter(
            (plan: SubscriptionPlan) =>
              ['PLAN_15D', 'PLAN_33D', 'PLAN_70D'].includes(plan.plan_code)
          );

          if (allowedPlans.length === 0) {
            throw new Error('No valid subscription plans were returned.');
          }

          setAvailablePlans(allowedPlans);
          setSelectedPlanCode(allowedPlans[0].plan_code);
          setShowPlanSelection(true);
          setLicense('');

          say('Choose a subscription plan to continue.', true);

          return;
        }

        throw new Error(
          result.error ||
            'The server could not verify your subscription status.'
        );
      }

      if (result.active === false) {
        throw new Error('The server did not confirm an active license.');
      }

      setLicense('');
      setLicenseUnlocked(true);
      setShowPlanSelection(false);

      await loadData();
      await navigateAfterEntitlement();

      say(
        `License ${result.code || code} was accepted by the server.`,
        true
      );
    });

  const purchaseSubscription = () =>
    run('payment', async () => {
      if (!availablePlans.length) {
        throw new Error('No subscription plans are available.');
      }

      const selectedPlan = availablePlans.find(
        (plan) => plan.plan_code === selectedPlanCode
      );

      if (!selectedPlan) {
        throw new Error('Select a valid subscription plan.');
      }

      if (paymentMethod === 'UGANDA_MOBILE_MONEY') {
        if (!mobileNumber.trim()) {
          throw new Error('Enter the MTN or Airtel mobile money number.');
        }

        if (!momoQuote) {
          throw new Error(
            momoQuoteError || 'The UGX payment quote is not available.'
          );
        }

        const result = await api<any>(
          '/api/payments/flutterwave/initialize',
          'POST',
          {
            plan_code: selectedPlan.plan_code,
            payment_method: 'UGANDA_MOBILE_MONEY',
            network: mobileNetwork,
            phone_number: mobileNumber.trim(),
          }
        );

        if (!result.tx_ref) {
          throw new Error(
            'The payment server did not return a transaction reference.'
          );
        }

        setPendingPaymentRef(String(result.tx_ref));
        setPaymentWaiting(true);
        setShowPlanSelection(false);
        setLicense('');

        say(
          `Payment request sent to ${mobileNetwork} ${mobileNumber.trim()}. Approve it on your phone.`,
          true
        );

        if (
          result.authorization_url &&
          String(result.authorization_url).startsWith('https://')
        ) {
          window.location.assign(result.authorization_url);
        }

        return;
      }

      const result = await api<any>(
        '/api/payments/flutterwave/initialize',
        'POST',
        {
          plan_code: selectedPlan.plan_code,
          currency: selectedPlan.currency,
          payment_method: 'CHECKOUT',
        }
      );

      if (
        !result.checkout_url ||
        !String(result.checkout_url).startsWith('https://')
      ) {
        throw new Error(
          'The payment server did not return a secure checkout link.'
        );
      }

      setPendingPaymentRef(String(result.tx_ref || ''));
      window.location.assign(result.checkout_url);
    });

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
        throw new Error('MT5 login ID must contain numbers only.');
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
            result.reason || 'The execution server rejected the command.'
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

  // Only the normal START and STOP commands are supported by this dashboard.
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
        throw new Error('The server did not return a command ID.');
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

  const doLogout = () =>
    run('logout', async () => {
      await logout();

      setAuthenticated(false);
      setAccounts([]);
      setEntitlement(null);
      setLicenseUnlocked(false);
      setSelectedId(null);
      setPage('activation');
      setShowPlanSelection(false);
      setAvailablePlans([]);
    });

  const refresh = () =>
    run('refresh', async () => {
      await loadData();
      say('Information refreshed.', true);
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
          onAuthed={() => {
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

  return (
    <div className="app-frame">
      <header className="topbar">
        <div className="brand">
          <span className="brand-icon">
            <Gem />
          </span>
          <b>GOLD MOBILE EA</b>
        </div>

        <div className="header-actions">
          <button
            className="round-icon"
            onClick={() => void refresh()}
            aria-label="Refresh"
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
                      : 'Enter your VIP key, trial key, or paid subscription key.'}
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

                  <Button
                    onClick={() => setPage('home')}
                    icon={<CheckCircle2 size={18} />}
                  >
                    Continue to MT5 Setup
                  </Button>
                </>
              ) : paymentWaiting ? (
                <div className="stack payment-waiting">
                  <h3>PAYMENT PENDING</h3>

                  <p className="muted">
                    Your payment is awaiting confirmation. If you selected
                    mobile money, approve the prompt through your provider
                    on your phone. Your subscription starts only after the
                    backend verifies the payment with Flutterwave.
                  </p>

                  <p className="muted small">
                    Reference: <b>{pendingPaymentRef || 'Checking provider return'}</b>
                  </p>

                  <p className="muted small">
                    This page checks payment status automatically. You can
                    close the website and return later; the server will keep
                    processing the payment notification.
                  </p>
                </div>
              ) : (
                <>
                  {!showPlanSelection ? (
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
                        Enter your VIP key, trial key, or BOSSMODE30D
                        subscription key.
                      </p>
                    </>
                  ) : (
                    <div className="stack">
                      <h3>Choose Your Subscription</h3>

                      <p className="muted">
                        Select a plan and payment method. Card checkout
                        offers other methods enabled for your Flutterwave
                        account.
                      </p>

                      {availablePlans.map((plan) => (
                        <button
                          type="button"
                          key={plan.plan_code}
                          className={`account-choice ${
                            selectedPlanCode === plan.plan_code
                              ? 'selected'
                              : ''
                          }`}
                          onClick={() =>
                            setSelectedPlanCode(plan.plan_code)
                          }
                        >
                          <b>
                            {plan.duration_days} Days — {plan.currency}{' '}
                            {plan.amount}
                          </b>
                          <span>{plan.plan_code}</span>
                        </button>
                      ))}

                      <h3>PAYMENT METHOD</h3>

                      <button
                        type="button"
                        className={`account-choice ${
                          paymentMethod === 'UGANDA_MOBILE_MONEY'
                            ? 'selected'
                            : ''
                        }`}
                        onClick={() =>
                          setPaymentMethod('UGANDA_MOBILE_MONEY')
                        }
                      >
                        <b>MTN / Airtel Mobile Money</b>
                        <span>Pay in UGX and approve on your phone</span>
                      </button>

                      <button
                        type="button"
                        className={`account-choice ${
                          paymentMethod === 'CHECKOUT'
                            ? 'selected'
                            : ''
                        }`}
                        onClick={() => setPaymentMethod('CHECKOUT')}
                      >
                        <b>Debit / Credit Card & Checkout</b>
                        <span>
                          Visa, Mastercard and methods enabled by
                          Flutterwave
                        </span>
                      </button>

                      {paymentMethod === 'UGANDA_MOBILE_MONEY' && (
                        <div className="stack">
                          <label className="field">
                            <span>MOBILE MONEY NETWORK</span>

                            <select
                              value={mobileNetwork}
                              onChange={(event) =>
                                setMobileNetwork(
                                  event.target.value as
                                    | 'MTN'
                                    | 'AIRTEL'
                                )
                              }
                            >
                              <option value="MTN">
                                MTN Mobile Money
                              </option>
                              <option value="AIRTEL">
                                Airtel Money
                              </option>
                            </select>
                          </label>

                          <Field
                            label="MOBILE MONEY NUMBER"
                            value={mobileNumber}
                            onChange={setMobileNumber}
                            placeholder="07XXXXXXXX or +2567XXXXXXXX"
                            inputMode="numeric"
                          />

                          {momoQuote && (
                            <div className="subtle-card">
                              <b>Amount to approve</b>

                              <p className="muted">
                                UGX{' '}
                                {Number(
                                  momoQuote.charge_amount
                                ).toLocaleString()}
                              </p>

                              <p className="muted small">
                                Conversion rate: 1 USD ={' '}
                                {Number(
                                  momoQuote.fx_rate
                                ).toLocaleString()}{' '}
                                UGX
                              </p>
                            </div>
                          )}

                          {momoQuoteError && (
                            <Message text={momoQuoteError} />
                          )}

                          <p className="muted small">
                            Never enter your mobile money PIN on this
                            website. Approve the charge only through your
                            mobile money provider.
                          </p>
                        </div>
                      )}

                      <Button
                        busy={busyAction === 'payment'}
                        disabled={
                          !selectedPlanCode ||
                          (paymentMethod === 'UGANDA_MOBILE_MONEY' &&
                            (!momoQuote || !mobileNumber.trim()))
                        }
                        onClick={() => void purchaseSubscription()}
                        icon={<Wallet size={18} />}
                      >
                        {paymentMethod === 'UGANDA_MOBILE_MONEY'
                          ? `Pay with ${mobileNetwork} Mobile Money`
                          : 'Continue to Secure Checkout'}
                      </Button>

                      <Button
                        kind="outline"
                        onClick={() => {
                          setShowPlanSelection(false);
                          setAvailablePlans([]);
                          setNotice('');
                        }}
                      >
                        Back
                      </Button>
                    </div>
                  )}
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
                          String(selected?.id) ===
                          String(account.id)
                            ? 'selected'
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
                      onClick={() =>
                        setShowCreate((value) => !value)
                      }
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
                            accountMode === 'demo'
                              ? 'selected'
                              : ''
                          }
                          onClick={() => setAccountMode('demo')}
                        >
                          DEMO
                        </button>

                        <button
                          type="button"
                          className={
                            accountMode === 'live'
                              ? 'selected'
                              : ''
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
                              ? 'Live-account creation is disabled on the Render backend. Set ALLOW_LIVE_TRADING=true in the API service environment after confirming the live execution safeguards, then redeploy.'
                              : 'Checking the backend live-trading authorization. If unavailable, the server will reject real-account creation until ALLOW_LIVE_TRADING is enabled.'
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
                        connected
                          ? 'CONNECTED'
                          : 'WAITING FOR MT5'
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
                  selected
                    ? money(telemetry?.balance)
                    : 'NO ACCOUNT'
                }
                icon={<Wallet />}
              />

              <Metric
                label="Equity"
                value={
                  selected
                    ? money(telemetry?.equity)
                    : 'NO ACCOUNT'
                }
                icon={<TrendingUp />}
              />

              <Metric
                label="Open Positions"
                value={
                  selected
                    ? String(
                        telemetry?.open_positions_count ?? '—'
                      )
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
                    <option
                      key={account.id}
                      value={account.id}
                    >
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
                  className={`pill ${
                    connected ? 'pill-green' : ''
                  }`}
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

        {page === 'settings' && (
          <section className="stack">
            <h1>Settings</h1>

            <div className="panel stack">
              <h3>ACCOUNT</h3>

              <Info
                label="Email session"
                value="Authenticated"
              />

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
