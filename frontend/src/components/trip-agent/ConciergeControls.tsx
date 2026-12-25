"use client";

import React, { useState } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import { useSlidingIndicator } from '@/hooks/useSlidingIndicator';
import { useAnimatedMount, useEscapeAndFocusReturn } from '@/hooks/useAnimatedMount';
import type { AgentServerEvent } from './types/agent';
import styles from './ConciergeControls.module.css';

interface ConciergeControlsProps {
  mode: 'concierge' | 'fast';
  onModeChange: (mode: 'concierge' | 'fast') => void;
  isWorking: boolean;
  activeStage: { specialist: string; summary: string } | null;
  checkpoints: NonNullable<AgentServerEvent['checkpoints']>;
  onListCheckpoints: () => void;
  onRewind: (checkpointId: string) => void;
}

export function ConciergeControls({
  mode,
  onModeChange,
  isWorking,
  activeStage,
  checkpoints,
  onListCheckpoints,
  onRewind,
}: ConciergeControlsProps) {
  const { t } = useTranslation();
  const [historyOpen, setHistoryOpen] = useState(false);
  const { containerRef, registerItem, indicatorStyle, isReady } =
    useSlidingIndicator<'concierge' | 'fast'>(mode);
  const popoverMount = useAnimatedMount(historyOpen, 140);
  useEscapeAndFocusReturn(historyOpen, () => setHistoryOpen(false));

  const toggleHistory = () => {
    const next = !historyOpen;
    setHistoryOpen(next);
    if (next) onListCheckpoints();
  };

  return (
    <div className={styles.bar}>
      <div className={styles.row}>
        <div
          ref={containerRef}
          className={styles.modeGroup}
          role="group"
          aria-label={t('langgraph.concierge_mode_label')}
        >
          {isReady && (
            <span
              className={styles.slidingThumb}
              style={indicatorStyle}
              aria-hidden="true"
            />
          )}
          <button
            ref={registerItem('concierge')}
            type="button"
            className={`${styles.modeBtn} ${mode === 'concierge' ? styles.modeBtnActive : ''} ${
              mode === 'concierge' && !isReady ? styles.modeBtnFallbackActive : ''
            }`}
            aria-pressed={mode === 'concierge'}
            onClick={() => onModeChange('concierge')}
          >
            {t('langgraph.concierge_mode_label')}
          </button>
          <button
            ref={registerItem('fast')}
            type="button"
            className={`${styles.modeBtn} ${mode === 'fast' ? styles.modeBtnActive : ''} ${
              mode === 'fast' && !isReady ? styles.modeBtnFallbackActive : ''
            }`}
            aria-pressed={mode === 'fast'}
            onClick={() => onModeChange('fast')}
          >
            {t('langgraph.concierge_mode_fast')}
          </button>
        </div>

        <button
          type="button"
          className={styles.historyBtn}
          onClick={toggleHistory}
          aria-expanded={historyOpen}
        >
          <svg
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
            <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
            <path d="M3 3v5h5" />
            <path d="M12 7v5l3 2" />
          </svg>
          <span>{t('langgraph.concierge_history')}</span>
          <svg
            width="11"
            height="11"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.4"
            strokeLinecap="round"
            strokeLinejoin="round"
            className={`${styles.chevron} ${historyOpen ? styles.chevronOpen : ''}`}
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>
      </div>

      {isWorking && activeStage && (
        <div className={styles.stagePill} aria-live="polite">
          <span className={styles.stageDot} aria-hidden="true" />
          <span>{activeStage.specialist.replaceAll('_', ' ')}</span>
          {activeStage.summary && (
            <span className={styles.stageSummary}>· {activeStage.summary}</span>
          )}
        </div>
      )}

      {popoverMount.shouldRender && (
        <div className={styles.popover} data-state={popoverMount.dataState} role="list">
          {checkpoints.length === 0 ? (
            <p className={styles.emptyState}>{t('langgraph.concierge_no_checkpoints')}</p>
          ) : (
            checkpoints.slice(0, 6).map((cp, idx) => {
              const id = cp.checkpoint_id || '';
              return (
                <div key={id || idx} className={styles.cpRow} role="listitem">
                  <div className={styles.cpMeta}>
                    <span className={styles.cpDot} aria-hidden="true" />
                    <span className={styles.cpText}>
                      {cp.user_message || id.slice(0, 8)}
                    </span>
                    {typeof cp.last_revision === 'number' && (
                      <span className={styles.cpRev}>rev #{cp.last_revision}</span>
                    )}
                  </div>
                  {id && (
                    <button
                      type="button"
                      className={styles.rewindBtn}
                      onClick={() => {
                        onRewind(id);
                        setHistoryOpen(false);
                      }}
                    >
                      {t('langgraph.concierge_rewind')}
                    </button>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
