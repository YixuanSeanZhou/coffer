"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertCircle,
  ArrowDownWideNarrow,
  ArrowUpRight,
  Calendar,
  EyeOff,
  Loader2,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { analyticsApi, ApiRequestError, transactionsApi } from "@/lib/api";
import {
  formatCurrency,
  formatDate,
  formatPercent,
  toNumber,
} from "@/lib/format";
import type {
  CategoryGroupType,
  CategoryOut,
  SankeyNodeData,
  SankeyNodeTransactionOut,
  SankeyNodeTransactionsResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";

export interface SankeyTransactionsDrawerProps {
  selectedNode: SankeyNodeData | null;
  startDate: string;
  endDate: string;
  currency: string;
  categories: CategoryOut[];
  onClose: () => void;
  onSelectNode: (node: SankeyNodeData) => void;
  onTransactionMutated: () => Promise<void> | void;
}

type SortMode = "date" | "amount";

const CATEGORY_GROUP_ORDER: CategoryGroupType[] = [
  "INCOME",
  "FIXED",
  "VARIABLE",
  "TRANSFER",
  "SAVINGS",
];

const CATEGORY_GROUP_LABELS: Record<CategoryGroupType, string> = {
  INCOME: "Income",
  FIXED: "Fixed Expenses",
  VARIABLE: "Variable Spending",
  TRANSFER: "Transfers",
  SAVINGS: "Savings",
};

export function SankeyTransactionsDrawer({
  selectedNode,
  startDate,
  endDate,
  currency,
  categories,
  onClose,
  onSelectNode,
  onTransactionMutated,
}: SankeyTransactionsDrawerProps) {
  const isOpen = selectedNode !== null;
  const drawerRef = React.useRef<HTMLElement | null>(null);

  const [data, setData] = React.useState<SankeyNodeTransactionsResponse | null>(
    null
  );
  const [isLoading, setIsLoading] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [searchQuery, setSearchQuery] = React.useState("");
  const [sortMode, setSortMode] = React.useState<SortMode>("date");
  const [mutatingIds, setMutatingIds] = React.useState<Record<string, boolean>>(
    {}
  );
  const [mutationMessage, setMutationMessage] = React.useState<string | null>(
    null
  );

  // Reset search/message when switching nodes
  React.useEffect(() => {
    setSearchQuery("");
    setMutationMessage(null);
  }, [selectedNode?.id]);

  // Fetch exact transactions for the selected Sankey node
  const fetchNodeTransactions = React.useCallback(async () => {
    if (!selectedNode) return;
    setIsLoading(true);
    setError(null);
    try {
      const res = await analyticsApi.getSankeyNodeTransactions({
        node_id: selectedNode.id,
        start_date: startDate,
        end_date: endDate,
        currency,
      });
      setData(res);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load transactions for this Sankey flow."
      );
    } finally {
      setIsLoading(false);
    }
  }, [currency, endDate, selectedNode, startDate]);

  React.useEffect(() => {
    if (!selectedNode) {
      setData(null);
      setError(null);
      return;
    }
    void fetchNodeTransactions();
  }, [fetchNodeTransactions, selectedNode]);

  // Auto-close when clicking anywhere outside the drawer AND outside clickable Sankey bars/ribbons,
  // or when pressing Escape.
  React.useEffect(() => {
    if (!isOpen) return;

    const handleOutsideMouseDown = (event: MouseEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;

      // Stay open when interacting inside the drawer
      if (drawerRef.current?.contains(target)) {
        return;
      }

      // Stay open when clicking another interactive Sankey node/ribbon/pan button
      // or dragging the Sankey horizontal scrollbar directly
      if (
        target instanceof Element &&
        (target.closest('[data-sankey-interactive="true"]') ||
          target.hasAttribute("data-sankey-scroll-zone"))
      ) {
        return;
      }

      onClose();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
      }
    };

    document.addEventListener("mousedown", handleOutsideMouseDown, true);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleOutsideMouseDown, true);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, onClose]);

  const groupedCategories = React.useMemo(() => {
    const groups: Record<CategoryGroupType, CategoryOut[]> = {
      INCOME: [],
      FIXED: [],
      VARIABLE: [],
      TRANSFER: [],
      SAVINGS: [],
    };
    for (const cat of categories) {
      const grp = cat.group_type as CategoryGroupType;
      if (groups[grp]) {
        groups[grp].push(cat);
      }
    }
    for (const grp of CATEGORY_GROUP_ORDER) {
      groups[grp].sort((a, b) => a.name.localeCompare(b.name));
    }
    return groups;
  }, [categories]);

  const filteredItems = React.useMemo<SankeyNodeTransactionOut[]>(() => {
    const raw = data?.items ?? [];
    const q = searchQuery.trim().toLowerCase();
    const matched = q
      ? raw.filter((item) => {
          const hay = [
            item.merchant_name,
            item.raw_description,
            item.account_name,
            item.institution_name,
            item.effective_category_name,
          ]
            .filter(Boolean)
            .join(" ")
            .toLowerCase();
          return hay.includes(q);
        })
      : raw;

    const copy = [...matched];
    if (sortMode === "amount") {
      copy.sort(
        (a, b) => Math.abs(toNumber(b.amount)) - Math.abs(toNumber(a.amount))
      );
    } else {
      copy.sort((a, b) => {
        if (b.posted_date !== a.posted_date) {
          return b.posted_date.localeCompare(a.posted_date);
        }
        return Math.abs(toNumber(b.amount)) - Math.abs(toNumber(a.amount));
      });
    }
    return copy;
  }, [data?.items, searchQuery, sortMode]);

  const handleCategoryChange = async (
    tx: SankeyNodeTransactionOut,
    nextCategoryId: string
  ) => {
    if (!tx.editable) return;
    setMutatingIds((prev) => ({ ...prev, [tx.id]: true }));
    setMutationMessage(null);
    setError(null);
    try {
      const targetCat = categories.find((c) => c.id === nextCategoryId);
      const nextCashFlowType =
        targetCat?.group_type === "TRANSFER"
          ? "TRANSFER"
          : targetCat?.group_type === "INCOME"
          ? "INCOME"
          : undefined;

      await transactionsApi.update(tx.id, {
        user_category_id: nextCategoryId || null,
        ...(nextCashFlowType ? { cash_flow_type: nextCashFlowType } : {}),
      });
      setMutationMessage(
        targetCat
          ? `Moved "${tx.merchant_name || tx.raw_description}" to ${targetCat.name}.`
          : "Updated transaction category."
      );
      await Promise.all([
        fetchNodeTransactions(),
        Promise.resolve(onTransactionMutated()),
      ]);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to update transaction category."
      );
    } finally {
      setMutatingIds((prev) => ({ ...prev, [tx.id]: false }));
    }
  };

  const handleExcludeTransaction = async (tx: SankeyNodeTransactionOut) => {
    if (!tx.editable) return;
    setMutatingIds((prev) => ({ ...prev, [tx.id]: true }));
    setMutationMessage(null);
    setError(null);
    try {
      await transactionsApi.update(tx.id, { is_excluded: true });
      setMutationMessage(
        `Excluded "${tx.merchant_name || tx.raw_description}" from cash flow.`
      );
      await Promise.all([
        fetchNodeTransactions(),
        Promise.resolve(onTransactionMutated()),
      ]);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to exclude transaction."
      );
    } finally {
      setMutatingIds((prev) => ({ ...prev, [tx.id]: false }));
    }
  };

  const openInTransactionsHref = React.useMemo(() => {
    const params = new URLSearchParams();
    params.set("currency", currency);
    params.set("start_date", startDate);
    params.set("end_date", endDate);
    if (data?.filter_category_id) {
      params.set("category_id", data.filter_category_id);
    } else if (data?.filter_cash_flow_type) {
      params.set("cash_flow_type", data.filter_cash_flow_type);
    }
    return `/transactions?${params.toString()}`;
  }, [
    currency,
    data?.filter_cash_flow_type,
    data?.filter_category_id,
    endDate,
    startDate,
  ]);

  if (!isOpen || !selectedNode) {
    return null;
  }

  const displayName = data?.node_name || selectedNode.name;
  const displayGroup = data?.node_group || selectedNode.group;
  const displayColor = data?.node_color || selectedNode.color || "#10b981";
  const displayTotal = toNumber(data?.total_amount);

  return (
    <>
      {/* Subtle mobile-only backdrop (desktop stays unobstructed so you can click directly between Sankey flows or click anywhere to close) */}
      <div
        className="fixed inset-0 z-30 bg-slate-950/50 backdrop-blur-[1px] lg:hidden"
        aria-hidden="true"
      />

      <aside
        ref={drawerRef}
        role="dialog"
        aria-label={`${displayName} transactions`}
        className="fixed inset-y-0 right-0 z-50 flex w-full max-w-[460px] flex-col border-l border-slate-800/90 bg-slate-950/95 shadow-2xl backdrop-blur-xl transition-transform duration-200 ease-out"
      >
        {/* Header */}
        <div className="border-b border-slate-800/80 px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className="h-3 w-3 shrink-0 rounded-full ring-2 ring-slate-900"
                  style={{ backgroundColor: displayColor }}
                />
                <h2 className="truncate text-base font-bold text-white">
                  {displayName}
                </h2>
                <Badge variant="slate" className="text-[10px] uppercase">
                  {displayGroup}
                </Badge>
                <Badge
                  variant="emerald"
                  className="border-emerald-500/30 bg-emerald-500/10 font-mono text-[10px] text-emerald-300"
                >
                  {currency}
                </Badge>
              </div>
              <p className="mt-1 flex items-center gap-1.5 text-xs text-slate-400">
                <Calendar className="h-3 w-3 text-slate-500" />
                <span>
                  {formatDate(startDate, "short")} –{" "}
                  {formatDate(endDate, "medium")}
                </span>
              </p>
            </div>

            <button
              type="button"
              onClick={onClose}
              aria-label="Close transaction drawer"
              className="rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-slate-800 hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          {/* Reconciled KPI Strip */}
          <div className="mt-3.5 flex items-baseline justify-between rounded-xl border border-slate-800/80 bg-slate-900/75 px-3.5 py-2.5">
            <div>
              <p className="text-[10px] font-medium uppercase tracking-wider text-slate-500">
                Flow Total
              </p>
              {isLoading && !data ? (
                <div className="mt-1 h-6 w-28 animate-pulse rounded bg-slate-800" />
              ) : (
                <p className="mt-0.5 font-mono text-xl font-bold tabular-nums text-white">
                  {formatCurrency(displayTotal, { currency })}
                </p>
              )}
            </div>
            <div className="text-right">
              {data?.percent_of_inflows !== null &&
                data?.percent_of_inflows !== undefined && (
                  <p className="font-mono text-xs font-semibold tabular-nums text-emerald-300">
                    {formatPercent(data.percent_of_inflows, { decimals: 1 })} of
                    inflows
                  </p>
                )}
              <p className="mt-0.5 text-xs text-slate-400">
                {data?.is_derived
                  ? "Computed balance"
                  : `${data?.tx_count ?? 0} ${
                      (data?.tx_count ?? 0) === 1
                        ? "transaction"
                        : "transactions"
                    }`}
              </p>
            </div>
          </div>

          <p className="mt-2 text-[11px] text-slate-500">
            Click another Sankey bar to switch flows, or click anywhere else on
            the page to close.
          </p>
        </div>

        {/* Feedback / Error banners */}
        {mutationMessage && (
          <div className="mx-5 mt-3 flex items-center justify-between gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200">
            <span className="truncate">{mutationMessage}</span>
            <button
              type="button"
              onClick={() => setMutationMessage(null)}
              className="shrink-0 text-emerald-300 hover:text-white"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}
        {error && (
          <div className="mx-5 mt-3 flex items-center gap-2 rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{error}</span>
          </div>
        )}

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {isLoading ? (
            <div className="space-y-3">
              {Array.from({ length: 6 }).map((_, idx) => (
                <div
                  key={idx}
                  className="h-20 w-full animate-pulse rounded-xl border border-slate-800/60 bg-slate-900/60"
                />
              ))}
            </div>
          ) : data?.is_derived && data.derived_summary ? (
            <div className="space-y-4">
              <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
                  <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
                  <span>Cash Flow Reconciliation</span>
                </div>
                <p className="mt-1.5 text-xs text-slate-400">
                  {data.node_id === "grp_savings"
                    ? "Net Savings is the surplus left after subtracting fixed and variable outflows from total inflows."
                    : "Savings Draw represents the deficit where outflows exceeded inflows during this window."}
                </p>

                <div className="mt-4 space-y-2.5 font-mono text-xs tabular-nums">
                  <div className="flex items-center justify-between text-emerald-300">
                    <span>Total Inflows</span>
                    <span>
                      +
                      {formatCurrency(data.derived_summary.total_inflows, {
                        currency,
                      })}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-sky-300">
                    <span>Fixed Expenses</span>
                    <span>
                      −
                      {formatCurrency(data.derived_summary.fixed_expenses, {
                        currency,
                      })}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-amber-300">
                    <span>Variable Expenses</span>
                    <span>
                      −
                      {formatCurrency(data.derived_summary.variable_expenses, {
                        currency,
                      })}
                    </span>
                  </div>
                  {toNumber(data.derived_summary.investment_outflows) > 0 && (
                    <div className="flex items-center justify-between text-violet-300">
                      <span>Investments</span>
                      <span>
                        −
                        {formatCurrency(
                          data.derived_summary.investment_outflows,
                          { currency }
                        )}
                      </span>
                    </div>
                  )}
                  <div className="flex items-center justify-between border-t border-slate-800 pt-2.5 text-sm font-bold text-white">
                    <span>Net Cash Flow</span>
                    <span
                      className={cn(
                        toNumber(data.derived_summary.net_cash_flow) >= 0
                          ? "text-cyan-300"
                          : "text-rose-400"
                      )}
                    >
                      {formatCurrency(data.derived_summary.net_cash_flow, {
                        currency,
                        showSign: true,
                      })}
                    </span>
                  </div>
                </div>
              </div>

              <div className="space-y-2">
                <p className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
                  Inspect Underlying Flows
                </p>
                <div className="grid grid-cols-1 gap-2">
                  <button
                    type="button"
                    onClick={() =>
                      onSelectNode({
                        id: "hub_total_inflows",
                        name: "Total Inflows",
                        group: "INCOME",
                        color: "#059669",
                      })
                    }
                    className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5 text-left text-xs font-medium text-slate-200 transition-colors hover:border-emerald-500/40 hover:bg-slate-900"
                  >
                    <span className="flex items-center gap-2">
                      <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" />
                      All Inflows
                    </span>
                    <span className="font-mono text-emerald-300">
                      {formatCurrency(data.derived_summary.total_inflows, {
                        currency,
                      })}{" "}
                      →
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      onSelectNode({
                        id: "grp_fixed",
                        name: "Fixed Expenses",
                        group: "FIXED",
                        color: "#4f46e5",
                      })
                    }
                    className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5 text-left text-xs font-medium text-slate-200 transition-colors hover:border-indigo-500/40 hover:bg-slate-900"
                  >
                    <span className="flex items-center gap-2">
                      <span className="h-2.5 w-2.5 rounded-full bg-indigo-500" />
                      All Fixed Expenses
                    </span>
                    <span className="font-mono text-indigo-300">
                      {formatCurrency(data.derived_summary.fixed_expenses, {
                        currency,
                      })}{" "}
                      →
                    </span>
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      onSelectNode({
                        id: "grp_variable",
                        name: "Variable Expenses",
                        group: "VARIABLE",
                        color: "#f59e0b",
                      })
                    }
                    className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5 text-left text-xs font-medium text-slate-200 transition-colors hover:border-amber-500/40 hover:bg-slate-900"
                  >
                    <span className="flex items-center gap-2">
                      <span className="h-2.5 w-2.5 rounded-full bg-amber-500" />
                      All Variable Expenses
                    </span>
                    <span className="font-mono text-amber-300">
                      {formatCurrency(data.derived_summary.variable_expenses, {
                        currency,
                      })}{" "}
                      →
                    </span>
                  </button>
                  {toNumber(data.derived_summary.investment_outflows) > 0 && (
                    <button
                      type="button"
                      onClick={() =>
                        onSelectNode({
                          id: "grp_investments",
                          name: "Investments",
                          group: "INVESTMENT",
                          color: "#8b5cf6",
                        })
                      }
                      className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5 text-left text-xs font-medium text-slate-200 transition-colors hover:border-violet-500/40 hover:bg-slate-900"
                    >
                      <span className="flex items-center gap-2">
                        <span className="h-2.5 w-2.5 rounded-full bg-violet-500" />
                        All Investments
                      </span>
                      <span className="font-mono text-violet-300">
                        {formatCurrency(
                          data.derived_summary.investment_outflows,
                          { currency }
                        )}{" "}
                        →
                      </span>
                    </button>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              {/* Filter & Sort Controls */}
              {(data?.items.length ?? 0) > 1 && (
                <div className="flex items-center gap-2">
                  <div className="relative flex-1">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Filter merchant, account..."
                      className="h-8 w-full rounded-lg border border-slate-800 bg-slate-900/90 pl-8 pr-2.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500/50 focus:outline-none"
                    />
                  </div>
                  <div className="inline-flex items-center rounded-lg border border-slate-800 bg-slate-900/90 p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setSortMode("date")}
                      className={cn(
                        "rounded-md px-2 py-1 font-medium transition-colors",
                        sortMode === "date"
                          ? "bg-slate-800 text-white"
                          : "text-slate-400 hover:text-slate-200"
                      )}
                    >
                      Newest
                    </button>
                    <button
                      type="button"
                      onClick={() => setSortMode("amount")}
                      className={cn(
                        "inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium transition-colors",
                        sortMode === "amount"
                          ? "bg-slate-800 text-white"
                          : "text-slate-400 hover:text-slate-200"
                      )}
                    >
                      <ArrowDownWideNarrow className="h-3 w-3" />
                      Largest
                    </button>
                  </div>
                </div>
              )}

              {/* Transactions List */}
              {filteredItems.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-4 py-10 text-center">
                  <p className="text-xs font-medium text-slate-300">
                    {searchQuery
                      ? "No transactions match that filter."
                      : "No transactions remain in this flow."}
                  </p>
                </div>
              ) : (
                <div className="space-y-2.5">
                  {filteredItems.map((tx) => {
                    const amt = toNumber(tx.amount);
                    const isPositive = amt > 0;
                    const isSaving = Boolean(mutatingIds[tx.id]);
                    const title = tx.merchant_name || tx.raw_description;
                    const showSubtitle =
                      tx.merchant_name &&
                      tx.raw_description &&
                      tx.raw_description.toLowerCase() !==
                        tx.merchant_name.toLowerCase();

                    return (
                      <div
                        key={`${tx.source}-${tx.id}`}
                        className={cn(
                          "rounded-xl border border-slate-800/80 bg-slate-900/65 p-3 transition-colors hover:border-slate-700/80",
                          isSaving && "opacity-60"
                        )}
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <p className="truncate text-sm font-semibold text-slate-100">
                                {title}
                              </p>
                              {tx.is_pending && (
                                <Badge
                                  variant="amber"
                                  className="px-1.5 py-0 text-[9px]"
                                >
                                  Pending
                                </Badge>
                              )}
                              {tx.source === "INVESTMENT" && (
                                <Badge
                                  variant="sky"
                                  className="px-1.5 py-0 text-[9px]"
                                >
                                  Investment
                                </Badge>
                              )}
                            </div>
                            {showSubtitle && (
                              <p className="mt-0.5 truncate text-[11px] text-slate-500">
                                {tx.raw_description}
                              </p>
                            )}
                            <p className="mt-1 text-[11px] text-slate-400">
                              <span>{formatDate(tx.posted_date, "short")}</span>
                              <span className="mx-1.5 text-slate-600">•</span>
                              <span className="text-slate-300">
                                {tx.account_name}
                              </span>
                              {tx.institution_name && (
                                <span className="text-slate-500">
                                  {" "}
                                  ({tx.institution_name})
                                </span>
                              )}
                            </p>
                          </div>

                          <div className="shrink-0 text-right">
                            <p
                              className={cn(
                                "font-mono text-sm font-bold tabular-nums",
                                isPositive
                                  ? "text-emerald-400"
                                  : "text-slate-100"
                              )}
                            >
                              {formatCurrency(amt, {
                                currency: tx.currency || currency,
                                showSign: isPositive,
                              })}
                            </p>
                            {isSaving && (
                              <Loader2 className="ml-auto mt-1 h-3.5 w-3.5 animate-spin text-emerald-400" />
                            )}
                          </div>
                        </div>

                        {/* Inline Category & Exclude Controls for Banking Rows */}
                        {tx.editable && categories.length > 0 ? (
                          <div className="mt-2.5 flex items-center justify-between gap-2 border-t border-slate-800/70 pt-2">
                            <div className="flex min-w-0 flex-1 items-center gap-1.5">
                              <span
                                className="h-2 w-2 shrink-0 rounded-full"
                                style={{
                                  backgroundColor:
                                    tx.effective_category_color || "#64748b",
                                }}
                              />
                              <select
                                aria-label={`Category for ${title}`}
                                value={tx.effective_category_id ?? ""}
                                disabled={isSaving}
                                onChange={(e) =>
                                  void handleCategoryChange(tx, e.target.value)
                                }
                                className="h-7 w-full max-w-[230px] truncate rounded-md border border-slate-800 bg-slate-950/80 px-2 text-[11px] text-slate-200 transition-colors hover:border-slate-700 focus:border-emerald-500/60 focus:outline-none"
                              >
                                <option value="">Uncategorized</option>
                                {CATEGORY_GROUP_ORDER.map((grp) => {
                                  const opts = groupedCategories[grp];
                                  if (!opts.length) return null;
                                  return (
                                    <optgroup
                                      key={grp}
                                      label={CATEGORY_GROUP_LABELS[grp]}
                                    >
                                      {opts.map((cat) => (
                                        <option key={cat.id} value={cat.id}>
                                          {cat.name}
                                        </option>
                                      ))}
                                    </optgroup>
                                  );
                                })}
                              </select>
                            </div>

                            <button
                              type="button"
                              disabled={isSaving}
                              onClick={() => void handleExcludeTransaction(tx)}
                              title="Exclude from cash flow"
                              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] text-slate-400 transition-colors hover:bg-slate-800 hover:text-rose-300 disabled:opacity-50"
                            >
                              <EyeOff className="h-3 w-3" />
                              <span>Exclude</span>
                            </button>
                          </div>
                        ) : (
                          tx.effective_category_name && (
                            <div className="mt-2 flex items-center gap-1.5 border-t border-slate-800/70 pt-2 text-[11px] text-slate-400">
                              <span
                                className="h-2 w-2 rounded-full"
                                style={{
                                  backgroundColor:
                                    tx.effective_category_color || "#10b981",
                                }}
                              />
                              <span>{tx.effective_category_name}</span>
                            </div>
                          )
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-slate-800/80 bg-slate-950/90 px-5 py-3">
          <button
            type="button"
            onClick={onClose}
            className="text-xs font-medium text-slate-400 transition-colors hover:text-slate-200"
          >
            Close
          </button>
          <Link
            href={openInTransactionsHref}
            className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/35 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-300 transition-colors hover:border-emerald-400/60 hover:bg-emerald-500/20 hover:text-emerald-200"
          >
            <span>Open in Transactions</span>
            <ArrowUpRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </aside>
    </>
  );
}
