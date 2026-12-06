"use client";

import * as React from "react";
import Link from "next/link";
import {
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Building2,
  Check,
  CheckCircle2,
  CreditCard,
  Eye,
  EyeOff,
  Globe,
  Landmark,
  Loader2,
  Pencil,
  RefreshCw,
  ShieldAlert,
  Trash2,
  TrendingUp,
  Wallet,
  X,
} from "lucide-react";
import { accountsApi, ApiRequestError, institutionsApi } from "@/lib/api";
import { formatCurrency, formatRelativeTime, toNumber } from "@/lib/format";
import type {
  AccountOut,
  AccountType,
  AccountsSummary,
  ConnectionStatus,
  InstitutionConnectionOut,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import { getCurrencyMeta, useCurrency } from "@/components/CurrencyProvider";
import { AppShell } from "@/components/layout/AppShell";
import { ConnectBankButton } from "@/components/plaid/ConnectBankButton";
import { SyncProgressStepper } from "@/components/plaid/SyncProgressStepper";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/Card";
import { Modal } from "@/components/ui/Modal";

const ACCOUNT_GROUP_ORDER: AccountType[] = [
  "DEPOSITORY",
  "CREDIT",
  "INVESTMENT",
  "LOAN",
];

const ACCOUNT_GROUP_META: Record<
  AccountType,
  {
    title: string;
    subtitle: string;
    icon: React.ComponentType<{ className?: string }>;
    accent: string;
  }
> = {
  DEPOSITORY: {
    title: "Cash & Depository",
    subtitle: "Checking, savings & money market accounts",
    icon: Landmark,
    accent: "text-emerald-400 bg-emerald-500/15",
  },
  CREDIT: {
    title: "Credit Cards",
    subtitle: "Revolving credit lines & balances owed",
    icon: CreditCard,
    accent: "text-rose-400 bg-rose-500/15",
  },
  INVESTMENT: {
    title: "Investments & Retirement",
    subtitle: "Brokerage, 401(k) & IRA accounts",
    icon: TrendingUp,
    accent: "text-sky-400 bg-sky-500/15",
  },
  LOAN: {
    title: "Loans & Mortgages",
    subtitle: "Installment loans, auto & home mortgages",
    icon: Wallet,
    accent: "text-amber-400 bg-amber-500/15",
  },
};

function getStatusBadgeMeta(status: ConnectionStatus): {
  label: string;
  variant: BadgeVariant;
  icon: React.ReactNode;
} {
  switch (status) {
    case "ACTIVE":
      return {
        label: "ACTIVE",
        variant: "emerald",
        icon: <CheckCircle2 className="h-3 w-3" />,
      };
    case "PENDING_INITIAL_SYNC":
      return {
        label: "SYNCING",
        variant: "sky",
        icon: <Loader2 className="h-3 w-3 animate-spin" />,
      };
    case "REQUIRES_REAUTH":
      return {
        label: "REQUIRES REAUTH",
        variant: "amber",
        icon: <ShieldAlert className="h-3 w-3" />,
      };
    case "ERROR":
      return {
        label: "ERROR",
        variant: "rose",
        icon: <AlertCircle className="h-3 w-3" />,
      };
    case "DISCONNECTED":
      return {
        label: "DISCONNECTED",
        variant: "slate",
        icon: null,
      };
  }
}

export default function AccountsPage() {
  const { isAuthenticated } = useAuth();
  const {
    activeCurrency,
    setActiveCurrency,
    availableCurrencies,
    refreshCurrencies,
  } = useCurrency();

  const [showAllCurrencies, setShowAllCurrencies] = React.useState(false);
  const [institutions, setInstitutions] = React.useState<
    InstitutionConnectionOut[]
  >([]);
  const [accounts, setAccounts] = React.useState<AccountOut[]>([]);
  const [summary, setSummary] = React.useState<AccountsSummary | null>(null);
  const [summaryByCurrency, setSummaryByCurrency] = React.useState<
    Record<string, AccountsSummary>
  >({});
  const [isLoading, setIsLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const [syncingId, setSyncingId] = React.useState<string | null>(null);
  const [activeSyncConnection, setActiveSyncConnection] =
    React.useState<InstitutionConnectionOut | null>(null);

  const [disconnectTarget, setDisconnectTarget] =
    React.useState<InstitutionConnectionOut | null>(null);
  const [isDisconnecting, setIsDisconnecting] = React.useState(false);

  const [togglingAccountId, setTogglingAccountId] = React.useState<
    string | null
  >(null);
  const [editingBalanceId, setEditingBalanceId] = React.useState<string | null>(
    null
  );
  const [editingBalanceValue, setEditingBalanceValue] = React.useState<string>(
    ""
  );
  const [savingBalanceId, setSavingBalanceId] = React.useState<string | null>(
    null
  );

  const currency = activeCurrency;
  const activeCurrencyMeta = getCurrencyMeta(activeCurrency);

  const loadData = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoading(true);
    setError(null);
    try {
      const [instRes, accRes] = await Promise.all([
        institutionsApi.list(),
        accountsApi.list(showAllCurrencies ? undefined : activeCurrency),
      ]);
      setInstitutions(instRes.items);
      setAccounts(accRes.accounts);
      setSummary(accRes.summary);
      setSummaryByCurrency(accRes.summary_by_currency ?? {});
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load institutions and accounts."
      );
    } finally {
      setIsLoading(false);
    }
  }, [activeCurrency, isAuthenticated, showAllCurrencies]);

  React.useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleDataAndCurrenciesRefresh = React.useCallback(async () => {
    await Promise.all([refreshCurrencies(), loadData()]);
  }, [loadData, refreshCurrencies]);

  const handleManualSync = async (inst: InstitutionConnectionOut) => {
    setSyncingId(inst.id);
    setError(null);
    try {
      await institutionsApi.triggerSync(inst.id);
      setActiveSyncConnection(inst);
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : `Failed to trigger sync for ${inst.institution_name}.`
      );
    } finally {
      setSyncingId(null);
    }
  };

  const handleConfirmDisconnect = async () => {
    if (!disconnectTarget) return;
    setIsDisconnecting(true);
    setError(null);
    try {
      await institutionsApi.disconnect(disconnectTarget.id);
      setDisconnectTarget(null);
      await handleDataAndCurrenciesRefresh();
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : `Failed to disconnect ${disconnectTarget.institution_name}.`
      );
    } finally {
      setIsDisconnecting(false);
    }
  };

  const handleToggleHidden = async (account: AccountOut) => {
    setTogglingAccountId(account.id);
    setError(null);
    try {
      const updated = await accountsApi.update(account.id, {
        is_hidden: !account.is_hidden,
      });
      setAccounts((prev) =>
        prev.map((a) => (a.id === updated.id ? updated : a))
      );
      // Refresh summary totals & currencies so hidden accounts reflect immediately
      const refreshed = await accountsApi.list(
        showAllCurrencies ? undefined : activeCurrency
      );
      setAccounts(refreshed.accounts);
      setSummary(refreshed.summary);
      setSummaryByCurrency(refreshed.summary_by_currency ?? {});
      void refreshCurrencies();
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to update account visibility."
      );
    } finally {
      setTogglingAccountId(null);
    }
  };

  const handleStartEditBalance = (account: AccountOut) => {
    setEditingBalanceId(account.id);
    setEditingBalanceValue(String(Math.abs(toNumber(account.current_balance))));
  };

  const handleSaveBalance = async (account: AccountOut) => {
    const cleaned = editingBalanceValue.replace(/[$,\s]/g, "").trim();
    const numeric = Number(cleaned);
    if (!cleaned || !Number.isFinite(numeric)) {
      setError("Please enter a valid numeric balance (e.g., 125.50).");
      return;
    }
    setSavingBalanceId(account.id);
    setError(null);
    try {
      await accountsApi.update(account.id, {
        current_balance: numeric.toFixed(2),
      });
      setEditingBalanceId(null);
      const refreshed = await accountsApi.list(
        showAllCurrencies ? undefined : activeCurrency
      );
      setAccounts(refreshed.accounts);
      setSummary(refreshed.summary);
      setSummaryByCurrency(refreshed.summary_by_currency ?? {});
    } catch (err) {
      setError(
        err instanceof ApiRequestError
          ? err.detail
          : "Failed to update account balance."
      );
    } finally {
      setSavingBalanceId(null);
    }
  };

  const groupedAccounts = React.useMemo(() => {
    const groups: Record<AccountType, AccountOut[]> = {
      DEPOSITORY: [],
      CREDIT: [],
      INVESTMENT: [],
      LOAN: [],
    };
    for (const acc of accounts) {
      const key = (
        ACCOUNT_GROUP_ORDER.includes(acc.type as AccountType)
          ? acc.type
          : "DEPOSITORY"
      ) as AccountType;
      groups[key].push(acc);
    }
    return groups;
  }, [accounts]);

  const activeInstitutions = institutions.filter(
    (i) => i.status !== "DISCONNECTED"
  );
  const currencySummaryEntries = React.useMemo(
    () => Object.entries(summaryByCurrency),
    [summaryByCurrency]
  );
  const isMultiCurrency =
    currencySummaryEntries.length >= 2 || availableCurrencies.length >= 2;

  return (
    <AppShell onDataRefresh={() => void handleDataAndCurrenciesRefresh()}>
      <div className="space-y-6">
        {/* Page Header */}
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                Accounts &amp; Connections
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
              Manage linked Plaid institutions, trigger on-demand syncs, and
              control account visibility.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            {isMultiCurrency && (
              <div className="inline-flex rounded-xl border border-slate-800 bg-slate-900/90 p-1">
                <button
                  type="button"
                  onClick={() => setShowAllCurrencies(false)}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors",
                    !showAllCurrencies
                      ? "bg-emerald-500 font-semibold text-slate-950"
                      : "text-slate-400 hover:text-slate-100"
                  )}
                >
                  {activeCurrencyMeta.flag} {activeCurrency}
                </button>
                <button
                  type="button"
                  onClick={() => setShowAllCurrencies(true)}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors",
                    showAllCurrencies
                      ? "bg-sky-500 font-semibold text-slate-950"
                      : "text-slate-400 hover:text-slate-100"
                  )}
                >
                  All Currencies
                </button>
              </div>
            )}
            <ConnectBankButton
              flowType="banking"
              label="Connect Bank"
              onSyncComplete={() => void handleDataAndCurrenciesRefresh()}
            />
            <ConnectBankButton
              flowType="investments"
              variant="secondary"
              label="Connect Brokerage"
              onSyncComplete={() => void handleDataAndCurrenciesRefresh()}
            />
            <Button
              variant="ghost"
              size="icon"
              onClick={() => void handleDataAndCurrenciesRefresh()}
              title="Refresh accounts"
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

        {/* Per-Currency Balance Sheet Cards when 2+ Currencies Exist */}
        {currencySummaryEntries.length >= 2 ? (
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Balance Sheet by Currency (Isolated — No FX Mixing)
              </p>
              <span className="text-[11px] text-slate-500">
                Click a currency card to filter accounts below
              </span>
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
              {currencySummaryEntries.map(([code, curSummary]) => {
                const meta = getCurrencyMeta(code);
                const isSelected = !showAllCurrencies && activeCurrency === code;
                return (
                  <div
                    key={code}
                    role="button"
                    tabIndex={0}
                    onClick={() => {
                      setActiveCurrency(code);
                      setShowAllCurrencies(false);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        setActiveCurrency(code);
                        setShowAllCurrencies(false);
                      }
                    }}
                    className={cn(
                      "cursor-pointer rounded-2xl border p-5 transition-all",
                      isSelected
                        ? "border-emerald-500/50 bg-emerald-500/10 shadow-sm ring-1 ring-emerald-500/20"
                        : "border-slate-800/90 bg-slate-900/70 hover:border-slate-700 hover:bg-slate-900"
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="text-lg">{meta.flag}</span>
                        <div>
                          <p className="text-sm font-bold text-white">
                            {code} Ledger
                          </p>
                          <p className="text-[11px] text-slate-400">
                            {meta.name}
                          </p>
                        </div>
                      </div>
                      <Link
                        href={`/ledgers/${encodeURIComponent(code)}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          setActiveCurrency(code);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700/80 bg-slate-950/70 px-2 py-1 text-[11px] font-medium text-emerald-300 transition-colors hover:border-emerald-500/40 hover:bg-emerald-500/15"
                      >
                        <span>Dashboard</span>
                        <ArrowUpRight className="h-3 w-3" />
                      </Link>
                    </div>

                    <div className="mt-4 grid grid-cols-3 gap-4 border-t border-slate-800/80 pt-3 font-mono tabular-nums">
                      <div className="min-w-0">
                        <p className="font-sans text-[10px] uppercase tracking-wider text-slate-500">
                          Assets
                        </p>
                        <p className="mt-0.5 truncate text-xs font-semibold text-sky-300 sm:text-sm">
                          {formatCurrency(curSummary.total_assets, {
                            currency: code,
                          })}
                        </p>
                      </div>
                      <div className="min-w-0">
                        <p className="font-sans text-[10px] uppercase tracking-wider text-slate-500">
                          Liabilities
                        </p>
                        <p className="mt-0.5 truncate text-xs font-semibold text-rose-400 sm:text-sm">
                          {formatCurrency(
                            Math.abs(toNumber(curSummary.total_liabilities)),
                            { currency: code }
                          )}
                        </p>
                      </div>
                      <div className="min-w-0 text-right">
                        <p className="font-sans text-[10px] uppercase tracking-wider text-slate-500">
                          Net Worth
                        </p>
                        <p className="mt-0.5 truncate text-xs font-bold text-emerald-400 sm:text-sm">
                          {formatCurrency(curSummary.net_worth, {
                            currency: code,
                          })}
                        </p>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        ) : (
          /* Single-Currency Summary Balance Strip */
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <Card>
              <CardContent className="p-5">
                <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Total Assets ({currency})
                </p>
                <p className="mt-2 font-mono text-2xl font-bold tabular-nums text-sky-300">
                  {formatCurrency(summary?.total_assets, { currency })}
                </p>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-5">
                <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Total Liabilities ({currency})
                </p>
                <p className="mt-2 font-mono text-2xl font-bold tabular-nums text-rose-400">
                  {formatCurrency(Math.abs(toNumber(summary?.total_liabilities)), {
                    currency,
                  })}
                </p>
              </CardContent>
            </Card>
            <Card>
              <CardContent className="p-5">
                <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
                  Net Worth ({currency})
                </p>
                <p className="mt-2 font-mono text-2xl font-bold tabular-nums text-emerald-400">
                  {formatCurrency(summary?.net_worth, { currency })}
                </p>
              </CardContent>
            </Card>
          </div>
        )}

        {/* Connected Institutions Section */}
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-2">
            <div>
              <CardTitle className="flex items-center gap-2">
                <Building2 className="h-4 w-4 text-emerald-400" />
                <span>Connected Institutions</span>
              </CardTitle>
              <CardDescription>
                {activeInstitutions.length} active{" "}
                {activeInstitutions.length === 1 ? "connection" : "connections"}{" "}
                with encrypted token storage
              </CardDescription>
            </div>
          </CardHeader>

          <CardContent>
            {isLoading ? (
              <div className="space-y-3">
                {Array.from({ length: 2 }).map((_, i) => (
                  <div
                    key={i}
                    className="h-24 w-full animate-pulse rounded-xl bg-slate-800/50"
                  />
                ))}
              </div>
            ) : institutions.length === 0 ? (
              <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 py-12 text-center">
                <Building2 className="h-8 w-8 text-slate-600" />
                <p className="mt-3 text-sm font-medium text-slate-300">
                  No financial institutions connected yet
                </p>
                <p className="mt-1 max-w-md text-xs text-slate-500">
                  Use &ldquo;Connect Bank&rdquo; above to link a real bank via
                  Plaid or test immediately in local Mock Sandbox mode.
                </p>
              </div>
            ) : (
              <div className="space-y-3">
                {institutions.map((inst) => {
                  const statusMeta = getStatusBadgeMeta(inst.status);
                  const isDisconnected = inst.status === "DISCONNECTED";

                  return (
                    <div
                      key={inst.id}
                      className={cn(
                        "rounded-xl border p-4 transition-colors",
                        inst.status === "REQUIRES_REAUTH"
                          ? "border-amber-500/40 bg-amber-500/5"
                          : inst.status === "ERROR"
                          ? "border-rose-500/35 bg-rose-500/5"
                          : "border-slate-800/80 bg-slate-950/50"
                      )}
                    >
                      <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
                        <div className="flex items-start gap-3.5">
                          <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-slate-700/80 bg-slate-900 font-mono text-xs font-bold text-emerald-300">
                            {inst.institution_name.slice(0, 2).toUpperCase()}
                          </div>

                          <div className="min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <h3 className="text-sm font-semibold text-slate-100">
                                {inst.institution_name}
                              </h3>
                              <Badge variant={statusMeta.variant}>
                                {statusMeta.icon}
                                {statusMeta.label}
                              </Badge>
                              {inst.products_enabled.map((product) => (
                                <span
                                  key={product}
                                  className="rounded-md bg-slate-800/90 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-slate-400"
                                >
                                  {product}
                                </span>
                              ))}
                            </div>

                            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-400">
                              <span>
                                {inst.account_count}{" "}
                                {inst.account_count === 1
                                  ? "account"
                                  : "accounts"}
                              </span>
                              <span>
                                Last synced:{" "}
                                <span className="text-slate-300">
                                  {formatRelativeTime(inst.last_successful_sync)}
                                </span>
                              </span>
                              {inst.historical_update_complete && (
                                <span className="text-emerald-400/90">
                                  Full history synced
                                </span>
                              )}
                            </div>

                            {(inst.error_message || inst.error_code) && (
                              <div className="mt-2 flex items-center gap-1.5 text-xs text-amber-300">
                                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                                <span>
                                  {inst.error_message || inst.error_code}
                                </span>
                              </div>
                            )}
                          </div>
                        </div>

                        {!isDisconnected && (
                          <div className="flex flex-wrap items-center gap-2">
                            {inst.status === "REQUIRES_REAUTH" && (
                              <ConnectBankButton
                                connectionId={inst.id}
                                institutionNameForUpdate={inst.institution_name}
                                variant="amber"
                                size="sm"
                                showIcon={false}
                                label="Fix Connection"
                                onSyncComplete={() =>
                                  void handleDataAndCurrenciesRefresh()
                                }
                              />
                            )}

                            {inst.status === "PENDING_INITIAL_SYNC" && (
                              <Button
                                variant="secondary"
                                size="sm"
                                onClick={() => setActiveSyncConnection(inst)}
                              >
                                View Progress
                              </Button>
                            )}

                            <Button
                              variant="outline"
                              size="sm"
                              isLoading={syncingId === inst.id}
                              onClick={() => void handleManualSync(inst)}
                            >
                              {syncingId !== inst.id && (
                                <RefreshCw className="h-3.5 w-3.5" />
                              )}
                              <span>Sync Now</span>
                            </Button>

                            <Button
                              variant="danger"
                              size="sm"
                              onClick={() => setDisconnectTarget(inst)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              <span>Disconnect</span>
                            </Button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </CardContent>
        </Card>

        {/* Accounts Grouped by Type */}
        <div className="space-y-4">
          {ACCOUNT_GROUP_ORDER.map((groupKey) => {
            const list = groupedAccounts[groupKey];
            if (!isLoading && list.length === 0) return null;
            const meta = ACCOUNT_GROUP_META[groupKey];
            const Icon = meta.icon;
            const visibleByCurrency = new Map<string, number>();
            for (const a of list) {
              if (a.is_hidden) continue;
              const code = (a.currency || currency).toUpperCase();
              visibleByCurrency.set(
                code,
                (visibleByCurrency.get(code) ?? 0) + toNumber(a.current_balance)
              );
            }
            const groupTotalEntries = Array.from(visibleByCurrency.entries());

            return (
              <Card key={groupKey}>
                <CardHeader className="flex flex-row items-center justify-between gap-4">
                  <div className="flex items-center gap-3">
                    <div
                      className={cn(
                        "flex h-9 w-9 items-center justify-center rounded-xl",
                        meta.accent
                      )}
                    >
                      <Icon className="h-4 w-4" />
                    </div>
                    <div>
                      <CardTitle>{meta.title}</CardTitle>
                      <CardDescription>{meta.subtitle}</CardDescription>
                    </div>
                  </div>
                  <div className="text-right font-mono tabular-nums">
                    <p className="text-xs text-slate-500">Visible Total</p>
                    {groupTotalEntries.length === 0 ? (
                      <p
                        className={cn(
                          "text-base font-bold",
                          groupKey === "CREDIT" || groupKey === "LOAN"
                            ? "text-rose-400"
                            : "text-slate-100"
                        )}
                      >
                        {formatCurrency(0, { currency })}
                      </p>
                    ) : (
                      <div className="flex flex-col items-end gap-0.5">
                        {groupTotalEntries.map(([code, subtotal]) => (
                          <p
                            key={code}
                            className={cn(
                              "text-base font-bold",
                              groupKey === "CREDIT" || groupKey === "LOAN"
                                ? "text-rose-400"
                                : "text-slate-100"
                            )}
                          >
                            {formatCurrency(Math.abs(subtotal), {
                              currency: code,
                            })}
                          </p>
                        ))}
                      </div>
                    )}
                  </div>
                </CardHeader>

                <CardContent className="space-y-2.5">
                  {list.map((acc) => {
                    const currentBal = toNumber(acc.current_balance);
                    const creditLimit = acc.credit_limit
                      ? toNumber(acc.credit_limit)
                      : null;
                    const utilization =
                      creditLimit && creditLimit > 0
                        ? Math.min(100, (Math.abs(currentBal) / creditLimit) * 100)
                        : null;

                    return (
                      <div
                        key={acc.id}
                        className={cn(
                          "flex flex-col gap-3 rounded-xl border border-slate-800/80 bg-slate-950/50 p-4 sm:flex-row sm:items-center sm:justify-between",
                          acc.is_hidden && "opacity-55"
                        )}
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <p className="text-sm font-semibold text-slate-100">
                              {acc.name}
                            </p>
                            {acc.mask && (
                              <span className="font-mono text-xs text-slate-500">
                                •••• {acc.mask}
                              </span>
                            )}
                            {acc.subtype && (
                              <Badge variant="slate" className="uppercase">
                                {acc.subtype.replace(/_/g, " ")}
                              </Badge>
                            )}
                            {isMultiCurrency && (
                              <Badge
                                variant="emerald"
                                className="font-mono text-[10px]"
                              >
                                {acc.currency}
                              </Badge>
                            )}
                            {acc.is_hidden && (
                              <Badge variant="amber">Hidden</Badge>
                            )}
                          </div>
                          <p className="truncate text-xs text-slate-400">
                            {acc.institution_name || "Manual Account"}
                            {acc.official_name &&
                            acc.official_name !== acc.name
                              ? ` · ${acc.official_name}`
                              : ""}
                          </p>

                          {utilization !== null && creditLimit !== null && (
                            <div className="flex max-w-xs items-center gap-2 pt-1">
                              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800">
                                <div
                                  className={cn(
                                    "h-full rounded-full",
                                    utilization > 75
                                      ? "bg-rose-400"
                                      : utilization > 30
                                      ? "bg-amber-400"
                                      : "bg-emerald-400"
                                  )}
                                  style={{ width: `${utilization}%` }}
                                />
                              </div>
                              <span className="font-mono text-[11px] tabular-nums text-slate-400">
                                {utilization.toFixed(0)}% of{" "}
                                {formatCurrency(creditLimit, {
                                  currency: acc.currency,
                                  decimals: 0,
                                })}
                              </span>
                            </div>
                          )}
                        </div>

                        <div className="flex items-center justify-between gap-3 sm:justify-end">
                          {editingBalanceId === acc.id ? (
                            <div className="flex items-center gap-1.5">
                              <input
                                type="text"
                                inputMode="decimal"
                                value={editingBalanceValue}
                                onChange={(e) =>
                                  setEditingBalanceValue(e.target.value)
                                }
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    void handleSaveBalance(acc);
                                  } else if (e.key === "Escape") {
                                    setEditingBalanceId(null);
                                  }
                                }}
                                aria-label="Edit manual account balance"
                                className="h-8 w-28 rounded-lg border border-emerald-500/50 bg-slate-950 px-2.5 text-right font-mono text-sm text-white focus:outline-none"
                                autoFocus
                              />
                              <Button
                                size="sm"
                                isLoading={savingBalanceId === acc.id}
                                onClick={() => void handleSaveBalance(acc)}
                                title="Save balance"
                              >
                                {savingBalanceId !== acc.id && (
                                  <Check className="h-3.5 w-3.5" />
                                )}
                              </Button>
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => setEditingBalanceId(null)}
                                title="Cancel"
                              >
                                <X className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                          ) : (
                            <div className="flex items-center gap-2">
                              <div className="text-right font-mono tabular-nums">
                                <p
                                  className={cn(
                                    "text-base font-bold",
                                    groupKey === "CREDIT" ||
                                      groupKey === "LOAN"
                                      ? "text-rose-300"
                                      : "text-slate-100"
                                  )}
                                >
                                  {formatCurrency(Math.abs(currentBal), {
                                    currency: acc.currency,
                                  })}
                                </p>
                                {acc.available_balance !== null && (
                                  <p className="text-[11px] text-slate-500">
                                    Avail:{" "}
                                    {formatCurrency(acc.available_balance, {
                                      currency: acc.currency,
                                    })}
                                  </p>
                                )}
                              </div>
                              {!acc.connection_id && (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => handleStartEditBalance(acc)}
                                  title="Edit manual account balance"
                                  className="px-2 text-slate-400 hover:text-emerald-300"
                                >
                                  <Pencil className="h-3.5 w-3.5" />
                                </Button>
                              )}
                            </div>
                          )}

                          <Button
                            variant="outline"
                            size="sm"
                            isLoading={togglingAccountId === acc.id}
                            onClick={() => void handleToggleHidden(acc)}
                            title={
                              acc.is_hidden
                                ? "Include account in dashboard & net worth"
                                : "Hide account from dashboard & net worth"
                            }
                          >
                            {togglingAccountId !== acc.id &&
                              (acc.is_hidden ? (
                                <Eye className="h-3.5 w-3.5" />
                              ) : (
                                <EyeOff className="h-3.5 w-3.5" />
                              ))}
                            <span>{acc.is_hidden ? "Unhide" : "Hide"}</span>
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </CardContent>
              </Card>
            );
          })}
        </div>
      </div>

      {/* Live Sync Progress Modal */}
      <Modal
        open={Boolean(activeSyncConnection)}
        onClose={() => {
          setActiveSyncConnection(null);
          void handleDataAndCurrenciesRefresh();
        }}
        title="Institution Sync Progress"
        description="Streaming live delta & backfill status via Server-Sent Events."
        maxWidthClass="max-w-lg"
      >
        {activeSyncConnection && (
          <SyncProgressStepper
            connectionId={activeSyncConnection.id}
            institutionName={activeSyncConnection.institution_name}
            onComplete={() => void handleDataAndCurrenciesRefresh()}
            onClose={() => {
              setActiveSyncConnection(null);
              void handleDataAndCurrenciesRefresh();
            }}
          />
        )}
      </Modal>

      {/* Disconnect Confirmation Modal */}
      <Modal
        open={Boolean(disconnectTarget)}
        onClose={() => {
          if (!isDisconnecting) setDisconnectTarget(null);
        }}
        title={`Disconnect ${disconnectTarget?.institution_name ?? "Institution"}?`}
        description="This immediately revokes the Plaid access token to prevent recurring billing and wipes encrypted credentials."
        footer={
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={isDisconnecting}
              onClick={() => setDisconnectTarget(null)}
            >
              Cancel
            </Button>
            <Button
              variant="danger"
              size="sm"
              isLoading={isDisconnecting}
              onClick={() => void handleConfirmDisconnect()}
            >
              Confirm Disconnect
            </Button>
          </>
        }
      >
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-xs text-rose-200">
          <p className="font-semibold">What happens when you disconnect:</p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-rose-300/90">
            <li>
              Calls Plaid <code>/item/remove</code> to revoke access
              immediately.
            </li>
            <li>
              Marks the institution connection as <code>DISCONNECTED</code> and
              wipes stored encrypted tokens.
            </li>
            <li>
              Existing historical transactions remain preserved in your ledger
              for auditability.
            </li>
          </ul>
        </div>
      </Modal>
    </AppShell>
  );
}
