"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
} from "@tanstack/react-table";
import {
  AlertCircle,
  ArrowLeftRight,
  ChevronLeft,
  ChevronRight,
  Clock,
  Eye,
  EyeOff,
  Filter,
  Globe,
  Loader2,
  Lock,
  RotateCcw,
  Search,
  SlidersHorizontal,
  StickyNote,
} from "lucide-react";
import {
  accountsApi,
  ApiRequestError,
  categoriesApi,
  transactionsApi,
} from "@/lib/api";
import {
  formatCurrency,
  formatDate,
  formatISODate,
  toNumber,
} from "@/lib/format";
import type {
  AccountOut,
  CashFlowType,
  CategoryOut,
  TransactionOut,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import {
  getCurrencyMeta,
  normalizeCurrencyCode,
  useCurrency,
} from "@/components/CurrencyProvider";
import { AppShell } from "@/components/layout/AppShell";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardContent } from "@/components/ui/Card";
import { Input } from "@/components/ui/Input";
import { Modal } from "@/components/ui/Modal";
import { Select } from "@/components/ui/Select";

const CASH_FLOW_BADGE: Record<CashFlowType, BadgeVariant> = {
  INCOME: "emerald",
  EXPENSE: "rose",
  TRANSFER: "sky",
  INVESTMENT: "violet",
};

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function getLastDaysRange(daysBack: number): {
  startDate: string;
  endDate: string;
} {
  const today = new Date();
  const start = new Date(today);
  start.setDate(start.getDate() - daysBack);
  return {
    startDate: formatISODate(start),
    endDate: formatISODate(today),
  };
}

function sanitizeDateParam(val: string | null): string {
  if (!val) return "";
  const trimmed = val.trim();
  return ISO_DATE_RE.test(trimmed) ? trimmed : "";
}

function sanitizeUuidParam(val: string | null): string {
  if (!val) return "";
  const trimmed = val.trim();
  return UUID_RE.test(trimmed) ? trimmed : "";
}

function TransactionsLedgerContent() {
  const searchParams = useSearchParams();
  const { isAuthenticated } = useAuth();
  const { activeCurrency, setActiveCurrency, availableCurrencies } =
    useCurrency();

  const urlCurrencyParam = searchParams.get("currency");

  // Reference data
  const [accounts, setAccounts] = React.useState<AccountOut[]>([]);
  const [categories, setCategories] = React.useState<CategoryOut[]>([]);

  // Currency scope toggle (defaults to activeCurrency; user can opt into All Currencies)
  const [showAllCurrencies, setShowAllCurrencies] = React.useState(
    () => urlCurrencyParam?.toUpperCase() === "ALL"
  );

  // Sync URL ?currency= into activeCurrency when arriving via drill-down links
  React.useEffect(() => {
    if (!urlCurrencyParam) return;
    const trimmed = urlCurrencyParam.trim().toUpperCase();
    if (trimmed === "ALL") {
      setShowAllCurrencies(true);
      return;
    }
    if (/^[A-Z]{3}$/.test(trimmed)) {
      setShowAllCurrencies(false);
      setActiveCurrency(normalizeCurrencyCode(trimmed));
    }
  }, [urlCurrencyParam, setActiveCurrency]);

  // Filter state (initialized from URL query params for drill-downs; defaults to last 7 days on fresh entry)
  const defaultWeekRange = React.useMemo(() => getLastDaysRange(7), []);
  const hasExplicitUrlScope = Boolean(
    searchParams.get("start_date") ||
      searchParams.get("end_date") ||
      searchParams.get("search") ||
      searchParams.get("category_id") ||
      searchParams.get("account_id") ||
      searchParams.get("cash_flow_type")
  );

  const [searchInput, setSearchInput] = React.useState(
    () => searchParams.get("search") ?? ""
  );
  const [debouncedSearch, setDebouncedSearch] = React.useState(
    () => searchParams.get("search") ?? ""
  );
  const [accountId, setAccountId] = React.useState(() =>
    sanitizeUuidParam(searchParams.get("account_id"))
  );
  const [categoryId, setCategoryId] = React.useState(() =>
    sanitizeUuidParam(searchParams.get("category_id"))
  );
  const [cashFlowType, setCashFlowType] = React.useState<CashFlowType | "">(
    () => {
      const raw = (searchParams.get("cash_flow_type") ?? "").toUpperCase();
      return raw === "INCOME" ||
        raw === "EXPENSE" ||
        raw === "TRANSFER" ||
        raw === "INVESTMENT"
        ? (raw as CashFlowType)
        : "";
    }
  );
  const [startDate, setStartDate] = React.useState(() => {
    const param = sanitizeDateParam(searchParams.get("start_date"));
    if (param) return param;
    return hasExplicitUrlScope ? "" : defaultWeekRange.startDate;
  });
  const [endDate, setEndDate] = React.useState(() => {
    const param = sanitizeDateParam(searchParams.get("end_date"));
    if (param) return param;
    return hasExplicitUrlScope ? "" : defaultWeekRange.endDate;
  });
  const [includePending, setIncludePending] = React.useState(true);
  const [includeExcluded, setIncludeExcluded] = React.useState(false);

  // Pagination & data
  const [page, setPage] = React.useState(1);
  const [pageSize, setPageSize] = React.useState(50);
  const [items, setItems] = React.useState<TransactionOut[]>([]);
  const [total, setTotal] = React.useState(0);
  const [isLoading, setIsLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  // Inline mutation tracking
  const [savingTxIds, setSavingTxIds] = React.useState<Record<string, boolean>>(
    {}
  );

  // Detail/Edit Modal state
  const [editingTx, setEditingTx] = React.useState<TransactionOut | null>(null);
  const [draftCategoryId, setDraftCategoryId] = React.useState<string>("");
  const [draftCashFlowType, setDraftCashFlowType] =
    React.useState<CashFlowType>("EXPENSE");
  const [draftExcluded, setDraftExcluded] = React.useState(false);
  const [draftNotes, setDraftNotes] = React.useState("");
  const [isSavingModal, setIsSavingModal] = React.useState(false);

  // Debounce search text
  React.useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setPage(1);
    }, 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  // Load filter dropdown metadata
  React.useEffect(() => {
    if (!isAuthenticated) return;
    let active = true;
    Promise.all([accountsApi.list(), categoriesApi.list()])
      .then(([accRes, catRes]) => {
        if (!active) return;
        setAccounts(accRes.accounts);
        setCategories(catRes.categories);
      })
      .catch(() => {
        // Silently ignore metadata error; main fetch reports errors
      });
    return () => {
      active = false;
    };
  }, [isAuthenticated]);

  const effectiveCurrencyFilter = showAllCurrencies ? undefined : activeCurrency;
  const activeCurrencyMeta = getCurrencyMeta(activeCurrency);

  // Reset pagination & clear incompatible account filter when switching currencies
  const prevCurrencyRef = React.useRef(activeCurrency);
  React.useEffect(() => {
    if (prevCurrencyRef.current !== activeCurrency) {
      prevCurrencyRef.current = activeCurrency;
      setPage(1);
      if (!showAllCurrencies && accountId) {
        const selected = accounts.find((a) => a.id === accountId);
        if (selected && selected.currency.toUpperCase() !== activeCurrency) {
          setAccountId("");
        }
      }
    }
  }, [accountId, accounts, activeCurrency, showAllCurrencies]);

  const visibleAccounts = React.useMemo(() => {
    if (showAllCurrencies) return accounts;
    return accounts.filter(
      (a) => a.currency.toUpperCase() === activeCurrency.toUpperCase()
    );
  }, [accounts, activeCurrency, showAllCurrencies]);

  // Load transactions page
  const loadTransactions = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoading(true);
    setError(null);
    try {
      const validStart = ISO_DATE_RE.test(startDate) ? startDate : undefined;
      const validEnd = ISO_DATE_RE.test(endDate) ? endDate : undefined;
      const [queryStart, queryEnd] =
        validStart && validEnd && validStart > validEnd
          ? [validEnd, validStart]
          : [validStart, validEnd];

      const res = await transactionsApi.list({
        start_date: queryStart,
        end_date: queryEnd,
        account_id: UUID_RE.test(accountId) ? accountId : undefined,
        category_id: UUID_RE.test(categoryId) ? categoryId : undefined,
        cash_flow_type: cashFlowType || undefined,
        currency: effectiveCurrencyFilter,
        search: debouncedSearch || undefined,
        include_pending: includePending,
        include_excluded: includeExcluded,
        page,
        page_size: pageSize,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load transactions."
      );
    } finally {
      setIsLoading(false);
    }
  }, [
    accountId,
    cashFlowType,
    categoryId,
    debouncedSearch,
    effectiveCurrencyFilter,
    endDate,
    includeExcluded,
    includePending,
    isAuthenticated,
    page,
    pageSize,
    startDate,
  ]);

  React.useEffect(() => {
    void loadTransactions();
  }, [loadTransactions]);

  const handleInlineCategoryChange = React.useCallback(
    async (tx: TransactionOut, nextCatId: string) => {
      setSavingTxIds((prev) => ({ ...prev, [tx.id]: true }));
      setError(null);
      try {
        const updated = await transactionsApi.update(tx.id, {
          user_category_id: nextCatId === "" ? null : nextCatId,
        });
        setItems((prev) =>
          prev.map((row) => (row.id === updated.id ? updated : row))
        );
      } catch (err) {
        setError(
          err instanceof ApiRequestError
            ? err.detail
            : "Failed to update transaction category."
        );
      } finally {
        setSavingTxIds((prev) => {
          const next = { ...prev };
          delete next[tx.id];
          return next;
        });
      }
    },
    []
  );

  const handleInlineToggleExcluded = React.useCallback(
    async (tx: TransactionOut) => {
      setSavingTxIds((prev) => ({ ...prev, [tx.id]: true }));
      setError(null);
      try {
        const updated = await transactionsApi.update(tx.id, {
          is_excluded: !tx.is_excluded,
        });
        setItems((prev) => {
          if (!includeExcluded && updated.is_excluded) {
            return prev.filter((row) => row.id !== updated.id);
          }
          return prev.map((row) => (row.id === updated.id ? updated : row));
        });
      } catch (err) {
        setError(
          err instanceof ApiRequestError
            ? err.detail
            : "Failed to update exclusion flag."
        );
      } finally {
        setSavingTxIds((prev) => {
          const next = { ...prev };
          delete next[tx.id];
          return next;
        });
      }
    },
    [includeExcluded]
  );

  const openEditModal = React.useCallback((tx: TransactionOut) => {
    setEditingTx(tx);
    setDraftCategoryId(tx.user_category_id ?? tx.effective_category_id ?? "");
    setDraftCashFlowType(tx.cash_flow_type);
    setDraftExcluded(tx.is_excluded);
    setDraftNotes(tx.notes ?? "");
  }, []);

  const handleSaveModal = async () => {
    if (!editingTx) return;
    setIsSavingModal(true);
    setError(null);
    try {
      const updated = await transactionsApi.update(editingTx.id, {
        user_category_id: draftCategoryId === "" ? null : draftCategoryId,
        cash_flow_type: draftCashFlowType,
        is_excluded: draftExcluded,
        notes: draftNotes.trim() === "" ? null : draftNotes.trim(),
      });
      setItems((prev) => {
        if (!includeExcluded && updated.is_excluded) {
          return prev.filter((row) => row.id !== updated.id);
        }
        return prev.map((row) => (row.id === updated.id ? updated : row));
      });
      setEditingTx(null);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to save transaction edits."
      );
    } finally {
      setIsSavingModal(false);
    }
  };

  const resetFilters = () => {
    const week = getLastDaysRange(7);
    setSearchInput("");
    setDebouncedSearch("");
    setAccountId("");
    setCategoryId("");
    setCashFlowType("");
    setStartDate(week.startDate);
    setEndDate(week.endDate);
    setIncludePending(true);
    setIncludeExcluded(false);
    setShowAllCurrencies(false);
    setPage(1);
  };

  const applyQuickRange = (daysBack: number | null) => {
    if (daysBack === null) {
      setStartDate("");
      setEndDate("");
    } else {
      const range = getLastDaysRange(daysBack);
      setStartDate(range.startDate);
      setEndDate(range.endDate);
    }
    setPage(1);
  };

  const hasActiveFilters = Boolean(
    debouncedSearch ||
      accountId ||
      categoryId ||
      cashFlowType ||
      startDate !== defaultWeekRange.startDate ||
      endDate !== defaultWeekRange.endDate ||
      !includePending ||
      includeExcluded ||
      showAllCurrencies
  );

  const columns = React.useMemo<ColumnDef<TransactionOut>[]>(
    () => [
      {
        accessorKey: "posted_date",
        header: "Date",
        cell: ({ row }) => {
          const tx = row.original;
          return (
            <div className="whitespace-nowrap">
              <p className="font-mono text-xs font-medium tabular-nums text-slate-200">
                {formatDate(tx.posted_date, "medium")}
              </p>
              {tx.is_pending && (
                <Badge variant="amber" className="mt-1 px-1.5 py-0 text-[10px]">
                  <Clock className="h-2.5 w-2.5" />
                  Pending
                </Badge>
              )}
            </div>
          );
        },
      },
      {
        accessorKey: "merchant_name",
        header: "Merchant & Description",
        cell: ({ row }) => {
          const tx = row.original;
          const displayTitle = tx.merchant_name || tx.raw_description;
          const showSubtitle =
            tx.merchant_name && tx.raw_description !== tx.merchant_name;

          return (
            <div className="max-w-[280px] space-y-0.5">
              <div className="flex items-center gap-1.5">
                <p
                  className={cn(
                    "truncate text-sm font-semibold text-slate-100",
                    tx.is_excluded && "line-through text-slate-500"
                  )}
                >
                  {displayTitle}
                </p>
                {tx.transfer_pair_id && (
                  <span
                    title="Paired internal transfer (excluded from income/expense cash flow)"
                    className="inline-flex shrink-0 items-center gap-1 rounded-md border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 text-[10px] font-medium text-sky-300"
                  >
                    <ArrowLeftRight className="h-2.5 w-2.5" />
                    Paired
                  </span>
                )}
              </div>
              {showSubtitle && (
                <p className="truncate text-xs text-slate-500">
                  {tx.raw_description}
                </p>
              )}
              {tx.notes && (
                <p className="flex items-center gap-1 truncate text-[11px] text-amber-300/90">
                  <StickyNote className="h-3 w-3 shrink-0" />
                  <span className="truncate">{tx.notes}</span>
                </p>
              )}
            </div>
          );
        },
      },
      {
        accessorKey: "account_name",
        header: "Account",
        cell: ({ row }) => {
          const tx = row.original;
          return (
            <div className="max-w-[160px]">
              <p className="truncate text-xs font-medium text-slate-200">
                {tx.account_name}
              </p>
              <p className="truncate text-[11px] text-slate-500">
                {tx.institution_name || "Linked Account"}
              </p>
            </div>
          );
        },
      },
      {
        id: "category",
        header: "Category",
        cell: ({ row }) => {
          const tx = row.original;
          const isSaving = Boolean(savingTxIds[tx.id]);
          const isUserOverride = tx.category_source === "USER";
          const currentValue =
            tx.user_category_id ?? tx.effective_category_id ?? "";

          return (
            <div className="min-w-[195px] space-y-1">
              <div className="flex items-center gap-1.5">
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{
                    backgroundColor: tx.effective_category_color || "#64748b",
                  }}
                />
                <select
                  aria-label={`Category for ${tx.merchant_name || tx.raw_description}`}
                  value={currentValue}
                  disabled={isSaving}
                  onChange={(e) =>
                    void handleInlineCategoryChange(tx, e.target.value)
                  }
                  className={cn(
                    "h-7 w-full rounded-md border border-slate-700/80 bg-slate-950/90 px-2 text-xs text-slate-200",
                    "focus:border-emerald-500/70 focus:outline-none disabled:opacity-50"
                  )}
                >
                  <option value="">Uncategorized</option>
                  {categories.map((cat) => (
                    <option key={cat.id} value={cat.id}>
                      {cat.name} ({cat.group_type})
                    </option>
                  ))}
                </select>
              </div>
              {isUserOverride && (
                <span className="inline-flex items-center gap-1 rounded bg-violet-500/15 px-1.5 py-0.5 text-[10px] font-medium text-violet-300">
                  <Lock className="h-2.5 w-2.5" />
                  User Override
                </span>
              )}
            </div>
          );
        },
      },
      {
        accessorKey: "cash_flow_type",
        header: "Type",
        cell: ({ row }) => {
          const type = row.original.cash_flow_type;
          return <Badge variant={CASH_FLOW_BADGE[type] ?? "slate"}>{type}</Badge>;
        },
      },
      {
        accessorKey: "amount",
        header: () => <div className="text-right">Amount</div>,
        cell: ({ row }) => {
          const tx = row.original;
          const amount = toNumber(tx.amount);
          const isInflow = amount > 0;
          return (
            <div className="whitespace-nowrap text-right">
              <span
                className={cn(
                  "font-mono text-sm font-semibold tabular-nums",
                  tx.is_excluded
                    ? "line-through text-slate-500"
                    : tx.cash_flow_type === "TRANSFER"
                    ? "text-sky-300"
                    : isInflow
                    ? "text-emerald-400"
                    : "text-slate-100"
                )}
              >
                {formatCurrency(amount, {
                  currency: tx.currency,
                  showSign: isInflow,
                })}
              </span>
            </div>
          );
        },
      },
      {
        id: "actions",
        header: () => <div className="text-right">Actions</div>,
        cell: ({ row }) => {
          const tx = row.original;
          const isSaving = Boolean(savingTxIds[tx.id]);
          return (
            <div className="flex items-center justify-end gap-1">
              <button
                type="button"
                disabled={isSaving}
                onClick={() => void handleInlineToggleExcluded(tx)}
                title={
                  tx.is_excluded
                    ? "Include in cash flow analytics"
                    : "Exclude from cash flow analytics"
                }
                className={cn(
                  "rounded-lg p-1.5 transition-colors",
                  tx.is_excluded
                    ? "bg-amber-500/15 text-amber-300 hover:bg-amber-500/25"
                    : "text-slate-400 hover:bg-slate-800 hover:text-slate-100"
                )}
              >
                {isSaving ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : tx.is_excluded ? (
                  <Eye className="h-3.5 w-3.5" />
                ) : (
                  <EyeOff className="h-3.5 w-3.5" />
                )}
              </button>

              <button
                type="button"
                onClick={() => openEditModal(tx)}
                title="Edit notes & overrides"
                className="rounded-lg p-1.5 text-slate-400 transition-colors hover:bg-slate-800 hover:text-emerald-300"
              >
                <SlidersHorizontal className="h-3.5 w-3.5" />
              </button>
            </div>
          );
        },
      },
    ],
    [
      categories,
      handleInlineCategoryChange,
      handleInlineToggleExcluded,
      openEditModal,
      savingTxIds,
    ]
  );

  const table = useReactTable({
    data: items,
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    pageCount: Math.max(1, Math.ceil(total / pageSize)),
  });

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const rangeStart = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const rangeEnd = Math.min(total, page * pageSize);

  return (
    <AppShell onDataRefresh={() => void loadTransactions()}>
      <div className="space-y-6">
        {/* Header */}
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                Transactions Ledger
              </h1>
              <Badge
                variant={showAllCurrencies ? "sky" : "emerald"}
                className="font-mono text-xs"
              >
                {showAllCurrencies ? (
                  <>
                    <Globe className="h-3 w-3" />
                    <span>All Currencies</span>
                  </>
                ) : (
                  <>
                    <span>{activeCurrencyMeta.flag}</span>
                    <span>{activeCurrency}</span>
                  </>
                )}
              </Badge>
            </div>
            <p className="mt-1 text-sm text-slate-400">
              Search, audit, and override categories or exclusions. User
              overrides are permanently preserved across bank syncs.
            </p>
          </div>
          <Badge variant="slate" className="w-fit font-mono tabular-nums">
            {total.toLocaleString()} matching records
          </Badge>
        </div>

        {/* Filter Bar */}
        <Card>
          <CardContent className="space-y-4 p-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-12">
              <div className="xl:col-span-4">
                <Input
                  placeholder="Search merchant, description, or notes..."
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  leftIcon={<Search className="h-4 w-4" />}
                />
              </div>

              <div className="xl:col-span-2">
                <Select
                  aria-label="Filter by account"
                  value={accountId}
                  onChange={(e) => {
                    setAccountId(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">
                    {showAllCurrencies
                      ? "All Accounts"
                      : `All ${activeCurrency} Accounts`}
                  </option>
                  {visibleAccounts.map((acc) => (
                    <option key={acc.id} value={acc.id}>
                      {acc.name} {acc.mask ? `•••• ${acc.mask}` : ""}
                      {showAllCurrencies ? ` (${acc.currency})` : ""}
                    </option>
                  ))}
                </Select>
              </div>

              <div className="xl:col-span-2">
                <Select
                  aria-label="Filter by category"
                  value={categoryId}
                  onChange={(e) => {
                    setCategoryId(e.target.value);
                    setPage(1);
                  }}
                >
                  <option value="">All Categories</option>
                  {categories.map((cat) => (
                    <option key={cat.id} value={cat.id}>
                      {cat.name}
                    </option>
                  ))}
                </Select>
              </div>

              <div className="xl:col-span-2">
                <Select
                  aria-label="Filter by cash flow type"
                  value={cashFlowType}
                  onChange={(e) => {
                    setCashFlowType(e.target.value as CashFlowType | "");
                    setPage(1);
                  }}
                >
                  <option value="">All Flow Types</option>
                  <option value="INCOME">Income</option>
                  <option value="EXPENSE">Expense</option>
                  <option value="TRANSFER">Transfer</option>
                  <option value="INVESTMENT">Investment</option>
                </Select>
              </div>

              <div className="grid grid-cols-2 gap-2 xl:col-span-2">
                <input
                  type="date"
                  aria-label="Start date"
                  value={startDate}
                  onChange={(e) => {
                    setStartDate(e.target.value);
                    setPage(1);
                  }}
                  className="h-9 rounded-lg border border-slate-700/80 bg-slate-950/80 px-2 text-xs text-slate-200 focus:border-emerald-500/70 focus:outline-none"
                />
                <input
                  type="date"
                  aria-label="End date"
                  value={endDate}
                  onChange={(e) => {
                    setEndDate(e.target.value);
                    setPage(1);
                  }}
                  className="h-9 rounded-lg border border-slate-700/80 bg-slate-950/80 px-2 text-xs text-slate-200 focus:border-emerald-500/70 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-800/70 pt-3">
              <div className="flex flex-wrap items-center gap-2">
                {/* Quick Date Range Presets */}
                <div className="inline-flex items-center rounded-lg border border-slate-800 bg-slate-950/70 p-0.5 text-[11px]">
                  {(
                    [
                      { label: "7D", days: 7 },
                      { label: "30D", days: 30 },
                      { label: "90D", days: 90 },
                      { label: "All Time", days: null },
                    ] as const
                  ).map((opt) => {
                    const target =
                      opt.days === null ? null : getLastDaysRange(opt.days);
                    const isActive =
                      opt.days === null
                        ? !startDate && !endDate
                        : startDate === target?.startDate &&
                          endDate === target?.endDate;
                    return (
                      <button
                        key={opt.label}
                        type="button"
                        onClick={() => applyQuickRange(opt.days)}
                        className={cn(
                          "rounded-md px-2 py-1 font-medium transition-colors",
                          isActive
                            ? "bg-emerald-500 font-semibold text-slate-950"
                            : "text-slate-400 hover:text-slate-200"
                        )}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>

                {availableCurrencies.length > 1 && (
                  <button
                    type="button"
                    onClick={() => {
                      setShowAllCurrencies((v) => !v);
                      setPage(1);
                    }}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                      showAllCurrencies
                        ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                        : "border-emerald-500/35 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20"
                    )}
                  >
                    <Globe className="h-3.5 w-3.5" />
                    {showAllCurrencies
                      ? "Showing All Currencies"
                      : `Filtered: ${activeCurrencyMeta.flag} ${activeCurrency} (Show All)`}
                  </button>
                )}

                <button
                  type="button"
                  onClick={() => {
                    setIncludePending((v) => !v);
                    setPage(1);
                  }}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                    includePending
                      ? "border-amber-500/35 bg-amber-500/15 text-amber-300"
                      : "border-slate-800 bg-slate-950/60 text-slate-400 hover:text-slate-200"
                  )}
                >
                  <Clock className="h-3.5 w-3.5" />
                  Include Pending
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setIncludeExcluded((v) => !v);
                    setPage(1);
                  }}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors",
                    includeExcluded
                      ? "border-violet-500/35 bg-violet-500/15 text-violet-300"
                      : "border-slate-800 bg-slate-950/60 text-slate-400 hover:text-slate-200"
                  )}
                >
                  <EyeOff className="h-3.5 w-3.5" />
                  Include Excluded
                </button>
              </div>

              {hasActiveFilters && (
                <Button variant="ghost" size="sm" onClick={resetFilters}>
                  <RotateCcw className="h-3.5 w-3.5" />
                  Reset Filters
                </Button>
              )}
            </div>
          </CardContent>
        </Card>

        {error && (
          <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{error}</span>
          </div>
        )}

        {/* TanStack Data Table */}
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                {table.getHeaderGroups().map((headerGroup) => (
                  <tr
                    key={headerGroup.id}
                    className="border-b border-slate-800/90 bg-slate-950/70"
                  >
                    {headerGroup.headers.map((header) => (
                      <th
                        key={header.id}
                        className="px-4 py-3 text-[11px] font-semibold uppercase tracking-wider text-slate-400"
                      >
                        {header.isPlaceholder
                          ? null
                          : flexRender(
                              header.column.columnDef.header,
                              header.getContext()
                            )}
                      </th>
                    ))}
                  </tr>
                ))}
              </thead>

              <tbody className="divide-y divide-slate-800/60">
                {isLoading ? (
                  Array.from({ length: 8 }).map((_, idx) => (
                    <tr key={idx}>
                      <td colSpan={columns.length} className="px-4 py-3.5">
                        <div className="h-6 w-full animate-pulse rounded-lg bg-slate-800/50" />
                      </td>
                    </tr>
                  ))
                ) : table.getRowModel().rows.length === 0 ? (
                  <tr>
                    <td
                      colSpan={columns.length}
                      className="px-6 py-16 text-center"
                    >
                      <Filter className="mx-auto h-7 w-7 text-slate-600" />
                      <p className="mt-3 text-sm font-medium text-slate-300">
                        No transactions found
                      </p>
                      <p className="mt-1 text-xs text-slate-500">
                        Try adjusting your search or filter criteria, or connect
                        a bank account to import records.
                      </p>
                    </td>
                  </tr>
                ) : (
                  table.getRowModel().rows.map((row) => (
                    <tr
                      key={row.id}
                      className={cn(
                        "transition-colors hover:bg-slate-800/40",
                        row.original.is_excluded && "bg-slate-950/50 opacity-70"
                      )}
                    >
                      {row.getVisibleCells().map((cell) => (
                        <td
                          key={cell.id}
                          className="px-4 py-3 align-middle text-sm"
                        >
                          {flexRender(
                            cell.column.columnDef.cell,
                            cell.getContext()
                          )}
                        </td>
                      ))}
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          {/* Pagination Footer */}
          <div className="flex flex-col items-center justify-between gap-3 border-t border-slate-800/80 bg-slate-950/50 px-4 py-3 sm:flex-row">
            <div className="flex items-center gap-3 text-xs text-slate-400">
              <span className="font-mono tabular-nums">
                Showing {rangeStart}–{rangeEnd} of {total.toLocaleString()}
              </span>
              <select
                aria-label="Rows per page"
                value={pageSize}
                onChange={(e) => {
                  setPageSize(Number(e.target.value));
                  setPage(1);
                }}
                className="h-7 rounded-md border border-slate-800 bg-slate-900 px-2 text-xs text-slate-200"
              >
                <option value={25}>25 / page</option>
                <option value={50}>50 / page</option>
                <option value={100}>100 / page</option>
              </select>
            </div>

            <div className="flex items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1 || isLoading}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                <ChevronLeft className="h-4 w-4" />
                Prev
              </Button>
              <span className="px-2 font-mono text-xs tabular-nums text-slate-300">
                Page {page} / {totalPages}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={page >= totalPages || isLoading}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                Next
                <ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        </Card>
      </div>

      {/* Transaction Detail & Override Modal */}
      <Modal
        open={Boolean(editingTx)}
        onClose={() => {
          if (!isSavingModal) setEditingTx(null);
        }}
        title={
          editingTx?.merchant_name ||
          editingTx?.raw_description ||
          "Edit Transaction"
        }
        description={
          editingTx
            ? `${editingTx.account_name} · Posted ${formatDate(editingTx.posted_date, "medium")}`
            : undefined
        }
        footer={
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={isSavingModal}
              onClick={() => setEditingTx(null)}
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              size="sm"
              isLoading={isSavingModal}
              onClick={() => void handleSaveModal()}
            >
              Save Changes
            </Button>
          </>
        }
      >
        {editingTx && (
          <div className="space-y-4">
            {/* Key Metadata Strip */}
            <div className="flex items-center justify-between rounded-xl border border-slate-800 bg-slate-950/70 px-4 py-3">
              <div>
                <p className="text-[11px] uppercase tracking-wider text-slate-500">
                  Normalized Amount
                </p>
                <p
                  className={cn(
                    "font-mono text-lg font-bold tabular-nums",
                    toNumber(editingTx.amount) > 0
                      ? "text-emerald-400"
                      : "text-slate-100"
                  )}
                >
                  {formatCurrency(editingTx.amount, {
                    currency: editingTx.currency,
                    showSign: toNumber(editingTx.amount) > 0,
                  })}
                </p>
              </div>
              <div className="text-right text-xs text-slate-400">
                <p>
                  Source:{" "}
                  <Badge
                    variant={
                      editingTx.category_source === "USER" ? "violet" : "slate"
                    }
                  >
                    {editingTx.category_source}
                  </Badge>
                </p>
                {editingTx.plaid_pfc_primary && (
                  <p className="mt-1 font-mono text-[11px] text-slate-500">
                    PFC: {editingTx.plaid_pfc_primary}
                  </p>
                )}
              </div>
            </div>

            {/* Category Override */}
            <Select
              label="Category Override (locked from automatic sync overwrites)"
              value={draftCategoryId}
              onChange={(e) => setDraftCategoryId(e.target.value)}
            >
              <option value="">Use Automatic Category / Uncategorized</option>
              {categories.map((cat) => (
                <option key={cat.id} value={cat.id}>
                  {cat.name} ({cat.group_type})
                </option>
              ))}
            </Select>

            {/* Cash Flow Type */}
            <Select
              label="Cash Flow Classification"
              value={draftCashFlowType}
              onChange={(e) =>
                setDraftCashFlowType(e.target.value as CashFlowType)
              }
            >
              <option value="INCOME">INCOME — Cash Inflow</option>
              <option value="EXPENSE">EXPENSE — Living / Discretionary Spend</option>
              <option value="TRANSFER">
                TRANSFER — Internal Move / CC Payment (Excluded from Cash Flow)
              </option>
              <option value="INVESTMENT">
                INVESTMENT — Capital Asset Contribution / Trade
              </option>
            </Select>

            {/* Exclude Toggle */}
            <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-800 bg-slate-950/60 px-3.5 py-3">
              <div>
                <p className="text-xs font-semibold text-slate-200">
                  Exclude from Cash Flow & Budgets
                </p>
                <p className="text-[11px] text-slate-500">
                  Useful for reimbursable work expenses or one-off duplicates
                </p>
              </div>
              <input
                type="checkbox"
                checked={draftExcluded}
                onChange={(e) => setDraftExcluded(e.target.checked)}
                className="h-4 w-4 rounded border-slate-700 bg-slate-900 accent-emerald-500"
              />
            </label>

            {/* Notes */}
            <div className="space-y-1.5">
              <label
                htmlFor="tx-notes"
                className="block text-xs font-medium text-slate-300"
              >
                Personal Notes
              </label>
              <textarea
                id="tx-notes"
                rows={3}
                value={draftNotes}
                onChange={(e) => setDraftNotes(e.target.value)}
                placeholder="Add context (e.g., split dinner with friends, annual renewal)..."
                className="w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
              />
            </div>

            {editingTx.transfer_pair_id && (
              <div className="flex items-center gap-2 rounded-lg border border-sky-500/30 bg-sky-500/10 px-3 py-2 text-xs text-sky-200">
                <ArrowLeftRight className="h-4 w-4 shrink-0 text-sky-400" />
                <span>
                  Paired with transfer leg{" "}
                  <code className="font-mono text-[11px]">
                    {editingTx.transfer_pair_id.slice(0, 8)}...
                  </code>
                </span>
              </div>
            )}
          </div>
        )}
      </Modal>
    </AppShell>
  );
}

export default function TransactionsPage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex min-h-screen items-center justify-center bg-slate-950 text-slate-300">
          <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
        </div>
      }
    >
      <TransactionsLedgerContent />
    </React.Suspense>
  );
}
