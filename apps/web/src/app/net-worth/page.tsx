"use client";

import * as React from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  AlertCircle,
  ArrowDownRight,
  ArrowUpRight,
  CreditCard,
  Landmark,
  RefreshCw,
  Scale,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import { accountsApi, analyticsApi, ApiRequestError } from "@/lib/api";
import {
  formatCurrency,
  formatDate,
  formatISODate,
  formatPercent,
  toNumber,
} from "@/lib/format";
import type {
  AccountOut,
  NetWorthAnalyticsResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import { getCurrencyMeta, useCurrency } from "@/components/CurrencyProvider";
import { useCompanion } from "@/components/assistant/CompanionContext";
import { AppShell } from "@/components/layout/AppShell";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";

type NetWorthRangeKey = "30d" | "90d" | "ytd" | "12m" | "all";

const RANGE_OPTIONS: Array<{ key: NetWorthRangeKey; label: string }> = [
  { key: "30d", label: "30D" },
  { key: "90d", label: "90D" },
  { key: "ytd", label: "YTD" },
  { key: "12m", label: "12M" },
  { key: "all", label: "24M / All" },
];

function resolveNetWorthDates(key: NetWorthRangeKey): {
  start_date?: string;
  end_date?: string;
} {
  const today = new Date();
  const end_date = formatISODate(today);

  if (key === "all") {
    const start = new Date(today.getFullYear() - 2, today.getMonth(), 1);
    return { start_date: formatISODate(start), end_date };
  }
  if (key === "ytd") {
    return {
      start_date: formatISODate(new Date(today.getFullYear(), 0, 1)),
      end_date,
    };
  }
  const daysBack = key === "30d" ? 30 : key === "90d" ? 90 : 365;
  const start = new Date(today);
  start.setDate(start.getDate() - daysBack);
  return { start_date: formatISODate(start), end_date };
}

interface NetWorthChartPoint {
  date: string;
  timestamp: number;
  label: string;
  assets: number;
  liabilities: number;
  net_worth: number;
}

function parseIsoUtcTimestamp(isoDate: string): number {
  const parts = isoDate.slice(0, 10).split("-").map(Number);
  if (parts.length === 3 && parts.every((n) => Number.isFinite(n))) {
    return Date.UTC(parts[0], parts[1] - 1, parts[2]);
  }
  const parsed = Date.parse(isoDate);
  return Number.isFinite(parsed) ? parsed : 0;
}

function buildEvenTimeTicks(
  minTs: number,
  maxTs: number,
  targetCount = 6
): number[] {
  if (!Number.isFinite(minTs) || !Number.isFinite(maxTs) || maxTs <= minTs) {
    return Number.isFinite(minTs) ? [minTs] : [];
  }
  const spanDays = (maxTs - minTs) / 86_400_000;
  // For multi-month views (>= 110 days), place ticks cleanly on the 1st of evenly spaced months
  if (spanDays >= 110) {
    const start = new Date(minTs);
    const end = new Date(maxTs);
    const totalMonths =
      (end.getUTCFullYear() - start.getUTCFullYear()) * 12 +
      (end.getUTCMonth() - start.getUTCMonth());
    const step = Math.max(1, Math.ceil(totalMonths / targetCount));
    const ticks: number[] = [];
    let year = start.getUTCFullYear();
    let month = start.getUTCMonth();
    // If start date is past the 15th, start month ticks on the following 1st so ticks stay inside domain
    if (start.getUTCDate() > 15) {
      month += 1;
      if (month > 11) {
        month = 0;
        year += 1;
      }
    }
    while (true) {
      const ts = Date.UTC(year, month, 1);
      if (ts > maxTs) break;
      if (ts >= minTs) {
        ticks.push(ts);
      }
      month += step;
      while (month > 11) {
        month -= 12;
        year += 1;
      }
    }
    if (ticks.length >= 2) {
      return ticks;
    }
  }

  // For shorter windows (30D / 90D), compute exact evenly spaced calendar-day ticks
  const intervals = Math.min(targetCount - 1, Math.max(1, Math.round(spanDays)));
  const stepMs = (maxTs - minTs) / intervals;
  const ticks: number[] = [];
  for (let i = 0; i <= intervals; i++) {
    const raw = minTs + stepMs * i;
    const d = new Date(raw);
    const dayTs = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
    if (ticks.length === 0 || dayTs !== ticks[ticks.length - 1]) {
      ticks.push(dayTs);
    }
  }
  return ticks;
}

function formatAxisTimestamp(ts: number, spanDays: number): string {
  const d = new Date(ts);
  if (spanDays >= 110) {
    const month = new Intl.DateTimeFormat("en-US", {
      month: "short",
      timeZone: "UTC",
    }).format(d);
    const shortYear = String(d.getUTCFullYear()).slice(-2);
    return `${month} '${shortYear}`;
  }
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(d);
}

interface NetWorthTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: NetWorthChartPoint }>;
  currency: string;
}

function NetWorthTooltip({ active, payload, currency }: NetWorthTooltipProps) {
  if (!active || !payload?.length) return null;
  const pt = payload[0].payload;
  return (
    <div className="rounded-xl border border-slate-700/90 bg-slate-950/95 p-3.5 text-xs shadow-2xl backdrop-blur-md">
      <p className="mb-2 font-semibold text-slate-100">
        {formatDate(pt.date, "medium")}
      </p>
      <div className="space-y-1.5 font-mono tabular-nums">
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-300">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            Net Worth
          </span>
          <span className="font-bold text-emerald-300">
            {formatCurrency(pt.net_worth, { currency })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-400">
            <span className="h-2 w-2 rounded-full bg-sky-400" />
            Total Assets
          </span>
          <span className="text-sky-300">
            {formatCurrency(pt.assets, { currency })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-400">
            <span className="h-2 w-2 rounded-full bg-rose-400" />
            Total Liabilities
          </span>
          <span className="text-rose-300">
            {formatCurrency(pt.liabilities, { currency })}
          </span>
        </div>
      </div>
    </div>
  );
}

export default function NetWorthPage() {
  const { isAuthenticated } = useAuth();
  const { activeCurrency, refreshCurrencies } = useCurrency();
  const { openCompanion, setPageDateRange } = useCompanion();

  const [rangeKey, setRangeKey] = React.useState<NetWorthRangeKey>("12m");
  const [data, setData] = React.useState<NetWorthAnalyticsResponse | null>(null);
  const [accounts, setAccounts] = React.useState<AccountOut[]>([]);
  const [isLoading, setIsLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const [showAssets, setShowAssets] = React.useState(true);
  const [showLiabilities, setShowLiabilities] = React.useState(false);
  const [showZeroAccounts, setShowZeroAccounts] = React.useState(false);

  const resolvedDates = React.useMemo(
    () => resolveNetWorthDates(rangeKey),
    [rangeKey]
  );

  React.useEffect(() => {
    setPageDateRange(resolvedDates.start_date, resolvedDates.end_date);
  }, [resolvedDates.start_date, resolvedDates.end_date, setPageDateRange]);

  const loadData = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoading(true);
    setError(null);
    try {
      const [nwRes, accRes] = await Promise.all([
        analyticsApi.getNetWorth({
          ...resolvedDates,
          currency: activeCurrency,
        }),
        accountsApi.list(activeCurrency),
      ]);
      setData(nwRes);
      setAccounts(accRes.accounts.filter((a) => !a.is_hidden));
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load net worth analytics."
      );
    } finally {
      setIsLoading(false);
    }
  }, [activeCurrency, isAuthenticated, resolvedDates]);

  React.useEffect(() => {
    void loadData();
  }, [loadData]);

  const currency = data?.currency || activeCurrency;
  const currencyMeta = getCurrencyMeta(currency);

  const chartData = React.useMemo<NetWorthChartPoint[]>(
    () =>
      (data?.history ?? []).map((pt) => ({
        date: pt.date,
        timestamp: parseIsoUtcTimestamp(pt.date),
        label: formatDate(pt.date, "short"),
        assets: toNumber(pt.assets),
        liabilities: Math.abs(toNumber(pt.liabilities)),
        net_worth: toNumber(pt.net_worth),
      })),
    [data]
  );

  const { xAxisTicks, chartSpanDays, yAxisDomain } = React.useMemo(() => {
    if (chartData.length === 0) {
      return {
        xAxisTicks: [] as number[],
        chartSpanDays: 0,
        yAxisDomain: ["auto", "auto"] as [number | string, number | string],
      };
    }
    const minTs = chartData[0].timestamp;
    const maxTs = chartData[chartData.length - 1].timestamp;
    const spanDays = Math.max(0, (maxTs - minTs) / 86_400_000);

    // Compute a focused Y-axis domain around visible series so real net worth shifts
    // (e.g. a $28k wire on a $480k portfolio) are clearly visible instead of compressed near the top.
    let minVal = Infinity;
    let maxVal = -Infinity;
    for (const pt of chartData) {
      const vals = [pt.net_worth];
      if (showAssets) vals.push(pt.assets);
      if (showLiabilities) vals.push(pt.liabilities);
      for (const v of vals) {
        if (v < minVal) minVal = v;
        if (v > maxVal) maxVal = v;
      }
    }
    let domain: [number | string, number | string] = ["auto", "auto"];
    if (Number.isFinite(minVal) && Number.isFinite(maxVal)) {
      const spread = Math.max(maxVal - minVal, Math.abs(maxVal) * 0.04, 1000);
      const pad = spread * 0.18;
      const lower = showLiabilities
        ? Math.min(0, minVal - pad)
        : Math.max(0, minVal - pad);
      const upper = maxVal + pad;
      domain = [Math.floor(lower), Math.ceil(upper)];
    }

    return {
      xAxisTicks: buildEvenTimeTicks(minTs, maxTs, 6),
      chartSpanDays: spanDays,
      yAxisDomain: domain,
    };
  }, [chartData, showAssets, showLiabilities]);

  const currentNetWorth = toNumber(data?.current_net_worth);
  const totalAssets = toNumber(data?.total_assets);
  const totalLiabilities = Math.abs(toNumber(data?.total_liabilities));
  const changeAmount = toNumber(data?.change_amount);
  const changePercent = toNumber(data?.change_percent);
  const isPositiveChange = changeAmount >= 0;

  const allAssetAccounts = React.useMemo(
    () =>
      accounts
        .filter((a) => a.type === "DEPOSITORY" || a.type === "INVESTMENT")
        .sort(
          (a, b) => toNumber(b.current_balance) - toNumber(a.current_balance)
        ),
    [accounts]
  );

  const allLiabilityAccounts = React.useMemo(
    () =>
      accounts
        .filter((a) => a.type === "CREDIT" || a.type === "LOAN")
        .sort(
          (a, b) =>
            Math.abs(toNumber(b.current_balance)) -
            Math.abs(toNumber(a.current_balance))
        ),
    [accounts]
  );

  const zeroBalanceCount = React.useMemo(
    () =>
      accounts.filter((a) => Math.abs(toNumber(a.current_balance)) < 0.005)
        .length,
    [accounts]
  );

  const assetAccounts = React.useMemo(
    () =>
      showZeroAccounts
        ? allAssetAccounts
        : allAssetAccounts.filter(
            (a) => Math.abs(toNumber(a.current_balance)) >= 0.005
          ),
    [allAssetAccounts, showZeroAccounts]
  );

  const liabilityAccounts = React.useMemo(
    () =>
      showZeroAccounts
        ? allLiabilityAccounts
        : allLiabilityAccounts.filter(
            (a) => Math.abs(toNumber(a.current_balance)) >= 0.005
          ),
    [allLiabilityAccounts, showZeroAccounts]
  );

  return (
    <AppShell
      onDataRefresh={() => {
        void refreshCurrencies();
        void loadData();
      }}
    >
      <div className="space-y-6">
        {/* Header */}
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                Net Worth
              </h1>
              <Badge variant="emerald" className="font-mono text-xs">
                <span>{currencyMeta.flag}</span>
                <span>{currency}</span>
              </Badge>
            </div>
            <p className="mt-1 text-sm text-slate-400">
              Historical {currency} balance sheet combining daily asset and
              liability snapshots across active {currency} accounts.
            </p>
          </div>

          <div className="flex items-center gap-2">
            <div className="inline-flex rounded-xl border border-slate-800 bg-slate-900/90 p-1">
              {RANGE_OPTIONS.map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setRangeKey(opt.key)}
                  className={cn(
                    "whitespace-nowrap rounded-lg px-3 py-1.5 text-xs font-medium transition-colors",
                    rangeKey === opt.key
                      ? "bg-emerald-500 text-slate-950 font-semibold"
                      : "text-slate-400 hover:text-slate-100"
                  )}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <Button
              variant="ghost"
              size="icon"
              onClick={() => void loadData()}
              title="Refresh net worth"
            >
              <RefreshCw
                className={cn("h-4 w-4", isLoading && "animate-spin")}
              />
            </Button>
          </div>
        </div>

        {error && (
          <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{error}</span>
          </div>
        )}

        {/* 4 KPI Cards */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Current Net Worth
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
                  <Scale className="h-4 w-4" />
                </div>
              </div>
              {isLoading ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-white">
                  {formatCurrency(currentNetWorth, { currency })}
                </p>
              )}
              <p className="mt-2 text-xs text-slate-400">
                Assets minus liabilities
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Total Assets
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
                  <Landmark className="h-4 w-4" />
                </div>
              </div>
              {isLoading ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-sky-300">
                  {formatCurrency(totalAssets, { currency })}
                </p>
              )}
              <p className="mt-2 text-xs text-slate-400">
                {assetAccounts.length} depository & investment accounts
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Total Liabilities
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-rose-500/15 text-rose-400">
                  <CreditCard className="h-4 w-4" />
                </div>
              </div>
              {isLoading ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-rose-400">
                  {formatCurrency(totalLiabilities, { currency })}
                </p>
              )}
              <p className="mt-2 text-xs text-slate-400">
                {liabilityAccounts.length} credit & loan accounts
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Period Change
                </span>
                <div
                  className={cn(
                    "flex h-8 w-8 items-center justify-center rounded-lg",
                    isPositiveChange
                      ? "bg-emerald-500/15 text-emerald-400"
                      : "bg-rose-500/15 text-rose-400"
                  )}
                >
                  {isPositiveChange ? (
                    <ArrowUpRight className="h-4 w-4" />
                  ) : (
                    <ArrowDownRight className="h-4 w-4" />
                  )}
                </div>
              </div>
              {isLoading ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p
                  className={cn(
                    "mt-3 font-mono text-2xl font-bold tabular-nums",
                    isPositiveChange ? "text-emerald-400" : "text-rose-400"
                  )}
                >
                  {formatCurrency(changeAmount, { currency, showSign: true })}
                </p>
              )}
              <div className="mt-2 flex items-center justify-between">
                <span className="text-xs text-slate-400">
                  Over selected window
                </span>
                <Badge
                  variant={isPositiveChange ? "emerald" : "rose"}
                  className="font-mono tabular-nums"
                >
                  {formatPercent(changePercent, {
                    showSign: true,
                    decimals: 2,
                  })}
                </Badge>
              </div>
            </CardContent>
          </Card>
        </div>

        {/* Main Interactive Area/Line Chart */}
        <Card>
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle className="flex items-center gap-2">
                <TrendingUp className="h-4 w-4 text-emerald-400" />
                <span>Net Worth Trajectory</span>
              </CardTitle>
              <CardDescription>
                Daily balance snapshots for net worth, total assets, and
                liabilities
              </CardDescription>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300">
                <span className="h-2 w-2 rounded-full bg-emerald-400" />
                Net Worth
              </span>
              <button
                type="button"
                onClick={() => setShowAssets((v) => !v)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                  showAssets
                    ? "border-sky-500/30 bg-sky-500/10 text-sky-300"
                    : "border-slate-800 bg-slate-950/60 text-slate-500"
                )}
              >
                <span className="h-2 w-2 rounded-full bg-sky-400" />
                Assets
              </button>
              <button
                type="button"
                onClick={() => setShowLiabilities((v) => !v)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                  showLiabilities
                    ? "border-rose-500/30 bg-rose-500/10 text-rose-300"
                    : "border-slate-800 bg-slate-950/60 text-slate-500"
                )}
              >
                <span className="h-2 w-2 rounded-full bg-rose-400" />
                Liabilities
              </button>
              <button
                type="button"
                onClick={() =>
                  openCompanion({
                    prompt: `Explain my ${currency} Net Worth trend from ${resolvedDates.start_date} to ${resolvedDates.end_date}. Summarize what is driving changes across my assets and liabilities.`,
                    chartFocus: "net_worth",
                    startDate: resolvedDates.start_date,
                    endDate: resolvedDates.end_date,
                  })
                }
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 transition-colors hover:border-emerald-400/50 hover:bg-emerald-500/20 hover:text-emerald-200"
              >
                <Sparkles className="h-3.5 w-3.5" />
                <span>Explain trend</span>
              </button>
            </div>
          </CardHeader>

          <CardContent>
            {isLoading ? (
              <div className="h-[380px] w-full animate-pulse rounded-xl bg-slate-800/50" />
            ) : chartData.length === 0 ? (
              <div className="flex h-[340px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 px-6 text-center">
                <p className="text-sm font-medium text-slate-300">
                  No historical net worth snapshots yet
                </p>
                <p className="mt-1 max-w-md text-xs text-slate-500">
                  Connect your accounts to start generating historical balance
                  snapshots and tracking your household net worth curve.
                </p>
              </div>
            ) : (
              <div className="h-[380px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <ComposedChart
                    data={chartData}
                    margin={{ top: 12, right: 12, left: 4, bottom: 4 }}
                  >
                    <defs>
                      <linearGradient
                        id="netWorthAreaGrad"
                        x1="0"
                        y1="0"
                        x2="0"
                        y2="1"
                      >
                        <stop
                          offset="5%"
                          stopColor="#10b981"
                          stopOpacity={0.35}
                        />
                        <stop
                          offset="95%"
                          stopColor="#10b981"
                          stopOpacity={0.0}
                        />
                      </linearGradient>
                    </defs>

                    <CartesianGrid
                      strokeDasharray="3 3"
                      stroke="#1e293b"
                      vertical={false}
                    />
                    <XAxis
                      dataKey="timestamp"
                      type="number"
                      scale="time"
                      domain={["dataMin", "dataMax"]}
                      ticks={xAxisTicks}
                      tickFormatter={(ts: number) =>
                        formatAxisTimestamp(ts, chartSpanDays)
                      }
                      stroke="#64748b"
                      fontSize={11}
                      tickLine={false}
                      axisLine={false}
                      padding={{ left: 10, right: 10 }}
                    />
                    <YAxis
                      domain={yAxisDomain}
                      stroke="#64748b"
                      fontSize={11}
                      tickLine={false}
                      axisLine={false}
                      tickFormatter={(v: number) =>
                        formatCurrency(v, {
                          currency,
                          compact: true,
                          decimals: 0,
                        })
                      }
                    />
                    <Tooltip content={<NetWorthTooltip currency={currency} />} />

                    <Area
                      type="monotone"
                      dataKey="net_worth"
                      name="Net Worth"
                      stroke="#10b981"
                      strokeWidth={2.5}
                      fill="url(#netWorthAreaGrad)"
                      activeDot={{ r: 5, fill: "#10b981", stroke: "#020617", strokeWidth: 2 }}
                    />

                    {showAssets && (
                      <Line
                        type="monotone"
                        dataKey="assets"
                        name="Assets"
                        stroke="#38bdf8"
                        strokeWidth={1.75}
                        strokeDasharray="4 4"
                        dot={false}
                        activeDot={{ r: 4, fill: "#38bdf8" }}
                      />
                    )}

                    {showLiabilities && (
                      <Line
                        type="monotone"
                        dataKey="liabilities"
                        name="Liabilities"
                        stroke="#f43f5e"
                        strokeWidth={1.75}
                        dot={false}
                        activeDot={{ r: 4, fill: "#f43f5e" }}
                      />
                    )}
                  </ComposedChart>
                </ResponsiveContainer>
              </div>
            )}
          </CardContent>
        </Card>

        {/* Balance Sheet Breakdown */}
        {zeroBalanceCount > 0 && (
          <div className="flex items-center justify-end">
            <button
              type="button"
              onClick={() => setShowZeroAccounts((v) => !v)}
              className="text-xs font-medium text-slate-400 underline-offset-2 transition-colors hover:text-emerald-300 hover:underline"
            >
              {showZeroAccounts
                ? `Hide ${zeroBalanceCount} empty ($0) account${
                    zeroBalanceCount === 1 ? "" : "s"
                  }`
                : `Show ${zeroBalanceCount} empty ($0) account${
                    zeroBalanceCount === 1 ? "" : "s"
                  }`}
            </button>
          </div>
        )}
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>Asset Accounts</span>
                <span className="font-mono text-sm tabular-nums text-sky-300">
                  {formatCurrency(totalAssets, { currency })}
                </span>
              </CardTitle>
              <CardDescription>
                Checking, savings, and investment balances
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {assetAccounts.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-500">
                  No visible asset accounts connected.
                </p>
              ) : (
                assetAccounts.map((acc) => {
                  const bal = toNumber(acc.current_balance);
                  const share = totalAssets > 0 ? (bal / totalAssets) * 100 : 0;
                  return (
                    <div
                      key={acc.id}
                      className="rounded-xl border border-slate-800/70 bg-slate-950/50 px-3.5 py-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <p className="truncate text-sm font-medium text-slate-100">
                            {acc.name}
                            {acc.mask && (
                              <span className="ml-1.5 font-mono text-xs text-slate-500">
                                •••• {acc.mask}
                              </span>
                            )}
                          </p>
                          <p className="text-xs text-slate-500">
                            {acc.institution_name} ·{" "}
                            {/\b(certificate\s+of\s+deposit|term\s+deposit|gic|cd)\b/i.test(
                              `${acc.subtype || ""} ${acc.name || ""}`
                            )
                              ? "CD · Investment"
                              : acc.subtype || acc.type}
                          </p>
                        </div>
                        <div className="text-right font-mono tabular-nums">
                          <p className="text-sm font-semibold text-slate-100">
                            {formatCurrency(bal, { currency: acc.currency })}
                          </p>
                          <p className="text-[11px] text-slate-400">
                            {formatPercent(share, { decimals: 1 })}
                          </p>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center justify-between">
                <span>Liability Accounts</span>
                <span className="font-mono text-sm tabular-nums text-rose-400">
                  {formatCurrency(totalLiabilities, { currency })}
                </span>
              </CardTitle>
              <CardDescription>
                Credit cards, lines of credit, and loans
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-2.5">
              {liabilityAccounts.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-500">
                  No visible liability accounts connected.
                </p>
              ) : (
                liabilityAccounts.map((acc) => {
                  const bal = Math.abs(toNumber(acc.current_balance));
                  const share =
                    totalLiabilities > 0 ? (bal / totalLiabilities) * 100 : 0;
                  return (
                    <div
                      key={acc.id}
                      className="rounded-xl border border-slate-800/70 bg-slate-950/50 px-3.5 py-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <p className="truncate text-sm font-medium text-slate-100">
                            {acc.name}
                            {acc.mask && (
                              <span className="ml-1.5 font-mono text-xs text-slate-500">
                                •••• {acc.mask}
                              </span>
                            )}
                          </p>
                          <p className="text-xs text-slate-500">
                            {acc.institution_name} ·{" "}
                            {/\b(certificate\s+of\s+deposit|term\s+deposit|gic|cd)\b/i.test(
                              `${acc.subtype || ""} ${acc.name || ""}`
                            )
                              ? "CD · Investment"
                              : acc.subtype || acc.type}
                          </p>
                        </div>
                        <div className="text-right font-mono tabular-nums">
                          <p className="text-sm font-semibold text-rose-300">
                            {formatCurrency(bal, { currency: acc.currency })}
                          </p>
                          <p className="text-[11px] text-slate-400">
                            {formatPercent(share, { decimals: 1 })}
                          </p>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </AppShell>
  );
}
