"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  ArrowLeftRight,
  Building2,
  Globe,
  KeyRound,
  LayoutDashboard,
  Loader2,
  LogOut,
  Menu,
  PieChart,
  Sparkles,
  TrendingUp,
  Upload,
  Wallet,
  X,
} from "lucide-react";
import { useAuth } from "@/components/AuthProvider";
import { getCurrencyMeta, useCurrency } from "@/components/CurrencyProvider";
import {
  CompanionProvider,
  useCompanion,
} from "@/components/assistant/CompanionContext";
import { LedgerCompanion } from "@/components/assistant/LedgerCompanion";
import { ConnectBankButton } from "@/components/plaid/ConnectBankButton";
import { cn } from "@/lib/utils";

interface NavItem {
  href: string;
  label: string;
  description: string;
  icon: React.ComponentType<{ className?: string }>;
}

const NAV_ITEMS: NavItem[] = [
  {
    href: "/",
    label: "Overview & Cash Flow",
    description: "Sankey, burn rate & trends",
    icon: LayoutDashboard,
  },
  {
    href: "/transactions",
    label: "Transactions",
    description: "Ledger & category overrides",
    icon: ArrowLeftRight,
  },
  {
    href: "/investments",
    label: "Investments",
    description: "Portfolio, holdings & dividends",
    icon: PieChart,
  },
  {
    href: "/accounts",
    label: "Accounts & Connections",
    description: "Plaid links & balances",
    icon: Building2,
  },
  {
    href: "/imports",
    label: "CSV Import",
    description: "Statements & offline accounts",
    icon: Upload,
  },
  {
    href: "/net-worth",
    label: "Net Worth",
    description: "Assets vs. liabilities",
    icon: TrendingUp,
  },
  {
    href: "/setup",
    label: "Setup & API Keys",
    description: "Self-host guide & BYOK keys",
    icon: KeyRound,
  },
];

export interface AppShellProps {
  children: React.ReactNode;
  onDataRefresh?: () => void;
}

export function AppShell({ children, onDataRefresh }: AppShellProps) {
  return (
    <CompanionProvider>
      <AppShellContent onDataRefresh={onDataRefresh}>{children}</AppShellContent>
    </CompanionProvider>
  );
}

function AppShellContent({ children, onDataRefresh }: AppShellProps) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, household, isLoading, isAuthenticated, logout } = useAuth();
  const {
    activeCurrency,
    setActiveCurrency,
    availableCurrencies,
    refreshCurrencies,
  } = useCurrency();
  const { openCompanion, isOpen: isCompanionOpen } = useCompanion();
  const [mobileMenuOpen, setMobileMenuOpen] = React.useState(false);

  const handleGlobalSyncComplete = React.useCallback(() => {
    void refreshCurrencies();
    onDataRefresh?.();
  }, [onDataRefresh, refreshCurrencies]);

  // Include activeCurrency in sidebar currency list if user navigated directly to /ledgers/<NEW_ISO>
  const sidebarCurrencies = React.useMemo(() => {
    if (availableCurrencies.includes(activeCurrency)) {
      return availableCurrencies;
    }
    return [...availableCurrencies, activeCurrency];
  }, [availableCurrencies, activeCurrency]);

  const activeMeta = getCurrencyMeta(activeCurrency);
  const isLedgerRoute = pathname.startsWith("/ledgers/");

  // In-place 1-click currency switch for /transactions, /accounts, /net-worth, /investments
  const handleQuickCurrencyChange = (nextCode: string) => {
    setActiveCurrency(nextCode);
    if (pathname.startsWith("/ledgers/")) {
      router.push(`/ledgers/${encodeURIComponent(nextCode)}`);
    }
  };

  if (isLoading || !isAuthenticated) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-slate-950 text-slate-300">
        <div className="flex items-center gap-3 rounded-2xl border border-slate-800/80 bg-slate-900/70 px-6 py-4 shadow-card">
          <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
          <span className="text-sm font-medium">Loading Coffer...</span>
        </div>
      </div>
    );
  }

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between overflow-hidden">
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto pr-0.5">
        {/* Brand */}
        <div className="flex items-center justify-between px-2">
          <Link href="/" className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-400 to-emerald-600 text-slate-950 shadow-glow">
              <Wallet className="h-5 w-5 stroke-[2.25]" />
            </div>
            <div>
              <span className="block text-sm font-bold tracking-tight text-slate-100">
                Coffer
              </span>
              <span className="block text-[10px] font-medium uppercase tracking-widest text-emerald-400/90">
                Cash Flow OS
              </span>
            </div>
          </Link>
          <button
            type="button"
            onClick={() => setMobileMenuOpen(false)}
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-slate-100 lg:hidden"
            aria-label="Close navigation"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Household pill + 1-click Active Currency Switcher */}
        <div className="rounded-xl border border-slate-800/90 bg-slate-950/70 px-3.5 py-2.5">
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Household Workspace
          </p>
          <div className="mt-1 flex items-center justify-between gap-2">
            <p className="truncate text-sm font-semibold text-slate-100">
              {household?.name ?? "My Household"}
            </p>
            {sidebarCurrencies.length > 1 ? (
              <select
                aria-label="Active currency filter"
                value={activeCurrency}
                onChange={(e) => handleQuickCurrencyChange(e.target.value)}
                className="h-6 shrink-0 whitespace-nowrap cursor-pointer rounded-md border border-emerald-500/35 bg-emerald-500/10 px-1.5 font-mono text-[11px] font-semibold text-emerald-300 focus:border-emerald-400 focus:outline-none"
              >
                {sidebarCurrencies.map((code) => {
                  const m = getCurrencyMeta(code);
                  return (
                    <option
                      key={code}
                      value={code}
                      className="bg-slate-900 text-slate-100"
                    >
                      {m.flag} {code}
                    </option>
                  );
                })}
              </select>
            ) : (
              <span className="inline-flex items-center gap-1 rounded-md border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                <span>{activeMeta.flag}</span>
                <span>{activeCurrency}</span>
              </span>
            )}
          </div>
          {sidebarCurrencies.length > 1 && (
            <div className="mt-2 flex flex-wrap gap-1 border-t border-slate-800/80 pt-2">
              {sidebarCurrencies.map((code) => {
                const m = getCurrencyMeta(code);
                const selected = code === activeCurrency;
                return (
                  <button
                    key={code}
                    type="button"
                    onClick={() => handleQuickCurrencyChange(code)}
                    title={`Filter current view to ${m.name}`}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-mono text-[10px] font-semibold transition-colors",
                      selected
                        ? "bg-emerald-500 text-slate-950 shadow-sm"
                        : "bg-slate-800/90 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                    )}
                  >
                    <span>{m.flag}</span>
                    <span>{code}</span>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Primary CTA */}
        <div className="px-0.5">
          <ConnectBankButton
            className="w-full justify-center"
            size="md"
            label="Connect Bank"
            onSyncComplete={handleGlobalSyncComplete}
          />
        </div>

        {/* Navigation Links */}
        <nav className="space-y-1" aria-label="Main navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive =
              item.href === "/"
                ? pathname === "/"
                : pathname.startsWith(item.href);

            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMobileMenuOpen(false)}
                className={cn(
                  "group flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm transition-all",
                  isActive
                    ? "border border-emerald-500/25 bg-emerald-500/10 text-emerald-300 shadow-sm"
                    : "border border-transparent text-slate-400 hover:bg-slate-800/60 hover:text-slate-100"
                )}
              >
                <Icon
                  className={cn(
                    "h-4 w-4 shrink-0 transition-colors",
                    isActive
                      ? "text-emerald-400"
                      : "text-slate-500 group-hover:text-slate-300"
                  )}
                />
                <div className="min-w-0">
                  <p className="truncate font-medium leading-tight">
                    {item.label}
                  </p>
                  <p className="truncate text-[11px] text-slate-500">
                    {item.description}
                  </p>
                </div>
              </Link>
            );
          })}
        </nav>

        {/* Dynamic Currency Ledgers Section */}
        <div className="space-y-2 border-t border-slate-800/80 pt-4">
          <div className="flex items-center justify-between px-2">
            <span className="inline-flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              <Globe className="h-3 w-3 text-emerald-400/80" />
              Currency Ledgers
            </span>
            <span className="rounded bg-slate-800/90 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
              {sidebarCurrencies.length}
            </span>
          </div>

          <nav className="space-y-1" aria-label="Currency ledgers">
            {sidebarCurrencies.map((code) => {
              const meta = getCurrencyMeta(code);
              const href = `/ledgers/${encodeURIComponent(code)}`;
              const isActiveLedger = activeCurrency === code;
              const isExactRoute =
                isLedgerRoute &&
                pathname.toUpperCase() === `/LEDGERS/${code.toUpperCase()}`;

              return (
                <Link
                  key={code}
                  href={href}
                  onClick={() => {
                    setActiveCurrency(code);
                    setMobileMenuOpen(false);
                  }}
                  className={cn(
                    "group flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-xs transition-all",
                    isExactRoute || isActiveLedger
                      ? "border border-emerald-500/30 bg-emerald-500/10 text-emerald-200 shadow-sm"
                      : "border border-transparent text-slate-400 hover:bg-slate-800/60 hover:text-slate-100"
                  )}
                >
                  <div className="flex min-w-0 items-center gap-2.5">
                    <span className="text-base leading-none" aria-hidden="true">
                      {meta.flag}
                    </span>
                    <div className="min-w-0">
                      <p className="truncate font-semibold leading-tight">
                        {code} Ledger
                      </p>
                      <p className="truncate text-[10px] text-slate-500">
                        {meta.name}
                      </p>
                    </div>
                  </div>
                  <span
                    className={cn(
                      "h-2 w-2 shrink-0 rounded-full transition-colors",
                      isActiveLedger
                        ? "bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.75)]"
                        : "bg-slate-700 group-hover:bg-slate-500"
                    )}
                    title={isActiveLedger ? "Active currency" : undefined}
                  />
                </Link>
              );
            })}
          </nav>
        </div>
      </div>

      {/* AI Shortcut + User Footer */}
      <div className="mt-4 shrink-0 space-y-3 border-t border-slate-800/80 pt-4">
        <button
          type="button"
          onClick={() => {
            setMobileMenuOpen(false);
            openCompanion();
          }}
          className={cn(
            "group flex w-full items-center justify-between gap-2.5 rounded-xl border px-3 py-2.5 text-left transition-all",
            isCompanionOpen
              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-200"
              : "border-emerald-500/25 bg-gradient-to-r from-emerald-500/10 via-slate-900/90 to-slate-900/90 text-slate-200 hover:border-emerald-400/50 hover:from-emerald-500/20 hover:text-white"
          )}
        >
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
              <Sparkles className="h-3.5 w-3.5" />
            </div>
            <div className="min-w-0">
              <p className="truncate text-xs font-semibold leading-tight text-slate-100">
                Ask AI
              </p>
              <p className="truncate text-[10px] text-slate-400">
                Ledger Companion ({activeCurrency})
              </p>
            </div>
          </div>
          <span className="rounded-md bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] font-medium text-emerald-300">
            AI
          </span>
        </button>

        <div className="flex items-center justify-between gap-2 rounded-xl px-2 py-1.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-slate-800 text-xs font-semibold text-emerald-300 ring-1 ring-slate-700">
              {(user?.display_name || user?.email || "U")
                .slice(0, 2)
                .toUpperCase()}
            </div>
            <div className="min-w-0">
              <p className="truncate text-xs font-semibold text-slate-100">
                {user?.display_name}
              </p>
              <p className="truncate text-[11px] text-slate-500">
                {user?.email}
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={() => void logout()}
            title="Sign out"
            className="rounded-lg p-2 text-slate-400 transition-colors hover:bg-slate-800 hover:text-rose-300"
          >
            <LogOut className="h-4 w-4" />
          </button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {/* Mobile Header */}
      <header className="sticky top-0 z-30 flex items-center justify-between gap-2 border-b border-slate-800/80 bg-slate-950/90 px-4 py-3 backdrop-blur-md lg:hidden">
        <div className="flex min-w-0 items-center gap-2">
          <button
            type="button"
            onClick={() => setMobileMenuOpen(true)}
            className="rounded-lg p-1.5 text-slate-300 hover:bg-slate-800"
            aria-label="Open menu"
          >
            <Menu className="h-5 w-5" />
          </button>
          <span className="truncate text-sm font-bold tracking-tight text-slate-100">
            Coffer
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {sidebarCurrencies.length > 1 ? (
            <select
              aria-label="Switch active currency"
              value={activeCurrency}
              onChange={(e) => handleQuickCurrencyChange(e.target.value)}
              className="h-8 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-2 font-mono text-xs font-semibold text-emerald-300 focus:border-emerald-400 focus:outline-none"
            >
              {sidebarCurrencies.map((code) => {
                const m = getCurrencyMeta(code);
                return (
                  <option
                    key={code}
                    value={code}
                    className="bg-slate-900 text-slate-100"
                  >
                    {m.flag} {code}
                  </option>
                );
              })}
            </select>
          ) : (
            <span className="inline-flex h-8 items-center gap-1 rounded-lg border border-slate-800 bg-slate-900 px-2 font-mono text-xs font-semibold text-emerald-300">
              <span>{activeMeta.flag}</span>
              <span>{activeCurrency}</span>
            </span>
          )}
          <button
            type="button"
            onClick={() => openCompanion()}
            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-2.5 text-xs font-semibold text-emerald-300 transition-colors hover:bg-emerald-500/20"
            aria-label="Ask AI Companion"
          >
            <Sparkles className="h-3.5 w-3.5" />
            <span className="hidden xs:inline sm:inline">Ask AI</span>
          </button>
          <ConnectBankButton
            size="sm"
            label="Connect"
            onSyncComplete={handleGlobalSyncComplete}
          />
        </div>
      </header>

      {/* Mobile Drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div
            className="fixed inset-0 bg-slate-950/80 backdrop-blur-sm"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="fixed inset-y-0 left-0 z-50 w-72 border-r border-slate-800 bg-slate-900 p-4 shadow-2xl">
            {sidebarContent}
          </aside>
        </div>
      )}

      {/* Desktop Fixed Sidebar */}
      <aside className="fixed inset-y-0 left-0 z-20 hidden w-64 border-r border-slate-800/80 bg-slate-900/60 p-4 backdrop-blur-xl lg:block">
        {sidebarContent}
      </aside>

      {/* Main Content */}
      <main className="lg:pl-64">
        <div className="mx-auto max-w-[1440px] px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          {children}
        </div>
      </main>

      {/* Global Muse-Style AI Financial Companion */}
      <LedgerCompanion onDataRefresh={handleGlobalSyncComplete} />
    </div>
  );
}
