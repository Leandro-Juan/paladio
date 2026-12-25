"use client";

import React, { useState } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import styles from './GuardianAlertBanner.module.css';

export interface GuardianOption {
  option_id: string;
  strategy: string;
  title: string;
  summary?: string;
  walking_delta_mins?: number;
  budget_delta?: number;
}

export interface GuardianRunPayload {
  id: string;
  summary?: string | null;
  trigger_type?: string | null;
  interrupt_payload?: {
    headline?: string;
    options?: GuardianOption[];
  } | null;
}

interface GuardianAlertBannerProps {
  run: GuardianRunPayload;
  onResolve: (runId: string, action: 'apply' | 'dismiss', optionId?: string) => Promise<void>;
}

export function GuardianAlertBanner({ run, onResolve }: GuardianAlertBannerProps) {
  const { t } = useTranslation();
  const [submitting, setSubmitting] = useState(false);

  const options = run.interrupt_payload?.options ?? [];
  const headline = run.interrupt_payload?.headline || run.summary || t('langgraph.guardian_default_headline');

  const handleAction = async (action: 'apply' | 'dismiss', optionId?: string) => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onResolve(run.id, action, optionId);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section className={styles.banner} aria-live="polite" aria-label={t('langgraph.guardian_title')}>
      <div className={styles.header}>
        <span className={styles.eyebrow}>
          <span aria-hidden="true">{'// '}</span>
          {t('langgraph.guardian_title')}
        </span>
        <button
          type="button"
          className={styles.btnGhost}
          disabled={submitting}
          onClick={() => handleAction('dismiss')}
        >
          {t('langgraph.guardian_dismiss')}
        </button>
      </div>

      <p className={styles.headline}>{headline}</p>

      <div className={styles.optionsList}>
        {options.map((opt) => (
          <div key={opt.option_id} className={styles.optionCard}>
            <div>
              <h4 className={styles.optionTitle}>{opt.title}</h4>
              {opt.summary && <p className={styles.optionSummary}>{opt.summary}</p>}
              <div className={styles.deltas}>
                <span>
                  {t('langgraph.guardian_walk_delta', {
                    mins: opt.walking_delta_mins ?? 0,
                  })}
                </span>
                <span>
                  {t('langgraph.guardian_budget_delta', {
                    amount: opt.budget_delta ?? 0,
                  })}
                </span>
              </div>
            </div>
            <div className={styles.actions}>
              <button
                type="button"
                className={styles.btnPrimary}
                disabled={submitting}
                onClick={() => handleAction('apply', opt.option_id)}
              >
                {t('langgraph.guardian_apply_option')}
              </button>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
