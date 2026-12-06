import type { CashFlowGranularity } from "./types";

export function toNumber(value: string | number | null | undefined): number {
  if (value === null || value === undefined || value === "") return 0;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

export interface FormatCurrencyOptions {
  currency?: string;
  compact?: boolean;
  showSign?: boolean;
  decimals?: number;
}

const ZERO_DECIMAL_CURRENCIES = new Set([
  "JPY",
  "KRW",
  "VND",
  "CLP",
  "ISK",
  "TWD",
  "HUF",
  "IDR",
]);

function sanitizeIsoCurrency(currency?: string | null): string {
  const cleaned = (currency ?? "").trim().toUpperCase();
  if (/^[A-Z]{3}$/.test(cleaned)) {
    return cleaned;
  }
  return "USD";
}

export function formatCurrency(
  value: string | number | null | undefined,
  optionsOrCurrency: FormatCurrencyOptions | string = {}
): string {
  const options: FormatCurrencyOptions =
    typeof optionsOrCurrency === "string"
      ? { currency: optionsOrCurrency }
      : optionsOrCurrency;

  const normalizedCurrency = sanitizeIsoCurrency(options.currency);
  const isZeroDecimal = ZERO_DECIMAL_CURRENCIES.has(normalizedCurrency);
  const compact = options.compact ?? false;
  const showSign = options.showSign ?? false;
  const defaultDecimals = compact ? 1 : isZeroDecimal ? 0 : 2;
  const decimals = options.decimals ?? defaultDecimals;

  const num = toNumber(value);
  const abs = Math.abs(num);
  const useCompact = compact && abs >= 1000;
  const minDigits = useCompact ? Math.min(decimals, 1) : decimals;
  const maxDigits = useCompact ? Math.min(decimals, 1) : decimals;

  let formattedAbs: string;
  try {
    const formatter = new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: normalizedCurrency,
      currencyDisplay: "symbol",
      notation: useCompact ? "compact" : "standard",
      minimumFractionDigits: minDigits,
      maximumFractionDigits: maxDigits,
    });
    formattedAbs = formatter.format(abs);
  } catch {
    // Graceful fallback for non-standard or unsupported 3-letter ISO codes
    const fallbackFormatter = new Intl.NumberFormat("en-US", {
      notation: useCompact ? "compact" : "standard",
      minimumFractionDigits: minDigits,
      maximumFractionDigits: maxDigits,
    });
    formattedAbs = `${normalizedCurrency} ${fallbackFormatter.format(abs)}`;
  }

  if (num < 0) return `-${formattedAbs}`;
  if (showSign && num > 0) return `+${formattedAbs}`;
  return formattedAbs;
}

export function formatCompactCurrency(
  value: string | number | null | undefined,
  currency: string = "USD"
): string {
  return formatCurrency(value, { currency, compact: true, decimals: 1 });
}

export interface FormatPercentOptions {
  showSign?: boolean;
  decimals?: number;
}

export function formatPercent(
  value: number | string | null | undefined,
  options: FormatPercentOptions = {}
): string {
  const { showSign = false, decimals = 1 } = options;
  const num = toNumber(value);
  const sign = showSign && num > 0 ? "+" : "";
  return `${sign}${num.toFixed(decimals)}%`;
}

export function formatISODate(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function formatDate(
  isoDate: string | null | undefined,
  style: "short" | "medium" | "monthYear" = "medium"
): string {
  if (!isoDate) return "—";
  // Parse YYYY-MM-DD in local time to prevent UTC day-shift
  const datePart = isoDate.slice(0, 10);
  const parts = datePart.split("-").map(Number);
  const date =
    parts.length === 3 && !parts.some(Number.isNaN)
      ? new Date(parts[0], parts[1] - 1, parts[2])
      : new Date(isoDate);

  if (Number.isNaN(date.getTime())) return isoDate;

  if (style === "short") {
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      day: "numeric",
    }).format(date);
  }
  if (style === "monthYear") {
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      year: "numeric",
    }).format(date);
  }
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(date);
}

export function formatPeriodLabel(period: string): string {
  if (!period) return "";
  // Format "YYYY-MM"
  if (/^\d{4}-\d{2}$/.test(period)) {
    const [y, m] = period.split("-").map(Number);
    const d = new Date(y, m - 1, 1);
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      year: "2-digit",
    }).format(d);
  }
  // Format "YYYY-MM-DD"
  if (/^\d{4}-\d{2}-\d{2}$/.test(period)) {
    return formatDate(period, "short");
  }
  return period;
}

export function formatRelativeTime(isoTimestamp: string | null | undefined): string {
  if (!isoTimestamp) return "Never synced";
  const date = new Date(isoTimestamp);
  if (Number.isNaN(date.getTime())) return isoTimestamp;

  const diffSeconds = Math.floor((Date.now() - date.getTime()) / 1000);
  if (diffSeconds < 30) return "Just now";
  if (diffSeconds < 60) return `${diffSeconds}s ago`;
  const diffMinutes = Math.floor(diffSeconds / 60);
  if (diffMinutes < 60) return `${diffMinutes}m ago`;
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours}h ago`;
  const diffDays = Math.floor(diffHours / 24);
  if (diffDays < 7) return `${diffDays}d ago`;
  return formatDate(isoTimestamp, "medium");
}

export type DateRangePreset =
  | "this_month"
  | "last_month"
  | "30d"
  | "90d"
  | "ytd"
  | "12m";

export interface DateRangePresetMeta {
  id: DateRangePreset;
  label: string;
  shortLabel: string;
}

export const DATE_RANGE_PRESETS: DateRangePresetMeta[] = [
  { id: "this_month", label: "This Month", shortLabel: "MTD" },
  { id: "last_month", label: "Last Month", shortLabel: "Last Mo" },
  { id: "30d", label: "Trailing 30D", shortLabel: "30D" },
  { id: "90d", label: "Trailing 90D", shortLabel: "90D" },
  { id: "ytd", label: "Year to Date", shortLabel: "YTD" },
  { id: "12m", label: "Trailing 12M", shortLabel: "12M" },
];

export interface ResolvedDateRange {
  startDate: string;
  endDate: string;
  defaultGranularity: CashFlowGranularity;
}

export function getDateRangeForPreset(
  preset: DateRangePreset,
  now: Date = new Date()
): ResolvedDateRange {
  const year = now.getFullYear();
  const month = now.getMonth();
  const today = new Date(year, month, now.getDate());

  switch (preset) {
    case "this_month": {
      const start = new Date(year, month, 1);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(today),
        defaultGranularity: "week",
      };
    }
    case "last_month": {
      const start = new Date(year, month - 1, 1);
      const end = new Date(year, month, 0);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(end),
        defaultGranularity: "week",
      };
    }
    case "30d": {
      const start = new Date(today);
      start.setDate(start.getDate() - 29);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(today),
        defaultGranularity: "week",
      };
    }
    case "90d": {
      const start = new Date(today);
      start.setDate(start.getDate() - 89);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(today),
        defaultGranularity: "month",
      };
    }
    case "ytd": {
      const start = new Date(year, 0, 1);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(today),
        defaultGranularity: "month",
      };
    }
    case "12m": {
      const start = new Date(year, month - 11, 1);
      return {
        startDate: formatISODate(start),
        endDate: formatISODate(today),
        defaultGranularity: "month",
      };
    }
  }
}
