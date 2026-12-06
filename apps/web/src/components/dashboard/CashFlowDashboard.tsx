"use client";

import * as React from "react";
import Link from "next/link";
import {
  Activity,
  AlertCircle,
  ArrowDownLeft,
  ArrowLeftRight,
  ArrowUpRight,
  Building2,
  CalendarRange,
  CheckCircle2,
  Flame,
  Landmark,
  PieChart,
  PiggyBank,
  RefreshCw,
  Sparkles,
  TrendingUp,
  Upload,
} from "lucide-react";
import {
  accountsApi,
  analyticsApi,
  ApiRequestError,
  categoriesApi,
} from "@/lib/api";
import {
  DATE_RANGE_PRESETS,
  formatCurrency,
  formatDate,
  formatPercent,
  getDateRangeForPreset,
  toNumber,
  type DateRangePreset,
} from "@/lib/format";
import type {
  CashFlowAnalyticsResponse,
  CashFlowGranularity,
  CategoryOut,
  RunEnrichmentResponse,
  SankeyNodeData,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import {
  getCurrencyMeta,
  normalizeCurrencyCode,
  useCurrency,
} from "@/components/CurrencyProvider";
import { useCompanion } from "@/components/assistant/CompanionContext";
import { AppShell } from "@/components/layout/AppShell";
import { CashFlowSankey } from "@/components/charts/CashFlowSankey";
import { CashFlowTrendChart } from "@/components/charts/CashFlowTrendChart";
import { CategoryBreakdownChart } from "@/components/charts/CategoryBreakdownChart";
import { SankeyTransactionsDrawer } from "@/components/dashboard/SankeyTransactionsDrawer";
import { ConnectBankButton } from "@/components/plaid/ConnectBankButton";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";

export interface CashFlowDashboardProps {
  /**
   * When rendered on `/ledgers/[currency]`, locks/syncs the dashboard to that
   * exact uppercase ISO-4217 currency code.
   */
  currencyOverride?: string;
}

export function CashFlowDashboard({
  currencyOverride,
}: CashFlowDashboardProps) {
  const { isAuthenticated } = useAuth();
  const {
    activeCurrency,
    setActiveCurrency,
    availableCurrencies,
    refreshCurrencies,
  } = useCurrency();
  const { openCompanion, setPageDateRange } = useCompanion();

  const isDedicatedLedgerRoute = Boolean(currencyOverride);
  const effectiveCurrency = currencyOverride
    ? normalizeCurrencyCode(currencyOverride, activeCurrency)
    : activeCurrency;

  // Keep global activeCurrency synced when visiting /ledgers/[currency]
  React.useEffect(() => {
    if (currencyOverride) {
      setActiveCurrency(effectiveCurrency);
    }
  }, [currencyOverride, effectiveCurrency, setActiveCurrency]);

  const [preset, setPreset] = React.useState<DateRangePreset>("90d");
  const [granularity, setGranularity] =
    React.useState<CashFlowGranularity>("month");
  const [accountCount, setAccountCount] = React.useState<number | null>(null);
  const [totalHouseholdAccounts, setTotalHouseholdAccounts] =
    React.useState<number>(0);
  const [cashFlow, setCashFlow] =
    React.useState<CashFlowAnalyticsResponse | null>(null);
  const [isLoading, setIsLoading] = React.useState<boolean>(true);
  const [error, setError] = React.useState<string | null>(null);

  const [isEnriching, setIsEnriching] = React.useState(false);
  const [enrichmentNotice, setEnrichmentNotice] =
    React.useState<RunEnrichmentResponse | null>(null);
  const [selectedSankeyNode, setSelectedSankeyNode] =
    React.useState<SankeyNodeData | null>(null);
  const [categories, setCategories] = React.useState<CategoryOut[]>([]);

  // Close drawer when switching currency ledgers
  React.useEffect(() => {
    setSelectedSankeyNode(null);
  }, [effectiveCurrency]);

  // Load categories once for inline recategorization in the Sankey drawer
  React.useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    categoriesApi
      .list()
      .then((res) => {
        if (!cancelled) setCategories(res.categories);
      })
      .catch(() => {
        // Non-blocking: drawer still displays read-only rows if categories fail
      });
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated]);

  const resolvedRange = React.useMemo(
    () => getDateRangeForPreset(preset),
    [preset]
  );

  React.useEffect(() => {
    setPageDateRange(resolvedRange.startDate, resolvedRange.endDate);
  }, [resolvedRange.startDate, resolvedRange.endDate, setPageDateRange]);

  const handleSelectPreset = (nextPreset: DateRangePreset) => {
    setPreset(nextPreset);
    const nextRange = getDateRangeForPreset(nextPreset);
    setGranularity(nextRange.defaultGranularity);
  };

  const fetchDashboard = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoading(true);
    setError(null);
    try {
      const [accountsRes, cashFlowRes] = await Promise.all([
        accountsApi.list(effectiveCurrency),
        analyticsApi.getCashFlow({
          start_date: resolvedRange.startDate,
          end_date: resolvedRange.endDate,
          granularity,
          currency: effectiveCurrency,
        }),
      ]);
      setAccountCount(accountsRes.accounts.length);
      setTotalHouseholdAccounts(
        (accountsRes.available_currencies ?? []).length > 0
          ? Math.max(
              accountsRes.accounts.length,
              (accountsRes.available_currencies ?? []).length
            )
          : accountsRes.accounts.length
      );
      setCashFlow(cashFlowRes);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load cash flow analytics."
      );
    } finally {
      setIsLoading(false);
    }
  }, [
    effectiveCurrency,
    granularity,
    isAuthenticated,
    resolvedRange.endDate,
    resolvedRange.startDate,
  ]);

  React.useEffect(() => {
    void fetchDashboard();
  }, [fetchDashboard]);

  const handleDataRefresh = React.useCallback(async () => {
    await Promise.all([refreshCurrencies(), fetchDashboard()]);
  }, [fetchDashboard, refreshCurrencies]);

  const refreshCashFlowSilently = React.useCallback(async () => {
    if (!isAuthenticated) return;
    try {
      const cashFlowRes = await analyticsApi.getCashFlow({
        start_date: resolvedRange.startDate,
        end_date: resolvedRange.endDate,
        granularity,
        currency: effectiveCurrency,
      });
      setCashFlow(cashFlowRes);
    } catch {
      // Keep current view if background refresh fails
    }
  }, [
    effectiveCurrency,
    granularity,
    isAuthenticated,
    resolvedRange.endDate,
    resolvedRange.startDate,
  ]);

  const handleRunEnrichment = async () => {
    setIsEnriching(true);
    setEnrichmentNotice(null);
    setError(null);
    try {
      const result = await analyticsApi.runEnrichment();
      setEnrichmentNotice(result);
      await fetchDashboard();
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to run enrichment pipeline."
      );
    } finally {
      setIsEnriching(false);
    }
  };

  const displayCurrency = normalizeCurrencyCode(
    cashFlow?.currency || effectiveCurrency
  );
  const currencyMeta = getCurrencyMeta(displayCurrency);

  const totalInflows = toNumber(cashFlow?.total_inflows);
  const totalOutflows = Math.abs(toNumber(cashFlow?.total_outflows));
  const fixedExpenses = Math.abs(toNumber(cashFlow?.fixed_expenses));
  const variableExpenses = Math.abs(toNumber(cashFlow?.variable_expenses));
  const netCashFlow = toNumber(cashFlow?.net_cash_flow);
  const savingsRate = toNumber(cashFlow?.savings_rate);
  const monthlyBurn = Math.abs(toNumber(cashFlow?.monthly_burn_rate));
  const liquidCash = toNumber(cashFlow?.liquid_cash);
  const runwayMonths = cashFlow?.runway_months ?? null;

  const fixedShare =
    totalOutflows > 0 ? Math.min(100, (fixedExpenses / totalOutflows) * 100) : 0;

  const showQuickLinks =
    isDedicatedLedgerRoute || availableCurrencies.length > 1;

  return (
    <AppShell onDataRefresh={() => void handleDataRefresh()}>
      <div className="space-y-6">
        {/* Page Header & Controls */}
        <div className="flex flex-col gap-4 xl:flex-row xl:items-center xl:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                {isDedicatedLedgerRoute
                  ? `${currencyMeta.flag} ${displayCurrency} Ledger`
                  : "Cash Flow Overview"}
              </h1>
              <Badge
                variant="emerald"
                className="border-emerald-500/35 bg-emerald-500/15 font-mono text-xs text-emerald-200"
              >
                <span>{currencyMeta.flag}</span>
                <span>{displayCurrency} Ledger</span>
              </Badge>
              <Badge variant="slate" className="hidden sm:inline-flex">
                <CalendarRange className="h-3 w-3" />
                {formatDate(resolvedRange.startDate, "short")} –{" "}
                {formatDate(resolvedRange.endDate, "medium")}
              </Badge>
            </div>
            <p className="mt-1 text-sm text-slate-400">
              {isDedicatedLedgerRoute
                ? `Isolated ${currencyMeta.name} inflows, fixed vs. variable spending, and cash flow runway with zero FX mixing.`
                : `Normalized ${displayCurrency} inflows, fixed vs. variable spending, and automated transfer pairing.`}
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {/* Date Range Preset Pills */}
            <div className="inline-flex flex-wrap items-center rounded-xl border border-slate-800 bg-slate-900/90 p-1">
              {DATE_RANGE_PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => handleSelectPreset(p.id)}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors",
                    preset === p.id
                      ? "bg-emerald-500 font-semibold text-slate-950 shadow-sm"
                      : "text-slate-400 hover:text-slate-100"
                  )}
                >
                  <span className="hidden sm:inline">{p.label}</span>
                  <span className="sm:hidden">{p.shortLabel}</span>
                </button>
              ))}
            </div>

            {/* Granularity switch */}
            <div className="inline-flex items-center rounded-xl border border-slate-800 bg-slate-900/90 p-1">
              {(["month", "week"] as const).map((g) => (
                <button
                  key={g}
                  type="button"
                  onClick={() => setGranularity(g)}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-xs font-medium capitalize transition-colors",
                    granularity === g
                      ? "bg-slate-800 text-white"
                      : "text-slate-400 hover:text-slate-200"
                  )}
                >
                  {g}
                </button>
              ))}
            </div>

            {/* Run Enrichment CTA */}
            <Button
              variant="secondary"
              size="md"
              isLoading={isEnriching}
              onClick={() => void handleRunEnrichment()}
            >
              {!isEnriching && (
                <Sparkles className="h-4 w-4 text-emerald-400" />
              )}
              <span>Run Enrichment</span>
            </Button>

            <Button
              variant="ghost"
              size="icon"
              onClick={() => void fetchDashboard()}
              title="Refresh analytics"
            >
              <RefreshCw
                className={cn("h-4 w-4", isLoading && "animate-spin")}
              />
            </Button>
          </div>
        </div>

        {/* Per-Currency Quick Navigation Strip */}
        {showQuickLinks && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800/80 bg-slate-900/55 px-3.5 py-2.5">
            <div className="flex items-center gap-2 text-xs text-slate-400">
              <span className="font-semibold text-slate-200">
                {currencyMeta.flag} {displayCurrency} Workspace
              </span>
              <span className="hidden text-slate-600 sm:inline">•</span>
              <span className="hidden text-slate-500 sm:inline">
                Jump directly to filtered {displayCurrency} views
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Link
                href={`/transactions?currency=${encodeURIComponent(
                  displayCurrency
                )}`}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1 text-xs font-medium text-slate-300 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/10 hover:text-emerald-200"
              >
                <ArrowLeftRight className="h-3.5 w-3.5 text-emerald-400" />
                <span>{displayCurrency} Transactions</span>
              </Link>
              <Link
                href="/accounts"
                onClick={() => setActiveCurrency(displayCurrency)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1 text-xs font-medium text-slate-300 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/10 hover:text-emerald-200"
              >
                <Building2 className="h-3.5 w-3.5 text-sky-400" />
                <span>{displayCurrency} Accounts</span>
              </Link>
              <Link
                href="/net-worth"
                onClick={() => setActiveCurrency(displayCurrency)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1 text-xs font-medium text-slate-300 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/10 hover:text-emerald-200"
              >
                <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
                <span>{displayCurrency} Net Worth</span>
              </Link>
              <Link
                href="/investments"
                onClick={() => setActiveCurrency(displayCurrency)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1 text-xs font-medium text-slate-300 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/10 hover:text-emerald-200"
              >
                <PieChart className="h-3.5 w-3.5 text-violet-400" />
                <span>{displayCurrency} Investments</span>
              </Link>
            </div>
          </div>
        )}

        {/* Enrichment Feedback Banner */}
        {enrichmentNotice && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
            <div className="flex items-center gap-2.5">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
              <span>
                Enrichment complete:{" "}
                <strong className="font-mono text-white">
                  {enrichmentNotice.transactions_categorized}
                </strong>{" "}
                transactions categorized and{" "}
                <strong className="font-mono text-white">
                  {enrichmentNotice.transfers_paired}
                </strong>{" "}
                internal transfer pairs linked.
              </span>
            </div>
            <button
              type="button"
              onClick={() => setEnrichmentNotice(null)}
              className="text-emerald-300/80 underline-offset-2 hover:text-white hover:underline"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Error Banner */}
        {error && (
          <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{error}</span>
          </div>
        )}

        {/* Empty State when 0 Accounts in this Currency */}
        {!isLoading && accountCount === 0 ? (
          <Card className="relative overflow-hidden border-slate-800/90 bg-gradient-to-br from-slate-900 via-slate-900 to-emerald-950/30">
            <CardContent className="flex flex-col items-center justify-center px-6 py-16 text-center">
              <div className="flex h-16 w-16 items-center justify-center rounded-2xl border border-emerald-500/30 bg-emerald-500/15 text-emerald-400 shadow-glow">
                <Landmark className="h-8 w-8" />
              </div>
              <h2 className="mt-6 text-2xl font-bold tracking-tight text-white">
                {totalHouseholdAccounts > 0
                  ? `No ${currencyMeta.flag} ${displayCurrency} accounts yet`
                  : "Connect your first financial institution"}
              </h2>
              <p className="mt-2 max-w-lg text-sm text-slate-400">
                {totalHouseholdAccounts > 0
                  ? `Connect a ${displayCurrency} bank via Plaid or import a ${displayCurrency} CSV statement to populate this isolated currency ledger.`
                  : "Link checking, savings, credit cards, or brokerages securely via Plaid—or launch the built-in Mock Sandbox for instant 6-month cash flow, Sankey flows, and net worth charts."}
              </p>
              <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
                <ConnectBankButton
                  size="lg"
                  label="Connect Bank Account"
                  onSyncComplete={() => void handleDataRefresh()}
                />
                <Link
                  href="/imports"
                  className="inline-flex h-11 items-center gap-2 rounded-lg border border-slate-700/80 bg-slate-800/90 px-5 text-sm font-semibold text-slate-100 transition-colors hover:bg-slate-700"
                >
                  <Upload className="h-4 w-4 text-amber-400" />
                  <span>Import {displayCurrency} CSV</span>
                </Link>
                <Link
                  href="/setup"
                  className="inline-flex h-11 items-center gap-2 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-5 text-sm font-semibold text-emerald-300 transition-colors hover:bg-emerald-500/20"
                >
                  <Sparkles className="h-4 w-4" />
                  <span>Setup &amp; API Keys Guide</span>
                </Link>
              </div>
              <p className="mt-5 text-xs text-slate-500">
                Real-time SSE backfill streams transactions asynchronously without
                blocking your workspace.
              </p>
            </CardContent>
          </Card>
        ) : (
          <>
            {/* 4 Executive KPI Cards */}
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
              {/* 1. Total Inflows */}
              <Card className="relative overflow-hidden">
                <CardContent className="p-5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                      Total Inflows
                    </span>
                    <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
                      <ArrowDownLeft className="h-4 w-4" />
                    </div>
                  </div>
                  {isLoading ? (
                    <div className="mt-3 h-8 w-32 animate-pulse rounded-lg bg-slate-800" />
                  ) : (
                    <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-emerald-400">
                      {formatCurrency(totalInflows, {
                        currency: displayCurrency,
                      })}
                    </p>
                  )}
                  <p className="mt-2 text-xs text-slate-400">
                    Salary, dividends &amp; recurring income
                  </p>
                </CardContent>
              </Card>

              {/* 2. Total Outflows with Fixed vs Variable Split */}
              <Card className="relative overflow-hidden">
                <CardContent className="p-5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                      Total Outflows
                    </span>
                    <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-rose-500/15 text-rose-400">
                      <ArrowUpRight className="h-4 w-4" />
                    </div>
                  </div>
                  {isLoading ? (
                    <div className="mt-3 h-8 w-32 animate-pulse rounded-lg bg-slate-800" />
                  ) : (
                    <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-rose-400">
                      {formatCurrency(totalOutflows, {
                        currency: displayCurrency,
                      })}
                    </p>
                  )}
                  <div className="mt-2.5 space-y-1.5">
                    <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
                      <div
                        className="bg-sky-400 transition-all"
                        style={{ width: `${fixedShare}%` }}
                      />
                      <div
                        className="bg-rose-400 transition-all"
                        style={{ width: `${Math.max(0, 100 - fixedShare)}%` }}
                      />
                    </div>
                    <div className="flex items-center justify-between font-mono text-[11px] tabular-nums text-slate-400">
                      <span>
                        <span className="text-sky-400">Fixed</span>{" "}
                        {formatCurrency(fixedExpenses, {
                          currency: displayCurrency,
                          compact: true,
                          decimals: 0,
                        })}
                      </span>
                      <span>
                        <span className="text-rose-400">Variable</span>{" "}
                        {formatCurrency(variableExpenses, {
                          currency: displayCurrency,
                          compact: true,
                          decimals: 0,
                        })}
                      </span>
                    </div>
                  </div>
                </CardContent>
              </Card>

              {/* 3. Net Cash Flow & Savings Rate */}
              <Card className="relative overflow-hidden">
                <CardContent className="p-5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                      Net Cash Flow
                    </span>
                    <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
                      <PiggyBank className="h-4 w-4" />
                    </div>
                  </div>
                  {isLoading ? (
                    <div className="mt-3 h-8 w-32 animate-pulse rounded-lg bg-slate-800" />
                  ) : (
                    <p
                      className={cn(
                        "mt-3 font-mono text-2xl font-bold tabular-nums",
                        netCashFlow >= 0 ? "text-emerald-300" : "text-rose-400"
                      )}
                    >
                      {formatCurrency(netCashFlow, {
                        currency: displayCurrency,
                        showSign: true,
                      })}
                    </p>
                  )}
                  <div className="mt-2 flex items-center justify-between gap-2">
                    <span className="text-xs text-slate-400">Savings Rate</span>
                    <Badge
                      variant={
                        savingsRate >= 20
                          ? "emerald"
                          : savingsRate >= 0
                          ? "amber"
                          : "rose"
                      }
                      className="font-mono tabular-nums"
                    >
                      {formatPercent(savingsRate, { decimals: 1 })}
                    </Badge>
                  </div>
                </CardContent>
              </Card>

              {/* 4. Monthly Burn Rate & Runway */}
              <Card className="relative overflow-hidden">
                <CardContent className="p-5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                      Monthly Burn &amp; Runway
                    </span>
                    <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-amber-500/15 text-amber-400">
                      <Flame className="h-4 w-4" />
                    </div>
                  </div>
                  {isLoading ? (
                    <div className="mt-3 h-8 w-32 animate-pulse rounded-lg bg-slate-800" />
                  ) : (
                    <div className="mt-3 flex items-baseline gap-2">
                      <p className="font-mono text-2xl font-bold tabular-nums text-slate-100">
                        {formatCurrency(monthlyBurn, {
                          currency: displayCurrency,
                          decimals: 0,
                        })}
                      </p>
                      <span className="text-xs text-slate-500">/ mo</span>
                    </div>
                  )}
                  <div className="mt-2 flex items-center justify-between text-xs text-slate-400">
                    <span>
                      Cash{" "}
                      <span className="font-mono tabular-nums text-slate-200">
                        {formatCurrency(liquidCash, {
                          currency: displayCurrency,
                          compact: true,
                          decimals: 1,
                        })}
                      </span>
                    </span>
                    <Badge variant="sky" className="shrink-0 whitespace-nowrap font-mono tabular-nums">
                      {runwayMonths !== null
                        ? `${runwayMonths.toFixed(1)} mo runway`
                        : "∞ runway"}
                    </Badge>
                  </div>
                </CardContent>
              </Card>
            </div>

            {/* Interactive Sankey Cash Flow Card */}
            <Card>
              <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <Activity className="h-4 w-4 text-emerald-400" />
                    <span>Cash Flow Sankey Diagram ({displayCurrency})</span>
                  </CardTitle>
                  <CardDescription>
                    Trace how {displayCurrency} income streams allocate into
                    fixed costs, variable spending, top categories, and net
                    savings. Click any bar or flow to inspect its transactions.
                  </CardDescription>
                </div>
                <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-emerald-400" />
                    Income / Savings
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-sky-400" />
                    Fixed Costs
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-rose-400" />
                    Variable Spending
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-violet-400" />
                    Investments
                  </span>
                  <button
                    type="button"
                    onClick={() =>
                      openCompanion({
                        prompt: `Walk me through my ${displayCurrency} Cash Flow Sankey diagram from ${resolvedRange.startDate} to ${resolvedRange.endDate}. Highlight where my income is flowing, my fixed vs. variable split, and net savings.`,
                        chartFocus: "sankey",
                        startDate: resolvedRange.startDate,
                        endDate: resolvedRange.endDate,
                      })
                    }
                    className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 transition-colors hover:border-emerald-400/50 hover:bg-emerald-500/20 hover:text-emerald-200"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>Explain plot</span>
                  </button>
                </div>
              </CardHeader>
              <CardContent>
                {isLoading ? (
                  <div className="h-[380px] w-full animate-pulse rounded-xl bg-slate-800/50" />
                ) : (
                  <CashFlowSankey
                    data={cashFlow?.sankey ?? { nodes: [], links: [] }}
                    totalInflows={totalInflows}
                    currency={displayCurrency}
                    selectedNodeId={selectedSankeyNode?.id ?? null}
                    onSelectNode={(node) => setSelectedSankeyNode(node)}
                    rightOverlayWidth={selectedSankeyNode ? 460 : 0}
                  />
                )}
              </CardContent>
            </Card>

            {/* Bottom 2-Column Analytics Grid */}
            <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
              <Card className="xl:col-span-7">
                <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <CardTitle>Inflows vs. Outflows &amp; Savings Rate</CardTitle>
                    <CardDescription>
                      Period-by-period {displayCurrency} cash flow performance (
                      {granularity}ly buckets)
                    </CardDescription>
                  </div>
                  <div className="flex items-center gap-2.5">
                    <button
                      type="button"
                      onClick={() =>
                        openCompanion({
                          prompt: `Explain my ${displayCurrency} ${granularity}ly Inflows vs. Outflows and Savings Rate trend from ${resolvedRange.startDate} to ${resolvedRange.endDate}. Highlight my strongest and weakest periods.`,
                          chartFocus: "cash_flow_trend",
                          startDate: resolvedRange.startDate,
                          endDate: resolvedRange.endDate,
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 transition-colors hover:border-emerald-400/50 hover:bg-emerald-500/20 hover:text-emerald-200"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>Explain plot</span>
                    </button>
                    <Link
                      href="/net-worth"
                      onClick={() => setActiveCurrency(displayCurrency)}
                      className="text-xs font-medium text-emerald-400 hover:text-emerald-300"
                    >
                      Net Worth →
                    </Link>
                  </div>
                </CardHeader>
                <CardContent>
                  {isLoading ? (
                    <div className="h-[320px] w-full animate-pulse rounded-xl bg-slate-800/50" />
                  ) : (
                    <CashFlowTrendChart
                      trend={cashFlow?.trend ?? []}
                      currency={displayCurrency}
                    />
                  )}
                </CardContent>
              </Card>

              <Card className="xl:col-span-5">
                <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <CardTitle>Spending by Category</CardTitle>
                    <CardDescription>
                      Top {displayCurrency} expense categories excluding paired
                      transfers
                    </CardDescription>
                  </div>
                  <div className="flex items-center gap-2.5">
                    <button
                      type="button"
                      onClick={() =>
                        openCompanion({
                          prompt: `Explain my ${displayCurrency} Spending by Category breakdown from ${resolvedRange.startDate} to ${resolvedRange.endDate}. Call out the top drivers and any areas to watch.`,
                          chartFocus: "category_breakdown",
                          startDate: resolvedRange.startDate,
                          endDate: resolvedRange.endDate,
                        })
                      }
                      className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 transition-colors hover:border-emerald-400/50 hover:bg-emerald-500/20 hover:text-emerald-200"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>Explain plot</span>
                    </button>
                    <Link
                      href={`/transactions?currency=${encodeURIComponent(
                        displayCurrency
                      )}`}
                      className="text-xs font-medium text-emerald-400 hover:text-emerald-300"
                    >
                      All Transactions →
                    </Link>
                  </div>
                </CardHeader>
                <CardContent>
                  {isLoading ? (
                    <div className="space-y-3">
                      {Array.from({ length: 5 }).map((_, i) => (
                        <div
                          key={i}
                          className="h-12 w-full animate-pulse rounded-xl bg-slate-800/50"
                        />
                      ))}
                    </div>
                  ) : (
                    <CategoryBreakdownChart
                      categories={cashFlow?.by_category ?? []}
                      startDate={resolvedRange.startDate}
                      endDate={resolvedRange.endDate}
                      currency={displayCurrency}
                    />
                  )}
                </CardContent>
              </Card>
            </div>
          </>
        )}
      </div>

      <SankeyTransactionsDrawer
        selectedNode={selectedSankeyNode}
        startDate={resolvedRange.startDate}
        endDate={resolvedRange.endDate}
        currency={displayCurrency}
        categories={categories}
        onClose={() => setSelectedSankeyNode(null)}
        onSelectNode={(node) => setSelectedSankeyNode(node)}
        onTransactionMutated={refreshCashFlowSilently}
      />
    </AppShell>
  );
}
