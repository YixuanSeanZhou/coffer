"use client";

import * as React from "react";
import Link from "next/link";
import {
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
} from "recharts";
import {
  AlertCircle,
  ArrowDownRight,
  ArrowUpRight,
  Briefcase,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Coins,
  Info,
  Layers,
  Lock,
  PieChart as PieChartIcon,
  RefreshCw,
  Search,
  Sparkles,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import { ApiRequestError, investmentsApi } from "@/lib/api";
import {
  formatCurrency,
  formatDate,
  formatPercent,
  toNumber,
} from "@/lib/format";
import type {
  AssetClassAllocationOut,
  HoldingOut,
  InvestmentAccountSummaryOut,
  InvestmentTransactionOut,
  PortfolioResponse,
  SyncInvestmentsResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import { getCurrencyMeta, useCurrency } from "@/components/CurrencyProvider";
import { useCompanion } from "@/components/assistant/CompanionContext";
import { AppShell } from "@/components/layout/AppShell";
import { ConnectBankButton } from "@/components/plaid/ConnectBankButton";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";

type ActiveTab = "holdings" | "activity";

const INV_TYPE_FILTERS = [
  { key: "", label: "All Types" },
  { key: "BUY", label: "Buy" },
  { key: "SELL", label: "Sell" },
  { key: "CASH", label: "Cash / Div" },
  { key: "FEE", label: "Fee" },
  { key: "TRANSFER", label: "Transfer" },
] as const;

const FALLBACK_COLORS = [
  "#10b981",
  "#38bdf8",
  "#8b5cf6",
  "#f59e0b",
  "#f43f5e",
  "#14b8a6",
  "#6366f1",
  "#94a3b8",
];

const ASSET_CLASS_META: Record<string, { label: string; color: string }> = {
  RETIREMENT: { label: "Retirement (401k / IRA)", color: "#a855f7" },
  EQUITY: { label: "Equities", color: "#2563eb" },
  ETF: { label: "Equity ETFs", color: "#10b981" },
  CASH_ETF: { label: "Cash & T-Bill ETFs", color: "#06b6d4" },
  BOND_ETF: { label: "Bond & Fixed Income ETFs", color: "#38bdf8" },
  COMMODITY_ETF: { label: "Gold & Commodity ETFs", color: "#eab308" },
  MUTUAL_FUND: { label: "Mutual Funds", color: "#6366f1" },
  CRYPTO: { label: "Crypto", color: "#f59e0b" },
  CD: { label: "CDs & Term Deposits", color: "#14b8a6" },
  CASH: { label: "Cash & Money Market", color: "#22d3ee" },
  DERIVATIVE: { label: "Derivatives", color: "#ec4899" },
  UNITEMIZED: { label: "Unitemized Brokerage", color: "#64748b" },
};

function getAssetClassMeta(assetClass: string): {
  label: string;
  color: string;
} {
  const key = assetClass.toUpperCase();
  return (
    ASSET_CLASS_META[key] ?? {
      label: formatAssetClassLabel(assetClass),
      color: "#64748b",
    }
  );
}

interface HoldingDisplayRow extends HoldingOut {
  isUnitemizedAccountRow?: boolean;
  displayWeightPct: number;
}

const PAGE_SIZE = 25;

function formatShares(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const num = Number(value);
  if (!Number.isFinite(num)) return String(value);
  const abs = Math.abs(num);
  const maxDecimals = abs >= 100 ? 2 : abs >= 1 ? 3 : 4;
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 0,
    maximumFractionDigits: maxDecimals,
  }).format(num);
}

function formatAssetClassLabel(assetClass: string): string {
  return assetClass
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatAccountSubtype(subtype: string | null): string {
  if (!subtype) return "Investment";
  const upper = subtype.toUpperCase();
  if (upper === "401K") return "401(k)";
  if (upper === "ROTH" || upper === "ROTH_IRA" || upper === "ROTH IRA") {
    return "Roth IRA";
  }
  if (upper === "IRA") return "IRA";
  if (upper === "HSA") return "HSA";
  if (upper === "CD") return "CD";
  return subtype
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function isCdAccountSummary(acc: InvestmentAccountSummaryOut): boolean {
  const sub = (acc.subtype || "").trim().toLowerCase();
  if (sub === "cd" || sub === "gic" || sub === "term deposit" || sub === "term_deposit") {
    return true;
  }
  return /\b(certificate\s+of\s+deposit|term\s+deposit|time\s+deposit|gic|cd)\b/i.test(
    acc.account_name
  );
}

function getInvTypeBadgeVariant(invType: string): BadgeVariant {
  switch (invType.toUpperCase()) {
    case "BUY":
      return "emerald";
    case "SELL":
      return "rose";
    case "CASH":
      return "sky";
    case "FEE":
      return "amber";
    case "TRANSFER":
      return "violet";
    default:
      return "slate";
  }
}

interface AllocationSlice extends AssetClassAllocationOut {
  numericValue: number;
  resolvedColor: string;
}

interface AllocationTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: AllocationSlice }>;
  currency: string;
}

function AllocationTooltip({
  active,
  payload,
  currency,
}: AllocationTooltipProps) {
  if (!active || !payload?.length) return null;
  const item = payload[0].payload;
  return (
    <div className="rounded-xl border border-slate-700/90 bg-slate-950/95 p-3 text-xs shadow-2xl backdrop-blur-md">
      <div className="flex items-center gap-2">
        <span
          className="h-2.5 w-2.5 rounded-full"
          style={{ backgroundColor: item.resolvedColor }}
        />
        <span className="font-semibold text-slate-100">{item.label}</span>
      </div>
      <div className="mt-2 space-y-1 font-mono tabular-nums">
        <div className="flex items-center justify-between gap-5">
          <span className="font-sans text-slate-400">Market Value</span>
          <span className="font-semibold text-white">
            {formatCurrency(item.numericValue, { currency })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-5">
          <span className="font-sans text-slate-400">Weight</span>
          <span className="text-emerald-300">
            {formatPercent(item.weight_pct, { decimals: 1 })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-5">
          <span className="font-sans text-slate-400">Positions</span>
          <span className="text-slate-200">{item.holding_count}</span>
        </div>
      </div>
      <p className="mt-2 border-t border-slate-800/80 pt-1.5 text-[10px] font-medium text-emerald-400/90">
        Click slice to filter holdings &amp; activity
      </p>
    </div>
  );
}

export default function InvestmentsPage() {
  const { isAuthenticated } = useAuth();
  const { activeCurrency, refreshCurrencies } = useCurrency();
  const { openCompanion } = useCompanion();

  // Portfolio state
  const [portfolio, setPortfolio] = React.useState<PortfolioResponse | null>(
    null
  );
  const [isLoadingPortfolio, setIsLoadingPortfolio] = React.useState(true);
  const [portfolioError, setPortfolioError] = React.useState<string | null>(
    null
  );

  // Sync state
  const [isSyncing, setIsSyncing] = React.useState(false);
  const [syncNotice, setSyncNotice] =
    React.useState<SyncInvestmentsResponse | null>(null);
  const [syncError, setSyncError] = React.useState<string | null>(null);

  // Tabs & shared interactive cross-filters
  const [activeTab, setActiveTab] = React.useState<ActiveTab>("holdings");
  const [selectedAccountId, setSelectedAccountId] = React.useState<string>("");
  const [selectedAssetClass, setSelectedAssetClass] = React.useState<string>("");
  const [showZeroAccounts, setShowZeroAccounts] = React.useState<boolean>(false);
  const [holdingsSearch, setHoldingsSearch] = React.useState("");

  // Activity table state
  const [txItems, setTxItems] = React.useState<InvestmentTransactionOut[]>([]);
  const [txTotal, setTxTotal] = React.useState(0);
  const [txPage, setTxPage] = React.useState(1);
  const [txTypeFilter, setTxTypeFilter] = React.useState("");
  const [txSearchInput, setTxSearchInput] = React.useState("");
  const [txSearch, setTxSearch] = React.useState("");
  const [isLoadingTx, setIsLoadingTx] = React.useState(false);
  const [txError, setTxError] = React.useState<string | null>(null);

  // Reset cross-filters & pagination when active currency changes
  React.useEffect(() => {
    setSelectedAccountId("");
    setSelectedAssetClass("");
    setTxPage(1);
  }, [activeCurrency]);

  // Debounce activity search input
  React.useEffect(() => {
    const timer = window.setTimeout(() => {
      setTxSearch(txSearchInput.trim());
      setTxPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [txSearchInput]);

  const loadPortfolio = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoadingPortfolio(true);
    setPortfolioError(null);
    try {
      const res = await investmentsApi.getPortfolio(activeCurrency);
      setPortfolio(res);
    } catch (err) {
      setPortfolioError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load investment portfolio."
      );
    } finally {
      setIsLoadingPortfolio(false);
    }
  }, [activeCurrency, isAuthenticated]);

  const loadTransactions = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoadingTx(true);
    setTxError(null);
    try {
      const res = await investmentsApi.listTransactions({
        account_id: selectedAccountId || undefined,
        inv_type: txTypeFilter || undefined,
        asset_class: selectedAssetClass || undefined,
        currency: activeCurrency,
        search: txSearch || undefined,
        page: txPage,
        page_size: PAGE_SIZE,
      });
      setTxItems(res.items);
      setTxTotal(res.total);
    } catch (err) {
      setTxError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load investment activity."
      );
    } finally {
      setIsLoadingTx(false);
    }
  }, [
    activeCurrency,
    isAuthenticated,
    selectedAccountId,
    selectedAssetClass,
    txPage,
    txSearch,
    txTypeFilter,
  ]);

  React.useEffect(() => {
    void loadPortfolio();
  }, [loadPortfolio]);

  React.useEffect(() => {
    void loadTransactions();
  }, [loadTransactions]);

  const handleRefreshAll = React.useCallback(() => {
    void refreshCurrencies();
    void loadPortfolio();
    void loadTransactions();
  }, [loadPortfolio, loadTransactions, refreshCurrencies]);

  const handleSyncInvestments = async () => {
    setIsSyncing(true);
    setSyncError(null);
    setSyncNotice(null);
    try {
      const res = await investmentsApi.sync();
      setSyncNotice(res);
      await Promise.all([refreshCurrencies(), loadPortfolio(), loadTransactions()]);
    } catch (err) {
      setSyncError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to sync investment holdings and activity."
      );
    } finally {
      setIsSyncing(false);
    }
  };

  const currency = portfolio?.currency || activeCurrency;
  const currencyMeta = getCurrencyMeta(currency);

  // Portfolio-wide totals & account visibility (filter out $0 accounts by default)
  const allAccounts = React.useMemo(
    () => portfolio?.by_account ?? [],
    [portfolio?.by_account]
  );

  const nonZeroAccounts = React.useMemo(
    () =>
      allAccounts.filter(
        (acc) =>
          Math.abs(toNumber(acc.market_value)) >= 0.005 || acc.holding_count > 0
      ),
    [allAccounts]
  );

  const zeroBalanceAccounts = React.useMemo(
    () =>
      allAccounts.filter(
        (acc) =>
          Math.abs(toNumber(acc.market_value)) < 0.005 && acc.holding_count === 0
      ),
    [allAccounts]
  );

  const visibleAccounts = React.useMemo(
    () => (showZeroAccounts ? allAccounts : nonZeroAccounts),
    [allAccounts, nonZeroAccounts, showZeroAccounts]
  );

  const selectedAccount = React.useMemo<InvestmentAccountSummaryOut | null>(
    () =>
      allAccounts.find((acc) => acc.account_id === selectedAccountId) ?? null,
    [allAccounts, selectedAccountId]
  );

  const portfolioTotalMarketValue = toNumber(portfolio?.total_market_value);

  // Scope holdings to selected account (when one is selected)
  const scopedHoldings = React.useMemo<HoldingOut[]>(() => {
    const all = portfolio?.holdings ?? [];
    if (!selectedAccountId) return all;
    return all.filter((h) => h.account_id === selectedAccountId);
  }, [portfolio?.holdings, selectedAccountId]);

  // Dynamic Asset Allocation slices responsive to selectedAccountId!
  // - All Accounts: uses backend by_asset_class (with dedicated Retirement (401k / IRA) + Unitemized buckets)
  // - Single Account: recomputes allocation strictly from that account's holdings (or its balance bucket if unitemized)
  const allocationSlices = React.useMemo<AllocationSlice[]>(() => {
    if (!selectedAccountId) {
      return (portfolio?.by_asset_class ?? [])
        .map((item, idx) => ({
          ...item,
          numericValue: toNumber(item.market_value),
          resolvedColor:
            item.color || FALLBACK_COLORS[idx % FALLBACK_COLORS.length],
        }))
        .filter((item) => item.numericValue > 0)
        .sort((a, b) => b.numericValue - a.numericValue);
    }

    if (scopedHoldings.length > 0) {
      const grouped = new Map<string, { mv: number; count: number }>();
      let totalMv = 0;
      for (const h of scopedHoldings) {
        const mv = toNumber(h.market_value);
        if (mv <= 0) continue;
        totalMv += mv;
        const prev = grouped.get(h.asset_class) ?? { mv: 0, count: 0 };
        grouped.set(h.asset_class, { mv: prev.mv + mv, count: prev.count + 1 });
      }
      return Array.from(grouped.entries())
        .map(([assetClass, stats], idx) => {
          const meta = getAssetClassMeta(assetClass);
          return {
            asset_class: assetClass,
            label: meta.label,
            market_value: stats.mv.toFixed(2),
            weight_pct: totalMv > 0 ? (stats.mv / totalMv) * 100 : 0,
            holding_count: stats.count,
            color: meta.color,
            numericValue: stats.mv,
            resolvedColor:
              meta.color || FALLBACK_COLORS[idx % FALLBACK_COLORS.length],
          };
        })
        .sort((a, b) => b.numericValue - a.numericValue);
    }

    if (selectedAccount && toNumber(selectedAccount.market_value) > 0) {
      const mv = toNumber(selectedAccount.market_value);
      const bucket = selectedAccount.is_retirement
        ? "RETIREMENT"
        : isCdAccountSummary(selectedAccount)
        ? "CD"
        : "UNITEMIZED";
      const meta = getAssetClassMeta(bucket);
      return [
        {
          asset_class: bucket,
          label: meta.label,
          market_value: mv.toFixed(2),
          weight_pct: 100,
          holding_count: 1,
          color: meta.color,
          numericValue: mv,
          resolvedColor: meta.color,
        },
      ];
    }

    return [];
  }, [
    portfolio?.by_asset_class,
    scopedHoldings,
    selectedAccount,
    selectedAccountId,
  ]);

  // Clear selectedAssetClass if switching accounts makes it unavailable
  React.useEffect(() => {
    if (!selectedAssetClass) return;
    if (
      allocationSlices.length > 0 &&
      !allocationSlices.some((s) => s.asset_class === selectedAssetClass)
    ) {
      setSelectedAssetClass("");
    }
  }, [allocationSlices, selectedAssetClass]);

  // Scope-aware KPIs (reacts to account selection AND asset class selection!)
  const selectedSlice = React.useMemo<AllocationSlice | null>(
    () =>
      allocationSlices.find((s) => s.asset_class === selectedAssetClass) ?? null,
    [allocationSlices, selectedAssetClass]
  );

  // Synthetic account-level rows for positive-balance accounts whose institution doesn't itemize positions (e.g. 401k)
  const scopedUnitemizedRows = React.useMemo<HoldingDisplayRow[]>(() => {
    const scopeAccounts = selectedAccount ? [selectedAccount] : nonZeroAccounts;
    return scopeAccounts
      .filter(
        (acc) => acc.holding_count === 0 && toNumber(acc.market_value) > 0
      )
      .map((acc) => {
        const isCd = isCdAccountSummary(acc);
        const bucket = acc.is_retirement
          ? "RETIREMENT"
          : isCd
          ? "CD"
          : "UNITEMIZED";
        const mv = toNumber(acc.market_value);
        return {
          id: `unitemized-${acc.account_id}`,
          account_id: acc.account_id,
          account_name: acc.account_name,
          institution_name: acc.institution_name,
          is_retirement: acc.is_retirement,
          security_id: `unitemized-sec-${acc.account_id}`,
          ticker_symbol: acc.is_retirement ? "401K" : isCd ? "CD" : "ACCT",
          security_name: acc.is_retirement
            ? `${acc.account_name} (Plan Balance — positions not itemized)`
            : isCd
            ? `${acc.account_name} (Fixed-Term Certificate of Deposit)`
            : `${acc.account_name} (Account Balance — positions not itemized)`,
          asset_class: bucket,
          allocation_bucket: bucket,
          quantity: "1",
          institution_price: null,
          market_value: acc.market_value,
          cost_basis: acc.cost_basis,
          unrealized_gain: acc.unrealized_gain,
          unrealized_gain_pct: acc.unrealized_gain_pct,
          weight_pct:
            portfolioTotalMarketValue > 0
              ? (mv / portfolioTotalMarketValue) * 100
              : 0,
          currency,
          isUnitemizedAccountRow: true,
          displayWeightPct: 0,
        };
      });
  }, [currency, nonZeroAccounts, portfolioTotalMarketValue, selectedAccount]);

  const activeScopeMarketValue = selectedAccount
    ? toNumber(selectedAccount.market_value)
    : portfolioTotalMarketValue;

  const displayedMarketValue = selectedSlice
    ? selectedSlice.numericValue
    : activeScopeMarketValue;

  const filteredHoldings = React.useMemo<HoldingDisplayRow[]>(() => {
    const q = holdingsSearch.trim().toLowerCase();
    const matchesAsset = (
      itemAssetClass: string,
      itemAllocBucket?: string | null,
      itemIsRetirement?: boolean
    ) => {
      if (!selectedAssetClass) return true;
      if (selectedAccountId) {
        return itemAssetClass.toUpperCase() === selectedAssetClass.toUpperCase();
      }
      const bucket = (
        itemAllocBucket ||
        (itemIsRetirement ? "RETIREMENT" : itemAssetClass)
      ).toUpperCase();
      return bucket === selectedAssetClass.toUpperCase();
    };

    const realRows: HoldingDisplayRow[] = scopedHoldings
      .filter((h) => matchesAsset(h.asset_class, h.allocation_bucket, h.is_retirement))
      .map((h) => ({
        ...h,
        displayWeightPct:
          activeScopeMarketValue > 0
            ? (toNumber(h.market_value) / activeScopeMarketValue) * 100
            : h.weight_pct,
      }));

    const unitemizedRows: HoldingDisplayRow[] = scopedUnitemizedRows
      .filter((r) => matchesAsset(r.asset_class, r.allocation_bucket, r.is_retirement))
      .map((r) => ({
        ...r,
        displayWeightPct:
          activeScopeMarketValue > 0
            ? (toNumber(r.market_value) / activeScopeMarketValue) * 100
            : r.weight_pct,
      }));

    return [...realRows, ...unitemizedRows]
      .filter((h) => {
        if (!q) return true;
        const hay = [
          h.ticker_symbol ?? "",
          h.security_name,
          h.asset_class,
          h.allocation_bucket ?? "",
          h.account_name,
          h.institution_name ?? "",
        ]
          .join(" ")
          .toLowerCase();
        return hay.includes(q);
      })
      .sort((a, b) => toNumber(b.market_value) - toNumber(a.market_value));
  }, [
    activeScopeMarketValue,
    holdingsSearch,
    scopedHoldings,
    scopedUnitemizedRows,
    selectedAccountId,
    selectedAssetClass,
  ]);

  // Compute scope-responsive Cost Basis, Unrealized Gain, Dividends & Position counts
  const scopeStats = React.useMemo(() => {
    const basisSource = selectedAssetClass
      ? filteredHoldings.filter((h) => !h.isUnitemizedAccountRow)
      : scopedHoldings;

    let cbSum = 0;
    let mvWithCb = 0;
    let withCb = 0;
    let missingCb = 0;

    for (const h of basisSource) {
      if (h.cost_basis !== null && h.cost_basis !== undefined) {
        withCb += 1;
        cbSum += toNumber(h.cost_basis);
        mvWithCb += toNumber(h.market_value);
      } else {
        missingCb += 1;
      }
    }

    const costBasis = withCb > 0 ? cbSum : null;
    const unrealizedGain = withCb > 0 ? mvWithCb - cbSum : null;
    const unrealizedGainPct =
      withCb > 0 && cbSum > 0 ? ((mvWithCb - cbSum) / cbSum) * 100 : null;

    const dividends = selectedAccount
      ? toNumber(selectedAccount.trailing_12m_dividends)
      : toNumber(portfolio?.trailing_12m_dividends);

    return {
      costBasis,
      unrealizedGain,
      unrealizedGainPct,
      missingCostBasisCount: missingCb,
      trailingDividends: dividends,
      positionCount: selectedAssetClass
        ? filteredHoldings.length
        : scopedHoldings.length + scopedUnitemizedRows.length,
    };
  }, [
    filteredHoldings,
    portfolio?.trailing_12m_dividends,
    scopedHoldings,
    scopedUnitemizedRows.length,
    selectedAccount,
    selectedAssetClass,
  ]);

  const totalMarketValue = displayedMarketValue;
  const totalCostBasis = scopeStats.costBasis;
  const totalUnrealizedGain = scopeStats.unrealizedGain;
  const totalUnrealizedGainPct = scopeStats.unrealizedGainPct;
  const missingCostBasisCount = scopeStats.missingCostBasisCount;
  const trailingDividends = scopeStats.trailingDividends;
  const impliedYieldPct =
    activeScopeMarketValue > 0
      ? (trailingDividends / activeScopeMarketValue) * 100
      : null;

  const isPositiveGain = (totalUnrealizedGain ?? 0) >= 0;

  // Map asset class colors for badge tinting in holdings table
  const assetClassColorMap = React.useMemo(() => {
    const map = new Map<string, string>();
    Object.entries(ASSET_CLASS_META).forEach(([key, meta]) => {
      map.set(key, meta.color);
    });
    allocationSlices.forEach((item, idx) => {
      map.set(
        item.asset_class,
        item.resolvedColor || FALLBACK_COLORS[idx % FALLBACK_COLORS.length]
      );
    });
    return map;
  }, [allocationSlices]);

  const handleToggleAccount = (accId: string) => {
    setSelectedAccountId((prev) => (prev === accId ? "" : accId));
    setTxPage(1);
  };

  const handleToggleAssetClass = (assetClass: string) => {
    setSelectedAssetClass((prev) => (prev === assetClass ? "" : assetClass));
    setTxPage(1);
  };

  const totalTxPages = Math.max(1, Math.ceil(txTotal / PAGE_SIZE));
  const txStartRow = txTotal === 0 ? 0 : (txPage - 1) * PAGE_SIZE + 1;
  const txEndRow = Math.min(txTotal, txPage * PAGE_SIZE);

  const hasAnyPortfolioData =
    (portfolio?.holdings.length ?? 0) > 0 || allAccounts.length > 0;

  return (
    <AppShell onDataRefresh={handleRefreshAll}>
      <div className="space-y-6">
        {/* Page Header */}
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                Investments &amp; Portfolio
              </h1>
              <Badge variant="emerald" className="font-mono text-xs">
                <span>{currencyMeta.flag}</span>
                <span>{currency}</span>
              </Badge>
            </div>
            <p className="mt-1 text-sm text-slate-400">
              Asset allocation, live holdings, unrealized performance, and
              brokerage activity across {currency} 401(k), IRA, and taxable
              accounts.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              variant="secondary"
              size="md"
              isLoading={isSyncing}
              onClick={() => void handleSyncInvestments()}
            >
              {!isSyncing && <RefreshCw className="h-4 w-4 text-emerald-400" />}
              <span>Sync Investments</span>
            </Button>

            <ConnectBankButton
              flowType="investments"
              label="Connect Brokerage"
              variant="primary"
              size="md"
              onSyncComplete={handleRefreshAll}
            />

            <button
              type="button"
              onClick={() =>
                openCompanion({
                  prompt: `Explain my ${currency} portfolio allocation, top holdings, unrealized gains, and trailing 12-month dividend income.`,
                  chartFocus: "portfolio",
                })
              }
              className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3.5 text-sm font-medium text-emerald-300 transition-colors hover:border-emerald-400/60 hover:bg-emerald-500/20 hover:text-emerald-200"
            >
              <Sparkles className="h-4 w-4" />
              <span>Explain portfolio</span>
            </button>
          </div>
        </div>

        {/* Status Banners */}
        {syncNotice && (
          <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-xs text-emerald-200">
            <div className="flex items-center gap-2.5">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
              <span>
                Investment sync complete — synced{" "}
                <strong className="font-mono text-white">
                  {syncNotice.connections_synced}
                </strong>{" "}
                connection(s),{" "}
                <strong className="font-mono text-white">
                  {syncNotice.holdings_synced}
                </strong>{" "}
                holdings, and{" "}
                <strong className="font-mono text-white">
                  {syncNotice.transactions_synced}
                </strong>{" "}
                investment transactions.
              </span>
            </div>
            <button
              type="button"
              onClick={() => setSyncNotice(null)}
              className="rounded p-1 text-emerald-300/80 hover:bg-emerald-500/20 hover:text-white"
              aria-label="Dismiss sync notice"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {(portfolioError || syncError) && (
          <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{syncError || portfolioError}</span>
          </div>
        )}

        {/* Active Interactive Cross-Filter Strip */}
        {(selectedAccount || selectedSlice) && (
          <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-semibold text-emerald-200">
                Active Focus:
              </span>
              {selectedAccount && (
                <button
                  type="button"
                  onClick={() => {
                    setSelectedAccountId("");
                    setTxPage(1);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-slate-950/70 px-2.5 py-1 font-medium text-emerald-200 transition-colors hover:bg-slate-900"
                >
                  <span>Account: {selectedAccount.account_name}</span>
                  <X className="h-3 w-3" />
                </button>
              )}
              {selectedSlice && (
                <button
                  type="button"
                  onClick={() => {
                    setSelectedAssetClass("");
                    setTxPage(1);
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-400/40 bg-slate-950/70 px-2.5 py-1 font-medium text-emerald-200 transition-colors hover:bg-slate-900"
                >
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: selectedSlice.resolvedColor }}
                  />
                  <span>Asset: {selectedSlice.label}</span>
                  <X className="h-3 w-3" />
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => {
                setSelectedAccountId("");
                setSelectedAssetClass("");
                setTxPage(1);
              }}
              className="font-medium text-emerald-300 underline-offset-2 hover:text-white hover:underline"
            >
              Reset to full portfolio
            </button>
          </div>
        )}

        {/* 4 KPI Cards */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {/* KPI 1: Total Portfolio / Scoped Value */}
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  {selectedSlice
                    ? selectedSlice.label
                    : selectedAccount
                    ? "Selected Account Value"
                    : "Total Portfolio Value"}
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400">
                  <Briefcase className="h-4 w-4" />
                </div>
              </div>
              {isLoadingPortfolio ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-white">
                  {formatCurrency(totalMarketValue, { currency })}
                </p>
              )}
              <p className="mt-2 text-xs text-slate-400">
                {totalCostBasis !== null ? (
                  <>
                    Tracked cost basis:{" "}
                    <span className="font-mono tabular-nums text-slate-300">
                      {formatCurrency(totalCostBasis, { currency })}
                    </span>
                  </>
                ) : (
                  "Across all linked brokerage accounts"
                )}
              </p>
            </CardContent>
          </Card>

          {/* KPI 2: Unrealized Gain / Loss */}
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Unrealized Gain / Loss
                </span>
                <div
                  className={cn(
                    "flex h-8 w-8 items-center justify-center rounded-lg",
                    totalUnrealizedGain === null
                      ? "bg-slate-800 text-slate-400"
                      : isPositiveGain
                      ? "bg-emerald-500/15 text-emerald-400"
                      : "bg-rose-500/15 text-rose-400"
                  )}
                >
                  {isPositiveGain ? (
                    <ArrowUpRight className="h-4 w-4" />
                  ) : (
                    <ArrowDownRight className="h-4 w-4" />
                  )}
                </div>
              </div>
              {isLoadingPortfolio ? (
                <div className="mt-3 h-8 w-36 animate-pulse rounded-lg bg-slate-800" />
              ) : totalUnrealizedGain === null ? (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-slate-400">
                  N/A
                </p>
              ) : (
                <div className="mt-3 flex flex-wrap items-baseline gap-2">
                  <p
                    className={cn(
                      "font-mono text-2xl font-bold tabular-nums",
                      isPositiveGain ? "text-emerald-400" : "text-rose-400"
                    )}
                  >
                    {formatCurrency(totalUnrealizedGain, {
                      currency,
                      showSign: true,
                    })}
                  </p>
                  {totalUnrealizedGainPct !== null && (
                    <Badge
                      variant={isPositiveGain ? "emerald" : "rose"}
                      className="font-mono tabular-nums"
                    >
                      {formatPercent(totalUnrealizedGainPct, {
                        showSign: true,
                        decimals: 2,
                      })}
                    </Badge>
                  )}
                </div>
              )}
              {missingCostBasisCount > 0 ? (
                <p className="mt-2 flex items-center gap-1.5 text-[11px] text-amber-300/90">
                  <Info className="h-3.5 w-3.5 shrink-0 text-amber-400" />
                  <span>
                    {missingCostBasisCount} holding
                    {missingCostBasisCount === 1 ? "" : "s"} lack cost basis
                    (e.g., 401k)
                  </span>
                </p>
              ) : (
                <p className="mt-2 text-xs text-slate-400">
                  Based on reported institution cost basis
                </p>
              )}
            </CardContent>
          </Card>

          {/* KPI 3: Trailing 12M Dividends & Interest */}
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Trailing 12M Dividends
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-sky-500/15 text-sky-400">
                  <Coins className="h-4 w-4" />
                </div>
              </div>
              {isLoadingPortfolio ? (
                <div className="mt-3 h-8 w-32 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-sky-300">
                  {formatCurrency(trailingDividends, { currency })}
                </p>
              )}
              <div className="mt-2 flex items-center justify-between gap-2 text-xs text-slate-400">
                <span>Dividends &amp; interest</span>
                {impliedYieldPct !== null && trailingDividends > 0 && (
                  <span className="font-mono text-[11px] tabular-nums text-sky-300/90">
                    ~{formatPercent(impliedYieldPct, { decimals: 2 })} yield
                  </span>
                )}
              </div>
            </CardContent>
          </Card>

          {/* KPI 4: Active Positions */}
          <Card>
            <CardContent className="p-5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Active Positions
                </span>
                <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-violet-500/15 text-violet-400">
                  <Layers className="h-4 w-4" />
                </div>
              </div>
              {isLoadingPortfolio ? (
                <div className="mt-3 h-8 w-20 animate-pulse rounded-lg bg-slate-800" />
              ) : (
                <p className="mt-3 font-mono text-2xl font-bold tabular-nums text-white">
                  {scopeStats.positionCount}
                </p>
              )}
              <p className="mt-2 text-xs text-slate-400">
                {selectedAccount
                  ? `${selectedAccount.account_name} · ${allocationSlices.length} asset ${
                      allocationSlices.length === 1 ? "class" : "classes"
                    }`
                  : `Across ${nonZeroAccounts.length} active account${
                      nonZeroAccounts.length === 1 ? "" : "s"
                    } & ${allocationSlices.length} categories`}
              </p>
            </CardContent>
          </Card>
        </div>

        {/* Empty State if no brokerage accounts or holdings yet */}
        {!isLoadingPortfolio && !hasAnyPortfolioData ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center px-6 py-16 text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl border border-emerald-500/30 bg-emerald-500/10 text-emerald-400">
                <TrendingUp className="h-7 w-7" />
              </div>
              <h2 className="mt-4 text-lg font-semibold text-white">
                No {currencyMeta.flag} {currency} investment accounts synced yet
              </h2>
              <p className="mt-1.5 max-w-md text-sm text-slate-400">
                Link your Vanguard, Fidelity, Charles Schwab, or 401(k) accounts
                via Plaid Investments (or Mock Sandbox) to visualize allocation,
                unrealized gains, and dividend income.
              </p>
              <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
                <ConnectBankButton
                  flowType="investments"
                  label="Connect Brokerage"
                  variant="primary"
                  size="md"
                  onSyncComplete={handleRefreshAll}
                />
                <Link
                  href="/imports?preset=fidelity"
                  className="inline-flex h-9 items-center gap-2 rounded-lg border border-slate-700/80 bg-slate-800/80 px-4 text-sm font-medium text-slate-200 transition-colors hover:bg-slate-700 hover:text-white"
                >
                  <Upload className="h-4 w-4 text-amber-400" />
                  <span>Import Brokerage CSV</span>
                </Link>
              </div>
            </CardContent>
          </Card>
        ) : (
          <>
            {/* Asset Allocation Donut + Investment Accounts Breakdown */}
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Asset Allocation Donut Chart */}
              <Card className="lg:col-span-5">
                <CardHeader className="flex flex-row items-start justify-between gap-2">
                  <div>
                    <CardTitle className="flex items-center gap-2">
                      <PieChartIcon className="h-4 w-4 text-emerald-400" />
                      <span>Asset Allocation</span>
                    </CardTitle>
                    <CardDescription>
                      {selectedAccount
                        ? `Allocation strictly inside ${selectedAccount.account_name}. Click any slice to filter.`
                        : "Retirement (401k / IRA) separated from liquid holdings. Click any slice to filter."}
                    </CardDescription>
                  </div>
                  {selectedSlice && (
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedAssetClass("");
                        setTxPage(1);
                      }}
                      className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-2 py-1 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/20"
                    >
                      <span>{selectedSlice.label}</span>
                      <X className="h-3 w-3" />
                    </button>
                  )}
                </CardHeader>
                <CardContent>
                  {isLoadingPortfolio ? (
                    <div className="h-[280px] w-full animate-pulse rounded-xl bg-slate-800/50" />
                  ) : allocationSlices.length === 0 ? (
                    <div className="flex h-[240px] items-center justify-center rounded-xl border border-dashed border-slate-800 text-xs text-slate-500">
                      No priced holdings available for allocation breakdown.
                    </div>
                  ) : (
                    <div className="space-y-5">
                      <div className="relative h-[220px] w-full">
                        <ResponsiveContainer width="100%" height="100%">
                          <PieChart>
                            <Pie
                              data={allocationSlices}
                              dataKey="numericValue"
                              nameKey="label"
                              cx="50%"
                              cy="50%"
                              innerRadius={64}
                              outerRadius={94}
                              paddingAngle={2}
                              stroke="#0f172a"
                              strokeWidth={2}
                              onClick={(entry: AllocationSlice) => {
                                if (entry?.asset_class) {
                                  handleToggleAssetClass(entry.asset_class);
                                }
                              }}
                              className="cursor-pointer focus:outline-none"
                            >
                              {allocationSlices.map((slice) => {
                                const isSliceSelected =
                                  selectedAssetClass === slice.asset_class;
                                const isDimmed =
                                  Boolean(selectedAssetClass) &&
                                  !isSliceSelected;
                                return (
                                  <Cell
                                    key={slice.asset_class}
                                    fill={slice.resolvedColor}
                                    fillOpacity={isDimmed ? 0.25 : 1}
                                    stroke={
                                      isSliceSelected ? "#f8fafc" : "#0f172a"
                                    }
                                    strokeWidth={isSliceSelected ? 2.5 : 2}
                                    className="cursor-pointer transition-opacity duration-150"
                                  />
                                );
                              })}
                            </Pie>
                            <Tooltip
                              content={<AllocationTooltip currency={currency} />}
                            />
                          </PieChart>
                        </ResponsiveContainer>
                        {/* Center Value Readout */}
                        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center px-8 text-center">
                          <span className="max-w-[110px] truncate text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                            {selectedSlice
                              ? selectedSlice.label
                              : selectedAccount
                              ? "Account Value"
                              : "Total Value"}
                          </span>
                          <span className="mt-0.5 font-mono text-base font-bold tabular-nums text-white">
                            {formatCurrency(totalMarketValue, {
                              currency,
                              compact: totalMarketValue >= 100000,
                              decimals: totalMarketValue >= 100000 ? 1 : 0,
                            })}
                          </span>
                        </div>
                      </div>

                      {/* Interactive Allocation Legend */}
                      <div className="space-y-2">
                        {allocationSlices.map((slice) => {
                          const isSliceSelected =
                            selectedAssetClass === slice.asset_class;
                          const isRetirementSlice =
                            slice.asset_class === "RETIREMENT";
                          return (
                            <button
                              key={slice.asset_class}
                              type="button"
                              onClick={() =>
                                handleToggleAssetClass(slice.asset_class)
                              }
                              className={cn(
                                "flex w-full items-center justify-between gap-3 rounded-xl border px-3 py-2 text-left text-xs transition-all",
                                isSliceSelected
                                  ? "border-emerald-500/60 bg-emerald-500/10 shadow-sm"
                                  : selectedAssetClass
                                  ? "border-slate-800/60 bg-slate-950/40 opacity-55 hover:opacity-100"
                                  : "border-slate-800/70 bg-slate-950/50 hover:border-slate-700 hover:bg-slate-900/70"
                              )}
                            >
                              <div className="flex min-w-0 items-center gap-2.5">
                                <span
                                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                                  style={{
                                    backgroundColor: slice.resolvedColor,
                                  }}
                                />
                                <div className="min-w-0">
                                  <div className="flex items-center gap-1.5">
                                    <p className="truncate font-medium text-slate-100">
                                      {slice.label}
                                    </p>
                                    {isRetirementSlice && (
                                      <span className="inline-flex items-center gap-0.5 rounded bg-purple-500/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide text-purple-300">
                                        <Lock className="h-2.5 w-2.5" />
                                        Locked
                                      </span>
                                    )}
                                  </div>
                                  <p className="text-[11px] text-slate-500">
                                    {slice.holding_count}{" "}
                                    {isRetirementSlice
                                      ? slice.holding_count === 1
                                        ? "plan / position"
                                        : "plans / positions"
                                      : slice.holding_count === 1
                                      ? "position"
                                      : "positions"}
                                  </p>
                                </div>
                              </div>
                              <div className="shrink-0 text-right font-mono tabular-nums">
                                <p className="font-semibold text-slate-100">
                                  {formatCurrency(slice.numericValue, {
                                    currency,
                                  })}
                                </p>
                                <p className="text-[11px] text-emerald-300">
                                  {formatPercent(slice.weight_pct, {
                                    decimals: 1,
                                  })}
                                </p>
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </CardContent>
              </Card>

              {/* Investment Accounts Breakdown */}
              <Card className="lg:col-span-7">
                <CardHeader className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <CardTitle className="flex items-center gap-2">
                      <Briefcase className="h-4 w-4 text-sky-400" />
                      <span>Investment Accounts</span>
                    </CardTitle>
                    <CardDescription>
                      Click any account to scope KPIs, Asset Allocation,
                      Holdings &amp; Activity to that account
                    </CardDescription>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {zeroBalanceAccounts.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setShowZeroAccounts((v) => !v)}
                        className="rounded-lg border border-slate-800 bg-slate-950/70 px-2.5 py-1 text-[11px] font-medium text-slate-400 transition-colors hover:border-slate-700 hover:text-slate-200"
                      >
                        {showZeroAccounts
                          ? `Hide ${zeroBalanceAccounts.length} empty ($0)`
                          : `Show ${zeroBalanceAccounts.length} empty ($0)`}
                      </button>
                    )}
                    {selectedAccount && (
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedAccountId("");
                          setTxPage(1);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
                      >
                        <span>{selectedAccount.account_name}</span>
                        <X className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                </CardHeader>
                <CardContent>
                  {isLoadingPortfolio ? (
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      {[1, 2, 3, 4].map((i) => (
                        <div
                          key={i}
                          className="h-32 animate-pulse rounded-xl bg-slate-800/50"
                        />
                      ))}
                    </div>
                  ) : visibleAccounts.length === 0 ? (
                    <div className="flex h-[240px] items-center justify-center rounded-xl border border-dashed border-slate-800 text-xs text-slate-500">
                      No active non-zero investment accounts found.
                    </div>
                  ) : (
                    <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2">
                      {visibleAccounts.map((acc) => {
                        const isSelected = selectedAccountId === acc.account_id;
                        const accGain =
                          acc.unrealized_gain !== null
                            ? toNumber(acc.unrealized_gain)
                            : null;
                        const accGainPos = (accGain ?? 0) >= 0;
                        const accValue = toNumber(acc.market_value);
                        const shareOfPortfolio =
                          portfolioTotalMarketValue > 0
                            ? (accValue / portfolioTotalMarketValue) * 100
                            : 0;

                        return (
                          <button
                            key={acc.account_id}
                            type="button"
                            onClick={() => handleToggleAccount(acc.account_id)}
                            className={cn(
                              "group flex flex-col justify-between rounded-xl border p-4 text-left transition-all",
                              isSelected
                                ? "border-emerald-500/60 bg-emerald-500/10 shadow-sm"
                                : selectedAccountId
                                ? "border-slate-800/60 bg-slate-950/40 opacity-60 hover:opacity-100"
                                : "border-slate-800/80 bg-slate-950/55 hover:border-slate-700 hover:bg-slate-900/80"
                            )}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="truncate text-sm font-semibold text-slate-100">
                                  {acc.account_name}
                                </p>
                                <p className="mt-0.5 truncate text-xs text-slate-400">
                                  {acc.institution_name || "Brokerage"}
                                  {acc.mask && (
                                    <span className="ml-1.5 font-mono text-[11px] text-slate-500">
                                      •••• {acc.mask}
                                    </span>
                                  )}
                                </p>
                              </div>
                              <Badge
                                variant={
                                  isSelected
                                    ? "emerald"
                                    : acc.is_retirement
                                    ? "violet"
                                    : "sky"
                                }
                                className="shrink-0 text-[10px]"
                              >
                                {acc.is_retirement && (
                                  <Lock className="h-2.5 w-2.5" />
                                )}
                                {formatAccountSubtype(acc.subtype)}
                              </Badge>
                            </div>

                            <div className="mt-4">
                              <div className="flex items-baseline justify-between gap-2">
                                <span className="font-mono text-lg font-bold tabular-nums text-white">
                                  {formatCurrency(accValue, { currency })}
                                </span>
                                <span className="font-mono text-[11px] tabular-nums text-slate-400">
                                  {formatPercent(shareOfPortfolio, {
                                    decimals: 1,
                                  })}{" "}
                                  of total
                                </span>
                              </div>

                              <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-slate-800/70 pt-2.5 text-xs">
                                <span className="text-slate-400">
                                  {acc.holding_count > 0
                                    ? `${acc.holding_count} position${
                                        acc.holding_count === 1 ? "" : "s"
                                      }`
                                    : accValue > 0
                                    ? "Balance only"
                                    : "0 positions"}
                                </span>
                                {accGain !== null ? (
                                  <span
                                    className={cn(
                                      "font-mono font-medium tabular-nums",
                                      accGainPos
                                        ? "text-emerald-400"
                                        : "text-rose-400"
                                    )}
                                  >
                                    {formatCurrency(accGain, {
                                      currency,
                                      showSign: true,
                                    })}
                                    {acc.unrealized_gain_pct !== null && (
                                      <span className="ml-1 text-[11px] opacity-85">
                                        (
                                        {formatPercent(acc.unrealized_gain_pct, {
                                          showSign: true,
                                          decimals: 1,
                                        })}
                                        )
                                      </span>
                                    )}
                                  </span>
                                ) : (
                                  <span className="font-mono text-[11px] text-slate-500">
                                    Basis: N/A
                                  </span>
                                )}
                              </div>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </CardContent>
              </Card>
            </div>

            {/* Holdings & Investment Activity Tabs */}
            <Card>
              <CardHeader className="space-y-4">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  {/* Segmented Tab Switcher */}
                  <div className="inline-flex rounded-xl border border-slate-800 bg-slate-950/80 p-1">
                    <button
                      type="button"
                      onClick={() => setActiveTab("holdings")}
                      className={cn(
                        "inline-flex items-center gap-2 rounded-lg px-4 py-1.5 text-xs font-semibold transition-colors",
                        activeTab === "holdings"
                          ? "bg-emerald-500 text-slate-950 shadow-sm"
                          : "text-slate-400 hover:text-slate-100"
                      )}
                    >
                      <span>Holdings</span>
                      <span
                        className={cn(
                          "rounded-md px-1.5 py-0.5 font-mono text-[10px]",
                          activeTab === "holdings"
                            ? "bg-slate-950/20 text-slate-950"
                            : "bg-slate-800 text-slate-300"
                        )}
                      >
                        {filteredHoldings.length}
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setActiveTab("activity")}
                      className={cn(
                        "inline-flex items-center gap-2 rounded-lg px-4 py-1.5 text-xs font-semibold transition-colors",
                        activeTab === "activity"
                          ? "bg-emerald-500 text-slate-950 shadow-sm"
                          : "text-slate-400 hover:text-slate-100"
                      )}
                    >
                      <span>Investment Activity</span>
                      <span
                        className={cn(
                          "rounded-md px-1.5 py-0.5 font-mono text-[10px]",
                          activeTab === "activity"
                            ? "bg-slate-950/20 text-slate-950"
                            : "bg-slate-800 text-slate-300"
                        )}
                      >
                        {txTotal}
                      </span>
                    </button>
                  </div>

                  {/* Filter Controls */}
                  <div className="flex flex-wrap items-center gap-2.5">
                    {visibleAccounts.length > 0 && (
                      <select
                        value={selectedAccountId}
                        onChange={(e) => {
                          setSelectedAccountId(e.target.value);
                          setTxPage(1);
                        }}
                        aria-label="Filter by investment account"
                        className="h-9 rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 text-xs text-slate-200 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                      >
                        <option value="">All Investment Accounts</option>
                        {visibleAccounts.map((acc) => (
                          <option key={acc.account_id} value={acc.account_id}>
                            {acc.account_name}
                            {acc.mask ? ` (•••• ${acc.mask})` : ""}
                          </option>
                        ))}
                      </select>
                    )}

                    {allocationSlices.length > 0 && (
                      <select
                        value={selectedAssetClass}
                        onChange={(e) => {
                          setSelectedAssetClass(e.target.value);
                          setTxPage(1);
                        }}
                        aria-label="Filter by asset class"
                        className="h-9 rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 text-xs text-slate-200 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                      >
                        <option value="">All Asset Classes</option>
                        {allocationSlices.map((slice) => (
                          <option
                            key={slice.asset_class}
                            value={slice.asset_class}
                          >
                            {slice.label}
                          </option>
                        ))}
                      </select>
                    )}

                    <div className="w-full sm:w-60">
                      <Input
                        value={
                          activeTab === "holdings"
                            ? holdingsSearch
                            : txSearchInput
                        }
                        onChange={(e) =>
                          activeTab === "holdings"
                            ? setHoldingsSearch(e.target.value)
                            : setTxSearchInput(e.target.value)
                        }
                        placeholder={
                          activeTab === "holdings"
                            ? "Search ticker or security..."
                            : "Search activity or ticker..."
                        }
                        leftIcon={<Search className="h-3.5 w-3.5" />}
                      />
                    </div>
                  </div>
                </div>

                {/* Activity Type Filter Pills */}
                {activeTab === "activity" && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {INV_TYPE_FILTERS.map((f) => {
                      const active = txTypeFilter === f.key;
                      return (
                        <button
                          key={f.key || "ALL"}
                          type="button"
                          onClick={() => {
                            setTxTypeFilter(f.key);
                            setTxPage(1);
                          }}
                          className={cn(
                            "rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                            active
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-slate-800 bg-slate-950/60 text-slate-400 hover:border-slate-700 hover:text-slate-200"
                          )}
                        >
                          {f.label}
                        </button>
                      );
                    })}
                  </div>
                )}
              </CardHeader>

              <CardContent className="px-0 pb-4">
                {activeTab === "holdings" ? (
                  /* HOLDINGS TABLE */
                  <div className="overflow-x-auto">
                    <table className="w-full min-w-[980px] border-collapse text-left text-xs">
                      <thead>
                        <tr className="border-y border-slate-800/80 bg-slate-950/60 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                          <th className="py-3 pl-6 pr-3">Ticker</th>
                          <th className="px-3 py-3">Security</th>
                          <th className="px-3 py-3">Asset Class</th>
                          <th className="px-3 py-3">Account</th>
                          <th className="px-3 py-3 text-right">Shares</th>
                          <th className="px-3 py-3 text-right">Price</th>
                          <th className="px-3 py-3 text-right">Cost Basis</th>
                          <th className="px-3 py-3 text-right">Market Value</th>
                          <th className="px-3 py-3 text-right">Gain / Loss</th>
                          <th className="py-3 pl-3 pr-6 text-right">Weight</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-800/60">
                        {isLoadingPortfolio ? (
                          Array.from({ length: 6 }).map((_, idx) => (
                            <tr key={idx}>
                              <td colSpan={10} className="px-6 py-3.5">
                                <div className="h-5 w-full animate-pulse rounded bg-slate-800/60" />
                              </td>
                            </tr>
                          ))
                        ) : filteredHoldings.length === 0 ? (
                          <tr>
                            <td
                              colSpan={10}
                              className="px-6 py-12 text-center text-sm text-slate-400"
                            >
                              No holdings matched your current filters.
                            </td>
                          </tr>
                        ) : (
                          filteredHoldings.map((h) => {
                            const gain =
                              h.unrealized_gain !== null
                                ? toNumber(h.unrealized_gain)
                                : null;
                            const gainPos = (gain ?? 0) >= 0;
                            const acColor =
                              assetClassColorMap.get(h.asset_class) ||
                              "#94a3b8";

                            return (
                              <tr
                                key={h.id}
                                className="transition-colors hover:bg-slate-800/35"
                              >
                                <td className="py-3.5 pl-6 pr-3 font-mono font-semibold text-white">
                                  {h.ticker_symbol ? (
                                    <span className="inline-flex rounded-md border border-slate-700/80 bg-slate-900 px-2 py-0.5 text-[11px] tracking-wide text-emerald-300">
                                      {h.ticker_symbol}
                                    </span>
                                  ) : (
                                    <span className="text-slate-500">—</span>
                                  )}
                                </td>
                                <td className="max-w-[230px] px-3 py-3.5">
                                  <p
                                    className="truncate font-medium text-slate-100"
                                    title={h.security_name}
                                  >
                                    {h.security_name}
                                  </p>
                                </td>
                                <td className="px-3 py-3.5">
                                  <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-950/70 px-2.5 py-0.5 text-[11px] font-medium text-slate-300">
                                    <span
                                      className="h-1.5 w-1.5 rounded-full"
                                      style={{ backgroundColor: acColor }}
                                    />
                                    {getAssetClassMeta(h.asset_class).label}
                                  </span>
                                </td>
                                <td className="max-w-[180px] px-3 py-3.5">
                                  <p className="truncate text-slate-200">
                                    {h.account_name}
                                  </p>
                                  {h.institution_name && (
                                    <p className="truncate text-[11px] text-slate-500">
                                      {h.institution_name}
                                    </p>
                                  )}
                                </td>
                                <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-200">
                                  {h.isUnitemizedAccountRow
                                    ? "—"
                                    : formatShares(h.quantity)}
                                </td>
                                <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-300">
                                  {h.institution_price !== null
                                    ? formatCurrency(h.institution_price, {
                                        currency: h.currency || currency,
                                      })
                                    : "N/A"}
                                </td>
                                <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-400">
                                  {h.cost_basis !== null ? (
                                    formatCurrency(h.cost_basis, {
                                      currency: h.currency || currency,
                                    })
                                  ) : (
                                    <span className="text-slate-500">N/A</span>
                                  )}
                                </td>
                                <td className="px-3 py-3.5 text-right font-mono font-semibold tabular-nums text-white">
                                  {formatCurrency(h.market_value, {
                                    currency: h.currency || currency,
                                  })}
                                </td>
                                <td className="px-3 py-3.5 text-right font-mono tabular-nums">
                                  {gain !== null ? (
                                    <div
                                      className={cn(
                                        "flex flex-col items-end",
                                        gainPos
                                          ? "text-emerald-400"
                                          : "text-rose-400"
                                      )}
                                    >
                                      <span className="font-medium">
                                        {formatCurrency(gain, {
                                          currency: h.currency || currency,
                                          showSign: true,
                                        })}
                                      </span>
                                      {h.unrealized_gain_pct !== null && (
                                        <span className="text-[10px] opacity-85">
                                          {formatPercent(
                                            h.unrealized_gain_pct,
                                            {
                                              showSign: true,
                                              decimals: 1,
                                            }
                                          )}
                                        </span>
                                      )}
                                    </div>
                                  ) : (
                                    <span className="text-slate-500">N/A</span>
                                  )}
                                </td>
                                <td className="py-3.5 pl-3 pr-6 text-right font-mono tabular-nums">
                                  <div className="flex flex-col items-end gap-1">
                                    <span className="text-slate-200">
                                      {formatPercent(h.displayWeightPct, {
                                        decimals: 1,
                                      })}
                                    </span>
                                    <div className="h-1.5 w-16 overflow-hidden rounded-full bg-slate-800">
                                      <div
                                        className="h-full rounded-full"
                                        style={{
                                          width: `${Math.min(
                                            100,
                                            Math.max(0, h.displayWeightPct)
                                          )}%`,
                                          backgroundColor: acColor,
                                        }}
                                      />
                                    </div>
                                  </div>
                                </td>
                              </tr>
                            );
                          })
                        )}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  /* INVESTMENT ACTIVITY TABLE */
                  <div className="space-y-4">
                    {txError && (
                      <div className="mx-6 flex items-center gap-2 rounded-xl border border-rose-500/35 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
                        <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
                        <span>{txError}</span>
                      </div>
                    )}

                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[920px] border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-y border-slate-800/80 bg-slate-950/60 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            <th className="py-3 pl-6 pr-3">Date</th>
                            <th className="px-3 py-3">Account</th>
                            <th className="px-3 py-3">Type</th>
                            <th className="px-3 py-3">Security / Event</th>
                            <th className="px-3 py-3 text-right">Quantity</th>
                            <th className="px-3 py-3 text-right">Price</th>
                            <th className="px-3 py-3 text-right">Fees</th>
                            <th className="py-3 pl-3 pr-6 text-right">Amount</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-800/60">
                          {isLoadingTx ? (
                            Array.from({ length: 6 }).map((_, idx) => (
                              <tr key={idx}>
                                <td colSpan={8} className="px-6 py-3.5">
                                  <div className="h-5 w-full animate-pulse rounded bg-slate-800/60" />
                                </td>
                              </tr>
                            ))
                          ) : txItems.length === 0 ? (
                            <tr>
                              <td
                                colSpan={8}
                                className="px-6 py-12 text-center text-sm text-slate-400"
                              >
                                No investment activity found for the selected
                                filters.
                              </td>
                            </tr>
                          ) : (
                            txItems.map((tx) => {
                              const amt = toNumber(tx.amount);
                              const typeUpper = tx.inv_type.toUpperCase();
                              const amountTone =
                                typeUpper === "CASH" || typeUpper === "SELL"
                                  ? "text-emerald-400"
                                  : typeUpper === "FEE"
                                  ? "text-amber-300"
                                  : amt < 0
                                  ? "text-emerald-400"
                                  : "text-slate-100";

                              return (
                                <tr
                                  key={tx.id}
                                  className="transition-colors hover:bg-slate-800/35"
                                >
                                  <td className="whitespace-nowrap py-3.5 pl-6 pr-3 font-mono tabular-nums text-slate-300">
                                    {formatDate(tx.date, "medium")}
                                  </td>
                                  <td className="max-w-[180px] px-3 py-3.5">
                                    <p className="truncate text-slate-200">
                                      {tx.account_name}
                                    </p>
                                    {tx.institution_name && (
                                      <p className="truncate text-[11px] text-slate-500">
                                        {tx.institution_name}
                                      </p>
                                    )}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-3.5">
                                    <Badge
                                      variant={getInvTypeBadgeVariant(
                                        tx.inv_type
                                      )}
                                      className="font-mono text-[10px] uppercase"
                                    >
                                      {tx.inv_type}
                                    </Badge>
                                    {tx.inv_subtype && (
                                      <p className="mt-0.5 text-[10px] capitalize text-slate-500">
                                        {tx.inv_subtype.replace(/_/g, " ")}
                                      </p>
                                    )}
                                  </td>
                                  <td className="max-w-[260px] px-3 py-3.5">
                                    <div className="flex items-center gap-2">
                                      {tx.ticker_symbol && (
                                        <span className="shrink-0 rounded border border-slate-700/80 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                                          {tx.ticker_symbol}
                                        </span>
                                      )}
                                      <span
                                        className="truncate font-medium text-slate-100"
                                        title={tx.security_name || tx.name}
                                      >
                                        {tx.security_name || tx.name}
                                      </span>
                                    </div>
                                    {tx.security_name &&
                                      tx.name &&
                                      tx.name !== tx.security_name && (
                                        <p className="mt-0.5 truncate text-[11px] text-slate-500">
                                          {tx.name}
                                        </p>
                                      )}
                                  </td>
                                  <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-300">
                                    {formatShares(tx.quantity)}
                                  </td>
                                  <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-300">
                                    {tx.price !== null && tx.price !== ""
                                      ? formatCurrency(tx.price, {
                                          currency: tx.currency || currency,
                                        })
                                      : "—"}
                                  </td>
                                  <td className="px-3 py-3.5 text-right font-mono tabular-nums text-slate-400">
                                    {tx.fees !== null &&
                                    tx.fees !== "" &&
                                    toNumber(tx.fees) !== 0
                                      ? formatCurrency(tx.fees, {
                                          currency: tx.currency || currency,
                                        })
                                      : "—"}
                                  </td>
                                  <td
                                    className={cn(
                                      "whitespace-nowrap py-3.5 pl-3 pr-6 text-right font-mono font-semibold tabular-nums",
                                      amountTone
                                    )}
                                  >
                                    {formatCurrency(amt, {
                                      currency: tx.currency || currency,
                                    })}
                                  </td>
                                </tr>
                              );
                            })
                          )}
                        </tbody>
                      </table>
                    </div>

                    {/* Pagination Bar */}
                    <div className="flex flex-col items-center justify-between gap-3 px-6 pt-2 sm:flex-row">
                      <p className="text-xs text-slate-400">
                        Showing{" "}
                        <span className="font-mono text-slate-200">
                          {txStartRow}–{txEndRow}
                        </span>{" "}
                        of{" "}
                        <span className="font-mono text-slate-200">
                          {txTotal}
                        </span>{" "}
                        investment transactions
                      </p>

                      <div className="flex items-center gap-2">
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={txPage <= 1 || isLoadingTx}
                          onClick={() => setTxPage((p) => Math.max(1, p - 1))}
                        >
                          <ChevronLeft className="h-3.5 w-3.5" />
                          <span>Previous</span>
                        </Button>
                        <span className="px-2 font-mono text-xs text-slate-400">
                          Page {txPage} / {totalTxPages}
                        </span>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={txPage >= totalTxPages || isLoadingTx}
                          onClick={() =>
                            setTxPage((p) => Math.min(totalTxPages, p + 1))
                          }
                        >
                          <span>Next</span>
                          <ChevronRight className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>
          </>
        )}
      </div>
    </AppShell>
  );
}
