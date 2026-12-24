"use client";

import React, { useEffect, useState, useCallback, useRef } from 'react';
import { apiFetch } from '@/utils/api';
import { notify } from '@/utils/notify';
import { useTranslation } from '@/hooks/useTranslation';

interface DemoStatusResponse {
  demo_mode: boolean;
  next_reset_at: number;
  server_now: number;
}

function formatCountdown(ms: number): string {
  const totalSecs = Math.max(0, Math.floor(ms / 1000));
  const mins = Math.floor(totalSecs / 60);
  const secs = totalSecs % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

export function DemoResetTimer() {
  const { t } = useTranslation();
  const tRef = useRef(t);
  useEffect(() => {
    tRef.current = t;
  }, [t]);
  const [nextResetAt, setNextResetAt] = useState<number | null>(null);
  const [remainingMs, setRemainingMs] = useState<number>(3600_000);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  const clockSkewRef = useRef<number>(0);
  const triggeredAutoResetRef = useRef<boolean>(false);

  const handleResetNow = useCallback(async (isAuto = false) => {
    if (isResetting) return;
    setIsResetting(true);
    try {
      const res = await apiFetch<{ status: string; next_reset_at: number }>('/demo/reset', {
        method: 'POST',
      });
      if (typeof res.next_reset_at === 'number') {
        setNextResetAt(res.next_reset_at);
        setRemainingMs(Math.max(0, res.next_reset_at - (Date.now() + clockSkewRef.current)));
      }
      triggeredAutoResetRef.current = false;
      notify.info(
        isAuto ? tRef.current('demo.hourly_reset_title') : tRef.current('demo.reset_title'),
        tRef.current('demo.reset_sandbox_msg')
      );
      if (typeof window !== 'undefined') {
        sessionStorage.removeItem('paladio_poi_photos_cache');
        sessionStorage.removeItem('paladio_poi_photos_cache_v2');
        window.location.reload();
      }
    } catch {
      setIsResetting(false);
    }
  }, [isResetting]);

  useEffect(() => {
    let cancelled = false;
    apiFetch<DemoStatusResponse>('/demo/status')
      .then((data) => {
        if (cancelled) return;
        if (typeof data.next_reset_at === 'number') {
          if (typeof data.server_now === 'number') {
            clockSkewRef.current = data.server_now - Date.now();
          }
          setNextResetAt(data.next_reset_at);
          setRemainingMs(Math.max(0, data.next_reset_at - (Date.now() + clockSkewRef.current)));
          triggeredAutoResetRef.current = false;
        }
      })
      .catch(() => {
        if (!cancelled) {
          setNextResetAt((prev) => prev ?? Date.now() + 3600_000);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!nextResetAt) return;
    const timer = setInterval(() => {
      const nowAdjusted = Date.now() + clockSkewRef.current;
      const diff = Math.max(0, nextResetAt - nowAdjusted);
      setRemainingMs(diff);
      if (diff <= 0 && !triggeredAutoResetRef.current) {
        triggeredAutoResetRef.current = true;
        void handleResetNow(true);
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [nextResetAt, handleResetNow]);

  return (
    <div
      style={{
        position: 'fixed',
        bottom: '16px',
        right: '16px',
        zIndex: 1100,
        display: 'inline-flex',
        alignItems: 'center',
        gap: '8px',
        pointerEvents: 'auto',
      }}
    >
      <a
        href="https://github.com/Leandro-Juan/paladio"
        target="_blank"
        rel="noopener noreferrer"
        aria-label={t('nav.github_repository')}
        title={t('nav.github_repository')}
        style={{
          width: '36px',
          height: '36px',
          borderRadius: '9999px',
          background: 'var(--color-surface-raised, #FFFFFF)',
          border: '1.5px solid #1B8FA6',
          boxShadow: 'var(--shadow-md, 0 4px 14px rgba(2, 132, 199, 0.18))',
          backdropFilter: 'blur(8px)',
          color: 'var(--color-text-primary, #1A2B32)',
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          textDecoration: 'none',
          transition: 'opacity 0.15s ease',
        }}
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z" />
        </svg>
      </a>
      <div
        data-testid="demo-reset-timer"
        data-position="bottom-right"
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: '8px',
          padding: '6px 8px 6px 8px',
          borderRadius: '9999px',
          background: 'var(--color-surface-raised, #FFFFFF)',
          border: '1.5px solid #1B8FA6',
          boxShadow: 'var(--shadow-md, 0 4px 14px rgba(2, 132, 199, 0.18))',
          backdropFilter: 'blur(8px)',
          fontFamily: 'var(--font-mono, monospace)',
          fontSize: '11px',
          color: 'var(--color-text-primary, #1A2B32)',
        }}
      >
        <span
          style={{
            fontWeight: 700,
            letterSpacing: '0.08em',
            background: 'linear-gradient(135deg, #1B8FA6 0%, #0284C7 100%)',
            color: '#FFFFFF',
            padding: '2px 8px',
            borderRadius: '9999px',
          }}
        >
          {t('demo.badge_short')}
        </span>
        <span
          style={{
            fontVariantNumeric: 'tabular-nums',
            fontWeight: 600,
            color: 'var(--color-text-muted, #566B76)',
          }}
        >
          {t('demo.resets_in', { time: '__DEMO_TIME__' })
            .split('__DEMO_TIME__')
            .map((part, idx, arr) => (
              <React.Fragment key={idx}>
                {part}
                {idx < arr.length - 1 && (
                  <strong style={{ color: '#12708A' }}>
                    {formatCountdown(remainingMs)}
                  </strong>
                )}
              </React.Fragment>
            ))}
        </span>
        <button
          type="button"
          onClick={() => void handleResetNow(false)}
          disabled={isResetting}
          title={t('demo.reset_now_aria')}
          aria-label={t('demo.reset_now_aria')}
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            width: '22px',
            height: '22px',
            borderRadius: '50%',
            border: 'none',
            background: 'linear-gradient(135deg, #1B8FA6 0%, #0284C7 100%)',
            color: '#FFFFFF',
            boxShadow: '0 2px 6px rgba(2, 132, 199, 0.25)',
            cursor: isResetting ? 'wait' : 'pointer',
            padding: 0,
            transition: 'opacity 0.15s ease',
          }}
        >
          <svg
            width="11"
            height="11"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.3"
            strokeLinecap="round"
            strokeLinejoin="round"
            style={isResetting ? { animation: 'spin 1s linear infinite' } : undefined}
          >
            <polyline points="23 4 23 10 17 10" />
            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
          </svg>
        </button>
      </div>
    </div>
  );
}
