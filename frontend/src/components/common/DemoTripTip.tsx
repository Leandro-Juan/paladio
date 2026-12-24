"use client";

import React, { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { useTranslation } from '@/hooks/useTranslation';

const DISMISS_STORAGE_KEY = 'paladio_demo_trip_tip_dismissed';

interface DemoTripTipProps {
  anchorEl: HTMLElement | null;
  visible: boolean;
  onNavigate: () => void;
}

const subscribeNoop = () => () => {};
const getClientSnapshot = () => {
  try {
    return sessionStorage.getItem(DISMISS_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
};
const getServerSnapshot = () => true;

export function DemoTripTip({ anchorEl, visible, onNavigate }: DemoTripTipProps) {
  const { t } = useTranslation();
  const storedDismissed = useSyncExternalStore(
    subscribeNoop,
    getClientSnapshot,
    getServerSnapshot
  );
  const [localDismissed, setLocalDismissed] = useState(false);
  const dismissed = storedDismissed || localDismissed;
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  useEffect(() => {
    if (!visible || dismissed || !anchorEl) {
      return;
    }

    const updatePosition = () => {
      if (window.innerWidth < 768) {
        setPos(null);
        return;
      }
      const rect = anchorEl.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) {
        setPos(null);
        return;
      }
      setPos({
        top: rect.top + rect.height / 2,
        left: rect.right + 14,
      });
    };

    const rafId = window.requestAnimationFrame(updatePosition);
    window.addEventListener('resize', updatePosition);
    window.addEventListener('scroll', updatePosition, true);
    return () => {
      window.cancelAnimationFrame(rafId);
      window.removeEventListener('resize', updatePosition);
      window.removeEventListener('scroll', updatePosition, true);
    };
  }, [anchorEl, visible, dismissed]);

  const handleDismiss = useCallback(() => {
    setLocalDismissed(true);
    try {
      sessionStorage.setItem(DISMISS_STORAGE_KEY, '1');
    } catch {
      // ignore storage errors
    }
  }, []);

  if (!visible || dismissed || !anchorEl || !pos) {
    return null;
  }

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="demo-trip-upload-tip"
      style={{
        position: 'fixed',
        top: `${pos.top}px`,
        left: `${pos.left}px`,
        transform: 'translateY(-50%)',
        zIndex: 1050,
        width: '276px',
        padding: '12px 14px',
        borderRadius: '14px',
        background: 'var(--color-surface-raised, #FFFFFF)',
        border: '1.5px solid #1B8FA6',
        boxShadow: '0 10px 28px rgba(2, 132, 199, 0.18), 0 2px 8px rgba(15, 76, 92, 0.08)',
        color: 'var(--color-text-primary, #1A2B32)',
        pointerEvents: 'auto',
      }}
    >
      {/* Left-pointing arrow */}
      <div
        aria-hidden="true"
        style={{
          position: 'absolute',
          left: '-7px',
          top: '50%',
          width: '12px',
          height: '12px',
          background: 'var(--color-surface-raised, #FFFFFF)',
          borderLeft: '1.5px solid #1B8FA6',
          borderBottom: '1.5px solid #1B8FA6',
          transform: 'translateY(-50%) rotate(45deg)',
        }}
      />

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '6px' }}>
        <span
          style={{
            fontFamily: 'var(--font-mono, monospace)',
            fontSize: '10px',
            fontWeight: 700,
            letterSpacing: '0.08em',
            background: 'linear-gradient(135deg, #1B8FA6 0%, #0284C7 100%)',
            color: '#FFFFFF',
            padding: '2px 7px',
            borderRadius: '9999px',
          }}
        >
          {t('demo.trip_upload_tip_badge')}
        </span>
        <button
          type="button"
          onClick={handleDismiss}
          aria-label={t('demo.trip_upload_tip_close')}
          title={t('demo.trip_upload_tip_close')}
          style={{
            background: 'transparent',
            border: 'none',
            padding: '2px',
            cursor: 'pointer',
            color: 'var(--color-text-muted, #566B76)',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            borderRadius: '6px',
          }}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>

      <p
        style={{
          margin: '0 0 10px 0',
          fontSize: '12.5px',
          lineHeight: 1.45,
          color: 'var(--color-text-primary, #1A2B32)',
        }}
      >
        {t('demo.trip_upload_tip_body')}
      </p>

      <button
        type="button"
        onClick={() => {
          handleDismiss();
          onNavigate();
        }}
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: '6px',
          padding: '5px 11px',
          borderRadius: '9999px',
          border: 'none',
          background: 'linear-gradient(135deg, #1B8FA6 0%, #0284C7 100%)',
          color: '#FFFFFF',
          fontSize: '11.5px',
          fontWeight: 600,
          cursor: 'pointer',
        }}
      >
        <span>{t('demo.trip_upload_tip_cta')}</span>
        <svg
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.4"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <polyline points="9 18 15 12 9 6" />
        </svg>
      </button>
    </div>
  );
}
