"use client";

import { useEffect } from 'react';

export function PwaRegistration() {
  useEffect(() => {
    if (typeof window === 'undefined' || !('serviceWorker' in navigator)) return;
    if (process.env.NODE_ENV !== 'production') {
      navigator.serviceWorker.getRegistrations().then((regs) => {
        for (const reg of regs) {
          void reg.unregister();
        }
      });
      if ('caches' in window) {
        void caches.keys().then((keys) => {
          for (const key of keys) {
            if (key.startsWith('paladio-')) {
              void caches.delete(key);
            }
          }
        });
      }
      return;
    }
    navigator.serviceWorker.register('/sw.js').catch((err) => {
      console.debug('Service worker registration skipped:', err);
    });
  }, []);

  return null;
}
