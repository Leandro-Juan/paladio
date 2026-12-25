"use client";

import { useEffect, useState } from 'react';
import { apiFetch } from '@/utils/api';

export interface LlmCapabilities {
  available: boolean;
  provider: string | null;
  model: string | null;
  reason: string;
  features: {
    ai_deep_plan: boolean;
    concierge: boolean;
    guardian: boolean;
    reconciler: boolean;
  };
}

const DEFAULT_CAPABILITIES: LlmCapabilities = {
  available: false,
  provider: null,
  model: null,
  reason: 'checking',
  features: {
    ai_deep_plan: false,
    concierge: false,
    guardian: false,
    reconciler: false,
  },
};

export function useLlmCapabilities() {
  const [capabilities, setCapabilities] = useState<LlmCapabilities>(DEFAULT_CAPABILITIES);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    apiFetch<Partial<LlmCapabilities>>('/system/llm-capabilities')
      .then((data) => {
        if (!active) return;
        setCapabilities({
          available: Boolean(data?.available),
          provider: data?.provider ?? null,
          model: data?.model ?? null,
          reason: data?.reason ?? 'unknown',
          features: {
            ai_deep_plan: Boolean(data?.features?.ai_deep_plan),
            concierge: Boolean(data?.features?.concierge),
            guardian: Boolean(data?.features?.guardian),
            reconciler: Boolean(data?.features?.reconciler),
          },
        });
      })
      .catch(() => {
        if (active) {
          setCapabilities({ ...DEFAULT_CAPABILITIES, reason: 'unavailable' });
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  return { capabilities, loading };
}
