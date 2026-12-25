"use client";

import React, { useState } from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import styles from './BatchReconcileDiff.module.css';

export interface ReconcileTicket {
  item_id: string;
  title: string;
  ticket_type?: string;
  confirmation_code?: string | null;
  source_filename?: string;
  duplicate?: boolean;
}

export interface ReconcileExpense {
  item_id: string;
  description: string;
  amount: number;
  currency: string;
  source_filename?: string;
}

export interface ReconcileConflict {
  type: string;
  message: string;
  severity?: string;
}

export interface ReconcileDiffPayload {
  proposed_tickets?: ReconcileTicket[];
  proposed_expenses?: ReconcileExpense[];
  conflicts?: ReconcileConflict[];
}

interface BatchReconcileDiffProps {
  diff: ReconcileDiffPayload;
  onConfirm: (selectedIds: string[]) => Promise<void>;
  onDismiss: () => Promise<void>;
}

export function BatchReconcileDiff({
  diff,
  onConfirm,
  onDismiss,
}: BatchReconcileDiffProps) {
  const { t } = useTranslation();
  const tickets = diff.proposed_tickets ?? [];
  const expenses = diff.proposed_expenses ?? [];
  const conflicts = diff.conflicts ?? [];

  const [selected, setSelected] = useState<Set<string>>(() => {
    const ids = new Set<string>();
    for (const tk of tickets) {
      if (!tk.duplicate) ids.add(tk.item_id);
    }
    for (const ex of expenses) ids.add(ex.item_id);
    return ids;
  });
  const [submitting, setSubmitting] = useState(false);

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleConfirm = async () => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onConfirm(Array.from(selected));
    } finally {
      setSubmitting(false);
    }
  };

  const handleDismiss = async () => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onDismiss();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className={styles.container} role="region" aria-label={t('langgraph.reconciler_title')}>
      <span className={styles.eyebrow}>
        <span aria-hidden="true">{'// '}</span>
        {t('langgraph.reconciler_title')}
      </span>

      {conflicts.length > 0 && (
        <div className={styles.conflictBox} role="alert">
          {conflicts.map((c, idx) => (
            <div key={`${c.type}-${idx}`}>{c.message}</div>
          ))}
        </div>
      )}

      <div className={styles.list}>
        {tickets.map((tk) => (
          <label key={tk.item_id} className={styles.row}>
            <input
              type="checkbox"
              checked={selected.has(tk.item_id)}
              onChange={() => toggle(tk.item_id)}
            />
            <div className={styles.meta}>
              <span>{tk.title}</span>
              <span className={styles.sub}>
                {(tk.ticket_type ?? 'ticket').toUpperCase()}
                {tk.confirmation_code ? ` · ${tk.confirmation_code}` : ''}
                {tk.source_filename ? ` · ${tk.source_filename}` : ''}
              </span>
            </div>
          </label>
        ))}

        {expenses.map((ex) => (
          <label key={ex.item_id} className={styles.row}>
            <input
              type="checkbox"
              checked={selected.has(ex.item_id)}
              onChange={() => toggle(ex.item_id)}
            />
            <div className={styles.meta}>
              <span>{ex.description}</span>
              <span className={styles.sub}>
                {ex.amount} {ex.currency}
                {ex.source_filename ? ` · ${ex.source_filename}` : ''}
              </span>
            </div>
          </label>
        ))}
      </div>

      <div className={styles.footer}>
        <button type="button" className={styles.btnGhost} disabled={submitting} onClick={handleDismiss}>
          {t('langgraph.reconciler_dismiss')}
        </button>
        <button
          type="button"
          className={styles.btnPrimary}
          disabled={submitting || selected.size === 0}
          onClick={handleConfirm}
        >
          {t('langgraph.reconciler_confirm', { count: selected.size })}
        </button>
      </div>
    </div>
  );
}
