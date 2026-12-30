"use client";

import React from 'react';
import { useTranslation } from '@/hooks/useTranslation';
import { useDeviceLocation } from '@/contexts/LocationContext';
import { PinIcon } from './icons';
import styles from './LocationToggle.module.css';

export function LocationToggle() {
  const { t } = useTranslation();
  const { enabled, toggle } = useDeviceLocation();
  const label = enabled ? t('location.toggle_on') : t('location.toggle_off');

  return (
    <button
      type="button"
      data-testid="location-toggle"
      onClick={toggle}
      aria-pressed={enabled}
      aria-label={label}
      data-tooltip={label}
      data-tooltip-position="bottom"
      className={styles.toggle}
    >
      <PinIcon size={14} />
    </button>
  );
}
