
import { LogOut } from 'lucide-react';
import { useState } from 'react';
import {
  apiPost,
  clearAuthTokens,
  getRefreshToken,
} from '@/lib/api';

type ResourceState<T> =
  | { phase: 'loading' }
  | { phase: 'error'; message: string }
  | { phase: 'ready'; data: T };

interface Mt5Status {
  connected: boolean;
  server: string | null;
  login: string | number | null;
  lastUpdated: string | number | null;
}

interface SettingsPageProps {
  connection: ResourceState<Mt5Status>;
}

interface Feedback {
  tone: 'error' | 'success';
  text: string;
}

function SettingsSection({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-[12px] font-bold tracking-[0.08em] text-ink-muted">
        {title}
      </h2>
      <div className="overflow-hidden rounded-[16px] border border-divider bg-card">
        {children}
      </div>
    </section>
  );
}

function InfoRow({
  label,
  value,
}: {
  label: string;
  value: string;
}) {
  return (
    <div className="flex items-center justify-between gap-4 border-b border-divider px-5 py-4 last:border-b-0">
      <span className="text-[14px] text-ink-muted">{label}</span>
      <span className="break-all text-right text-[14px] font-semibold text-ink">
        {value}
      </span>
    </div>
  );
}

function formatTime(value: string | number | null): string {
  if (value === null || value === undefined || value === '') {
    return '—';
  }

  const date =
    typeof value === 'number'
      ? new Date(value < 1e12 ? value * 1000 : value)
      : new Date(value);

  if (Number.isNaN(date.getTime())) {
    return '—';
  }

  return date.toLocaleString();
}

export default function SettingsPage({
  connection,
}: SettingsPageProps) {
  const [loggingOut, setLoggingOut] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const logout = async () => {
    if (loggingOut) return;

    setLoggingOut(true);
    setFeedback(null);

    try {
      const refreshToken = getRefreshToken();

      const result = await apiPost<{ ok: boolean }>(
        '/api/auth/logout',
        { refresh_token: refreshToken },
        (value): value is { ok: boolean } =>
          typeof value === 'object' &&
          value !== null &&
          'ok' in value &&
          value.ok === true
      );

      clearAuthTokens();
      window.dispatchEvent(new Event('gold-auth-changed'));

      if (!result.ok) {
        setFeedback({
          tone: 'error',
          text:
            'Signed out on this device. Server-side logout could not be confirmed.',
        });
      }
    } catch {
      clearAuthTokens();
      window.dispatchEvent(new Event('gold-auth-changed'));

      setFeedback({
        tone: 'error',
        text:
          'Signed out on this device. Server-side logout could not be confirmed.',
      });
    } finally {
      setLoggingOut(false);
    }
  };

  return (
    <div className="flex flex-col gap-6">
      <h1 className="text-[28px] font-bold leading-[1.2] tracking-tight text-ink">
        Settings
      </h1>

      {connection.phase === 'loading' && (
        <p className="text-[15px] text-ink-muted">
          Loading settings...
        </p>
      )}

      {connection.phase === 'error' && (
        <div className="flex flex-col gap-2 rounded-[16px] border border-divider bg-card p-5">
          <p className="text-[16px] font-bold text-ink">
            DATA UNAVAILABLE
          </p>
          <p className="text-[14px] leading-[150%] text-ink-muted">
            {connection.message}
          </p>
        </div>
      )}

      {connection.phase === 'ready' && (
        <SettingsSection title="ACCOUNT">
          <InfoRow
            label="Connection"
            value={
              connection.data.connected
                ? 'CONNECTED'
                : 'DISCONNECTED'
            }
          />
          <InfoRow
            label="Broker server"
            value={connection.data.server ?? '—'}
          />
          <InfoRow
            label="MT5 login ID"
            value={String(connection.data.login ?? '—')}
          />
          <InfoRow
            label="Last updated"
            value={formatTime(connection.data.lastUpdated)}
          />
        </SettingsSection>
      )}

      <SettingsSection title="RISK MANAGEMENT">
        <div className="p-5">
          <p className="text-[14px] leading-[150%] text-ink-muted">
            Risk limits can be viewed and changed once the server
            provides them. They are not available yet.
          </p>
        </div>
      </SettingsSection>

      <button
        type="button"
        disabled={loggingOut}
        onClick={logout}
        className="flex min-h-[48px] items-center justify-center gap-2 rounded-[12px] border border-divider bg-card px-5 py-3 text-[14px] font-semibold text-ink transition-opacity disabled:cursor-not-allowed disabled:opacity-50"
      >
        <LogOut className="h-5 w-5" aria-hidden="true" />
        {loggingOut ? 'Logging out...' : 'Logout'}
      </button>

      {feedback && (
        <div
          role="alert"
          className={`rounded-[12px] border p-4 text-[14px] leading-[150%] ${
            feedback.tone === 'error'
              ? 'border-red-500/30 bg-red-500/5 text-red-600'
              : 'border-divider bg-card text-ink'
          }`}
        >
          {feedback.text}
        </div>
      )}
    </div>
  );
}
