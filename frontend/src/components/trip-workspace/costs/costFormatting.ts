import { getCurrencyInfo } from '@/utils/currencyResolver';

export function isSuffixCurrency(currency?: string): boolean {
  return (currency || 'EUR').toUpperCase().trim() === 'EUR';
}

export function formatCostAmount(
  amount: number,
  currency: string = 'EUR',
  options?: {
    minimumFractionDigits?: number;
    maximumFractionDigits?: number;
    locale?: string;
    showPlus?: boolean;
  }
): string {
  const cur = (currency || 'EUR').toUpperCase().trim();
  const info = getCurrencyInfo(cur);
  const rawLocale = options?.locale || 'en';
  const intlLocale = rawLocale === 'en' ? 'en-US' : rawLocale;
  const minDigits = options?.minimumFractionDigits ?? 2;
  const maxDigits = options?.maximumFractionDigits ?? Math.max(minDigits, 2);
  const safeAmount = Number.isFinite(amount) ? amount : 0;
  const sign = safeAmount < 0 ? '-' : options?.showPlus && safeAmount > 0 ? '+' : '';
  const formattedNumber = Math.abs(safeAmount).toLocaleString(intlLocale, {
    minimumFractionDigits: Math.min(minDigits, maxDigits),
    maximumFractionDigits: maxDigits,
  });

  if (isSuffixCurrency(cur)) {
    return `${sign}${formattedNumber}${info.symbol}`;
  }
  return `${sign}${info.symbol}${formattedNumber}`;
}

export function formatCostMoneyParts(
  amount: number,
  currency: string = 'EUR',
  intlLocale: string = 'en-US'
) {
  const cur = (currency || 'EUR').toUpperCase().trim();
  const safeAmount = Number.isFinite(amount) ? amount : 0;

  if (isSuffixCurrency(cur)) {
    const info = getCurrencyInfo(cur);
    const maxFractionDigits = 2;
    const hasFraction = Math.abs(safeAmount - Math.round(safeAmount)) >= 0.005;
    try {
      const formatter = new Intl.NumberFormat(intlLocale, {
        minimumFractionDigits: hasFraction ? maxFractionDigits : 0,
        maximumFractionDigits: maxFractionDigits,
      });
      const parts = formatter.formatToParts(safeAmount);
      const firstMainIdx = parts.findIndex((p) => p.type === 'integer' || p.type === 'group');
      let lastMainIdx = -1;
      for (let i = parts.length - 1; i >= 0; i--) {
        if (parts[i].type === 'integer' || parts[i].type === 'group') {
          lastMainIdx = i;
          break;
        }
      }
      const leadingPart =
        firstMainIdx > 0 ? parts.slice(0, firstMainIdx).map((p) => p.value).join('') : '';
      const integerPart =
        firstMainIdx >= 0 && lastMainIdx >= firstMainIdx
          ? parts.slice(firstMainIdx, lastMainIdx + 1).map((p) => p.value).join('')
          : '0';
      const fractionPart =
        lastMainIdx >= 0 && lastMainIdx < parts.length - 1
          ? parts.slice(lastMainIdx + 1).map((p) => p.value).join('')
          : '';
      const trailingPart = `${fractionPart}${info.symbol}`;
      const formatted = `${leadingPart}${integerPart}${trailingPart}`;

      return { leadingPart, integerPart, trailingPart, formatted };
    } catch {
      const rounded = Math.round(safeAmount);
      return {
        leadingPart: '',
        integerPart: `${rounded}`,
        trailingPart: info.symbol,
        formatted: `${rounded}${info.symbol}`,
      };
    }
  }

  try {
    const currencyDigits =
      new Intl.NumberFormat(intlLocale, {
        style: 'currency',
        currency: cur,
      }).resolvedOptions().maximumFractionDigits ?? 2;
    const maxFractionDigits = Math.min(2, currencyDigits);
    const hasFraction = maxFractionDigits > 0 && Math.abs(safeAmount - Math.round(safeAmount)) >= 0.005;
    const formatter = new Intl.NumberFormat(intlLocale, {
      style: 'currency',
      currency: cur,
      minimumFractionDigits: hasFraction ? maxFractionDigits : 0,
      maximumFractionDigits: maxFractionDigits,
    });
    const parts = formatter.formatToParts(safeAmount);
    const firstMainIdx = parts.findIndex((p) => p.type === 'integer' || p.type === 'group');
    let lastMainIdx = -1;
    for (let i = parts.length - 1; i >= 0; i--) {
      if (parts[i].type === 'integer' || parts[i].type === 'group') {
        lastMainIdx = i;
        break;
      }
    }
    const leadingPart =
      firstMainIdx > 0 ? parts.slice(0, firstMainIdx).map((p) => p.value).join('') : '';
    const integerPart =
      firstMainIdx >= 0 && lastMainIdx >= firstMainIdx
        ? parts.slice(firstMainIdx, lastMainIdx + 1).map((p) => p.value).join('')
        : '0';
    const trailingPart =
      lastMainIdx >= 0 && lastMainIdx < parts.length - 1
        ? parts.slice(lastMainIdx + 1).map((p) => p.value).join('')
        : '';
    const formatted = parts.map((p) => p.value).join('');

    return { leadingPart, integerPart, trailingPart, formatted };
  } catch {
    const rounded = Math.round(safeAmount);
    return {
      leadingPart: '',
      integerPart: `${rounded}`,
      trailingPart: ` ${cur}`,
      formatted: `${rounded} ${cur}`,
    };
  }
}
