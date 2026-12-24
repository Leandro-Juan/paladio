"use client";

import { useEffect, useRef } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/contexts/AuthContext';
import { useTranslation } from '@/hooks/useTranslation';
import { getApiBaseUrl, getAuthToken } from '@/utils/api';
import { notify } from '@/utils/notify';

const PENDING_STORAGE_KEY = 'paladio_pending_url_trip_import';
const MAX_BASE64_LEN = 512 * 1024;
const DEMO_EMAIL = 'demo@paladio.app';
const DEMO_PASSWORD = 'paladio-demo';

interface PendingImport {
  data: string;
  name: string;
}

function sanitizeTripFilename(rawName: string | null): string {
  const cleaned = (rawName || 'imported-trip.trip')
    .replace(/[^a-zA-Z0-9._-]/g, '-')
    .replace(/-+/g, '-')
    .slice(0, 80);
  if (!cleaned) return 'imported-trip.trip';
  return cleaned.toLowerCase().endsWith('.trip') ? cleaned : `${cleaned}.trip`;
}

function decodeBase64UrlToBytes(input: string): Uint8Array {
  const normalized = input.replace(/-/g, '+').replace(/_/g, '/');
  const padLen = (4 - (normalized.length % 4)) % 4;
  const padded = normalized + '='.repeat(padLen);
  const binary = window.atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function readPendingImport(): PendingImport | null {
  try {
    const raw = sessionStorage.getItem(PENDING_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PendingImport>;
    if (typeof parsed.data === 'string' && parsed.data.length > 0) {
      return {
        data: parsed.data,
        name: sanitizeTripFilename(typeof parsed.name === 'string' ? parsed.name : null),
      };
    }
  } catch {
    // ignore storage parse failures
  }
  return null;
}

function clearPendingImport(): void {
  try {
    sessionStorage.removeItem(PENDING_STORAGE_KEY);
  } catch {
    // ignore storage errors
  }
}

export function DemoUrlTripImporter() {
  const { user, isLoading, login } = useAuth();
  const { t } = useTranslation();
  const router = useRouter();
  const autoLoginAttemptedRef = useRef(false);
  const importInFlightRef = useRef(false);

  // Capture #import_trip=<base64url>&name=<filename>.trip immediately on mount / hashchange
  useEffect(() => {
    const captureFromHash = () => {
      const hash = window.location.hash || '';
      if (!hash.startsWith('#')) return;
      const params = new URLSearchParams(hash.slice(1));
      const encoded = params.get('import_trip');
      if (!encoded) return;

      // Clear fragment immediately so refreshes do not re-trigger imports
      window.history.replaceState(null, '', window.location.pathname + window.location.search);

      if (encoded.length > MAX_BASE64_LEN) {
        notify.error(t('demo.url_import_title'), t('demo.url_import_failed'));
        return;
      }

      const name = sanitizeTripFilename(params.get('name'));
      try {
        sessionStorage.setItem(PENDING_STORAGE_KEY, JSON.stringify({ data: encoded, name }));
      } catch {
        notify.error(t('demo.url_import_title'), t('demo.url_import_failed'));
      }
    };

    captureFromHash();
    window.addEventListener('hashchange', captureFromHash);
    return () => window.removeEventListener('hashchange', captureFromHash);
  }, [t]);

  // Process any pending import once auth state settles (auto-login demo account if needed)
  useEffect(() => {
    if (isLoading || importInFlightRef.current) return;
    const pending = readPendingImport();
    if (!pending) return;

    if (!user) {
      if (autoLoginAttemptedRef.current) return;
      autoLoginAttemptedRef.current = true;
      void login(DEMO_EMAIL, DEMO_PASSWORD).catch(() => {
        clearPendingImport();
        notify.error(t('demo.url_import_title'), t('demo.url_import_failed'));
      });
      return;
    }

    importInFlightRef.current = true;
    const runImport = async () => {
      try {
        const bytes = decodeBase64UrlToBytes(pending.data);
        const file = new File([bytes.buffer as ArrayBuffer], pending.name, {
          type: 'application/vnd.paladio.trip+zip',
        });
        const formData = new FormData();
        formData.append('file', file);

        const baseUrl = getApiBaseUrl();
        const token = getAuthToken();
        const res = await fetch(`${baseUrl}/trips/import`, {
          method: 'POST',
          credentials: 'include',
          headers: token ? { Authorization: `Bearer ${token}` } : undefined,
          body: formData,
        });

        if (!res.ok) {
          let errDetail = '';
          try {
            const errJson = (await res.json()) as { detail?: string };
            if (errJson.detail) errDetail = errJson.detail;
          } catch {
            // ignore non-JSON error
          }
          throw new Error(errDetail || t('demo.url_import_failed'));
        }

        const tripData = (await res.json()) as { id?: string; destination?: string };
        clearPendingImport();

        if (!tripData.id) {
          throw new Error(t('demo.url_import_failed'));
        }
        notify.success(
          t('demo.url_import_title'),
          t('demo.url_import_success', { destination: tripData.destination || pending.name })
        );
        router.replace(`/trips/${tripData.id}`);
      } catch (err: unknown) {
        clearPendingImport();
        notify.error(
          t('demo.url_import_title'),
          err instanceof Error && err.message ? err.message : t('demo.url_import_failed')
        );
      } finally {
        importInFlightRef.current = false;
      }
    };

    void runImport();
  }, [isLoading, user, login, router, t]);

  return null;
}
