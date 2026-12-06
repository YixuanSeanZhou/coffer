"use client";

import * as React from "react";
import { usePathname } from "next/navigation";
import { accountsApi } from "@/lib/api";
import { useAuth } from "@/components/AuthProvider";

const STORAGE_KEY = "ledger_active_currency";

export interface CurrencyMeta {
  code: string;
  flag: string;
  name: string;
  symbol: string;
  /** e.g. "🇺🇸 US Dollar" or "🌐 BRL Ledger" */
  label: string;
  /** e.g. "🇺🇸 USD Ledger" */
  ledgerLabel: string;
}

const KNOWN_CURRENCIES: Record<
  string,
  { flag: string; name: string; symbol: string }
> = {
  USD: { flag: "🇺🇸", name: "US Dollar", symbol: "$" },
  CAD: { flag: "🇨🇦", name: "Canadian Dollar", symbol: "CA$" },
  EUR: { flag: "🇪🇺", name: "Euro", symbol: "€" },
  GBP: { flag: "🇬🇧", name: "British Pound", symbol: "£" },
  JPY: { flag: "🇯🇵", name: "Japanese Yen", symbol: "¥" },
  CNY: { flag: "🇨🇳", name: "Chinese Yuan", symbol: "CN¥" },
  AUD: { flag: "🇦🇺", name: "Australian Dollar", symbol: "A$" },
  CHF: { flag: "🇨🇭", name: "Swiss Franc", symbol: "CHF" },
  HKD: { flag: "🇭🇰", name: "Hong Kong Dollar", symbol: "HK$" },
  SGD: { flag: "🇸🇬", name: "Singapore Dollar", symbol: "S$" },
  NZD: { flag: "🇳🇿", name: "New Zealand Dollar", symbol: "NZ$" },
  MXN: { flag: "🇲🇽", name: "Mexican Peso", symbol: "MX$" },
  INR: { flag: "🇮🇳", name: "Indian Rupee", symbol: "₹" },
  KRW: { flag: "🇰🇷", name: "South Korean Won", symbol: "₩" },
  SEK: { flag: "🇸🇪", name: "Swedish Krona", symbol: "kr" },
  NOK: { flag: "🇳🇴", name: "Norwegian Krone", symbol: "kr" },
  DKK: { flag: "🇩🇰", name: "Danish Krone", symbol: "kr" },
  PLN: { flag: "🇵🇱", name: "Polish Zloty", symbol: "zł" },
  BRL: { flag: "🇧🇷", name: "Brazilian Real", symbol: "R$" },
  TWD: { flag: "🇹🇼", name: "New Taiwan Dollar", symbol: "NT$" },
};

export const COMMON_CURRENCY_CODES = [
  "USD",
  "CAD",
  "EUR",
  "GBP",
  "JPY",
  "CNY",
  "AUD",
  "CHF",
] as const;

export function normalizeCurrencyCode(
  raw: string | null | undefined,
  fallback: string = "USD"
): string {
  const cleaned = (raw ?? "").trim().toUpperCase();
  if (/^[A-Z]{3}$/.test(cleaned)) {
    return cleaned;
  }
  const fb = fallback.trim().toUpperCase();
  return /^[A-Z]{3}$/.test(fb) ? fb : "USD";
}

export function getCurrencyMeta(code: string): CurrencyMeta {
  const normalized = normalizeCurrencyCode(code);
  const known = KNOWN_CURRENCIES[normalized];
  if (known) {
    return {
      code: normalized,
      flag: known.flag,
      name: known.name,
      symbol: known.symbol,
      label: `${known.flag} ${known.name}`,
      ledgerLabel: `${known.flag} ${normalized} Ledger`,
    };
  }
  return {
    code: normalized,
    flag: "🌐",
    name: `${normalized} Ledger`,
    symbol: normalized,
    label: `🌐 ${normalized} Ledger`,
    ledgerLabel: `🌐 ${normalized} Ledger`,
  };
}

function extractRouteCurrency(pathname: string | null): string | null {
  if (!pathname) return null;
  const match = pathname.match(/^\/ledgers\/([^/]+)/i);
  if (!match) return null;
  let decoded = match[1];
  try {
    decoded = decodeURIComponent(match[1]);
  } catch {
    // keep raw segment
  }
  const upper = decoded.trim().toUpperCase();
  return /^[A-Z]{3}$/.test(upper) ? upper : null;
}

function mergeCurrencyList(
  currencies: Array<string | null | undefined>,
  baseCurrency: string
): string[] {
  const seen = new Set<string>();
  const ordered: string[] = [];

  for (const raw of currencies) {
    const cleaned = (raw ?? "").trim().toUpperCase();
    if (/^[A-Z]{3}$/.test(cleaned) && !seen.has(cleaned)) {
      seen.add(cleaned);
      ordered.push(cleaned);
    }
  }

  if (ordered.length === 0) {
    ordered.push(normalizeCurrencyCode(baseCurrency));
  }

  return ordered;
}

export interface CurrencyContextValue {
  activeCurrency: string;
  setActiveCurrency: (code: string) => void;
  availableCurrencies: string[];
  isLoadingCurrencies: boolean;
  refreshCurrencies: () => Promise<string[]>;
  getCurrencyMeta: (code: string) => CurrencyMeta;
}

const CurrencyContext = React.createContext<CurrencyContextValue | undefined>(
  undefined
);

export function CurrencyProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const { user, household, isAuthenticated } = useAuth();

  const baseCurrency = normalizeCurrencyCode(household?.base_currency, "USD");
  const routeCurrency = React.useMemo(
    () => extractRouteCurrency(pathname),
    [pathname]
  );

  const [activeCurrency, setActiveCurrencyState] = React.useState<string>(
    () => routeCurrency ?? baseCurrency
  );
  const [availableCurrencies, setAvailableCurrencies] = React.useState<
    string[]
  >(() => [routeCurrency ?? baseCurrency]);
  const [isLoadingCurrencies, setIsLoadingCurrencies] =
    React.useState<boolean>(false);

  const hasHydratedStorageRef = React.useRef(false);
  const previousUserIdRef = React.useRef<string | null>(user?.id ?? null);

  const persistCurrency = React.useCallback((code: string) => {
    try {
      if (typeof window !== "undefined") {
        window.localStorage.setItem(STORAGE_KEY, code);
      }
    } catch {
      // Ignore storage quota/privacy-mode errors
    }
  }, []);

  const setActiveCurrency = React.useCallback(
    (code: string) => {
      const normalized = normalizeCurrencyCode(code, baseCurrency);
      setActiveCurrencyState((prev) =>
        prev === normalized ? prev : normalized
      );
      persistCurrency(normalized);
    },
    [baseCurrency, persistCurrency]
  );

  // Hydrate initial selection from localStorage (unless URL specifies /ledgers/[currency])
  React.useEffect(() => {
    if (hasHydratedStorageRef.current) return;
    hasHydratedStorageRef.current = true;

    if (routeCurrency) {
      setActiveCurrencyState(routeCurrency);
      persistCurrency(routeCurrency);
      return;
    }

    try {
      const stored = window.localStorage.getItem(STORAGE_KEY);
      if (stored && /^[A-Z]{3}$/i.test(stored.trim())) {
        setActiveCurrencyState(stored.trim().toUpperCase());
      }
    } catch {
      // Ignore storage read errors
    }
  }, [persistCurrency, routeCurrency]);

  // Keep activeCurrency synced whenever user visits /ledgers/[currency]
  React.useEffect(() => {
    if (!routeCurrency) return;
    setActiveCurrencyState((prev) =>
      prev === routeCurrency ? prev : routeCurrency
    );
    persistCurrency(routeCurrency);
  }, [persistCurrency, routeCurrency]);

  // Reset currency state when switching users or signing out
  React.useEffect(() => {
    const currentUserId = user?.id ?? null;
    if (previousUserIdRef.current !== currentUserId) {
      previousUserIdRef.current = currentUserId;
      if (!currentUserId) {
        setAvailableCurrencies(["USD"]);
        setActiveCurrencyState("USD");
      }
    }
  }, [user?.id]);

  const refreshCurrencies = React.useCallback(async (): Promise<string[]> => {
    if (!isAuthenticated) {
      const fallbackList = [baseCurrency];
      setAvailableCurrencies(fallbackList);
      return fallbackList;
    }

    setIsLoadingCurrencies(true);
    try {
      const res = await accountsApi.list();
      const fromApi =
        res.available_currencies && res.available_currencies.length > 0
          ? res.available_currencies
          : (res.accounts ?? []).map((a) => a.currency);

      const merged = mergeCurrencyList(fromApi, baseCurrency);
      setAvailableCurrencies(merged);

      // If not locked to a /ledgers/[currency] route and activeCurrency is not among available currencies,
      // gently switch to the first available currency (e.g., if user's only currency is CAD)
      if (!routeCurrency) {
        setActiveCurrencyState((current) => {
          if (merged.includes(current)) {
            return current;
          }
          const next = merged.includes(baseCurrency)
            ? baseCurrency
            : merged[0];
          persistCurrency(next);
          return next;
        });
      }

      return merged;
    } catch {
      const fallbackList = [baseCurrency];
      setAvailableCurrencies((prev) => (prev.length > 0 ? prev : fallbackList));
      return fallbackList;
    } finally {
      setIsLoadingCurrencies(false);
    }
  }, [baseCurrency, isAuthenticated, persistCurrency, routeCurrency]);

  // Automatically fetch available_currencies whenever user authenticates
  React.useEffect(() => {
    if (!isAuthenticated) return;
    void refreshCurrencies();
  }, [isAuthenticated, refreshCurrencies]);

  const value = React.useMemo<CurrencyContextValue>(
    () => ({
      activeCurrency,
      setActiveCurrency,
      availableCurrencies,
      isLoadingCurrencies,
      refreshCurrencies,
      getCurrencyMeta,
    }),
    [
      activeCurrency,
      setActiveCurrency,
      availableCurrencies,
      isLoadingCurrencies,
      refreshCurrencies,
    ]
  );

  return (
    <CurrencyContext.Provider value={value}>
      {children}
    </CurrencyContext.Provider>
  );
}

export function useCurrency(): CurrencyContextValue {
  const ctx = React.useContext(CurrencyContext);
  if (!ctx) {
    throw new Error("useCurrency must be used within a CurrencyProvider");
  }
  return ctx;
}
