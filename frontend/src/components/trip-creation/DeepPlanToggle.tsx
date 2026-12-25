"use client";

import React from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import { useSlidingIndicator } from '@/hooks/useSlidingIndicator';
import styles from './DeepPlanToggle.module.css';

interface DeepPlanToggleProps {
  value: boolean;
  onChange: (aiDeepPlan: boolean) => void;
  llmAvailable: boolean;
  providerLabel?: string | null;
}

export function DeepPlanToggle({
  value,
  onChange,
  llmAvailable,
}: DeepPlanToggleProps) {
  const { t } = useTranslation();
  const activeKey: 'standard' | 'deep' = value && llmAvailable ? 'deep' : 'standard';
  const { containerRef, registerItem, indicatorStyle, isReady } =
    useSlidingIndicator<'standard' | 'deep'>(activeKey, [llmAvailable]);

  return (
    <div className={styles.wrapper} role="group" aria-label={t('langgraph.deep_plan_group_label')}>
      <div className={styles.toggleRow} ref={containerRef}>
        {isReady && (
          <span
            className={styles.slidingThumb}
            style={indicatorStyle}
            aria-hidden="true"
          />
        )}
        <button
          ref={registerItem('standard')}
          type="button"
          className={`${styles.option} ${activeKey === 'standard' ? styles.optionActive : ''} ${
            activeKey === 'standard' && !isReady ? styles.optionFallbackActive : ''
          }`}
          aria-pressed={activeKey === 'standard'}
          onClick={() => onChange(false)}
        >
          <svg
            className={styles.optionIcon}
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
          </svg>
          <span>{t('langgraph.mode_standard_fast')}</span>
        </button>
        <button
          ref={registerItem('deep')}
          type="button"
          className={`${styles.option} ${activeKey === 'deep' ? styles.optionActive : ''} ${
            activeKey === 'deep' && !isReady ? styles.optionFallbackActive : ''
          }`}
          aria-pressed={activeKey === 'deep'}
          disabled={!llmAvailable}
          title={
            llmAvailable
              ? t('langgraph.deep_plan_tooltip_ready')
              : t('langgraph.deep_plan_tooltip_unavailable')
          }
          onClick={() => {
            if (llmAvailable) onChange(true);
          }}
        >
          <svg
            className={styles.optionIcon}
            width="13"
            height="13"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M12 3l2.2 5.8L20 11l-5.8 2.2L12 19l-2.2-5.8L4 11l5.8-2.2L12 3z" />
          </svg>
          <span>{t('langgraph.mode_ai_deep_plan')}</span>
        </button>
      </div>
    </div>
  );
}
