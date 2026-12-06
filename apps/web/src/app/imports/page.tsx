"use client";

import * as React from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  ArrowDownLeft,
  ArrowRight,
  ArrowUpRight,
  Building2,
  CalendarRange,
  CheckCircle2,
  CreditCard,
  FileSpreadsheet,
  Landmark,
  Loader2,
  PlusCircle,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import { accountsApi, ApiRequestError, importsApi } from "@/lib/api";
import { formatCurrency, formatDate, toNumber } from "@/lib/format";
import type {
  AccountOut,
  AccountType,
  CsvCommitResponse,
  CsvPresetOut,
  CsvPreviewResponse,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { useAuth } from "@/components/AuthProvider";
import {
  COMMON_CURRENCY_CODES,
  getCurrencyMeta,
  normalizeCurrencyCode,
  useCurrency,
} from "@/components/CurrencyProvider";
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
import { Input } from "@/components/ui/Input";

const ACCOUNT_TYPE_OPTIONS: Array<{ value: AccountType; label: string }> = [
  { value: "CREDIT", label: "Credit Card" },
  { value: "DEPOSITORY", label: "Checking / Savings" },
  { value: "INVESTMENT", label: "Brokerage / Retirement" },
  { value: "LOAN", label: "Loan / Liability" },
];

function normalizeAccountType(raw: string | undefined | null): AccountType {
  const upper = (raw ?? "").toUpperCase();
  if (
    upper === "DEPOSITORY" ||
    upper === "CREDIT" ||
    upper === "INVESTMENT" ||
    upper === "LOAN"
  ) {
    return upper;
  }
  return "CREDIT";
}

function getPresetVisual(presetId: string, accountType: string) {
  const id = presetId.toLowerCase();
  if (id.includes("apple")) {
    return {
      short: "AC",
      accent: "bg-slate-200/15 border-slate-400/35 text-slate-100",
      icon: CreditCard,
    };
  }
  if (id.includes("chase")) {
    return {
      short: "CH",
      accent: "bg-sky-500/15 border-sky-500/35 text-sky-300",
      icon: Landmark,
    };
  }
  if (id.includes("amex") || id.includes("american")) {
    return {
      short: "AX",
      accent: "bg-indigo-500/15 border-indigo-500/35 text-indigo-300",
      icon: CreditCard,
    };
  }
  if (id.includes("citi")) {
    return {
      short: "CI",
      accent: "bg-blue-500/15 border-blue-500/35 text-blue-300",
      icon: CreditCard,
    };
  }
  if (id.includes("bofa") || id.includes("america")) {
    return {
      short: "BA",
      accent: "bg-rose-500/15 border-rose-500/35 text-rose-300",
      icon: Landmark,
    };
  }
  if (id.includes("fidelity")) {
    return {
      short: "FD",
      accent: "bg-emerald-500/15 border-emerald-500/35 text-emerald-300",
      icon: TrendingUp,
    };
  }
  if (id.includes("vanguard")) {
    return {
      short: "VG",
      accent: "bg-teal-500/15 border-teal-500/35 text-teal-300",
      icon: TrendingUp,
    };
  }
  const type = accountType.toUpperCase();
  return {
    short: "CSV",
    accent: "bg-amber-500/15 border-amber-500/35 text-amber-300",
    icon:
      type === "INVESTMENT"
        ? TrendingUp
        : type === "CREDIT"
        ? CreditCard
        : FileSpreadsheet,
  };
}

function formatPresetBadgeLabel(presetId: string): string {
  return presetId
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function ImportsPageInner() {
  const searchParams = useSearchParams();
  const presetParam = searchParams.get("preset");
  const { isAuthenticated } = useAuth();
  const { activeCurrency, setActiveCurrency, refreshCurrencies } =
    useCurrency();
  const { openCompanion } = useCompanion();

  // Presets & accounts
  const [presets, setPresets] = React.useState<CsvPresetOut[]>([]);
  const [accounts, setAccounts] = React.useState<AccountOut[]>([]);
  const [isLoadingInitial, setIsLoadingInitial] = React.useState(true);
  const [initialError, setInitialError] = React.useState<string | null>(null);

  // Step 1: Preset selection
  const [selectedPresetId, setSelectedPresetId] = React.useState<string>("");

  // Step 2: Account mode & CSV upload
  const [accountMode, setAccountMode] = React.useState<"existing" | "new">(
    "existing"
  );
  const [selectedAccountId, setSelectedAccountId] = React.useState<string>("");
  const [newAccountName, setNewAccountName] = React.useState<string>("");
  const [newAccountNameTouched, setNewAccountNameTouched] =
    React.useState(false);
  const [newAccountType, setNewAccountType] =
    React.useState<AccountType>("CREDIT");
  const [newAccountCurrencyChoice, setNewAccountCurrencyChoice] =
    React.useState<string>(() =>
      (COMMON_CURRENCY_CODES as readonly string[]).includes(activeCurrency)
        ? activeCurrency
        : "CUSTOM"
    );
  const [customAccountCurrency, setCustomAccountCurrency] =
    React.useState<string>(() =>
      (COMMON_CURRENCY_CODES as readonly string[]).includes(activeCurrency)
        ? ""
        : activeCurrency
    );
  const [newAccountSubtype, setNewAccountSubtype] = React.useState<string>("");
  const [newAccountMask, setNewAccountMask] = React.useState<string>("");
  const [newAccountBalance, setNewAccountBalance] = React.useState<string>("");
  const [committedCurrency, setCommittedCurrency] = React.useState<string>(
    activeCurrency
  );

  // CSV file & options (null = defer to bank preset default_invert_signs, e.g. true for Apple Card / Amex)
  const [fileName, setFileName] = React.useState<string | null>(null);
  const [fileSize, setFileSize] = React.useState<number>(0);
  const [csvText, setCsvText] = React.useState<string>("");
  const [invertSignsOverride, setInvertSignsOverride] = React.useState<
    boolean | null
  >(null);
  const [isDragging, setIsDragging] = React.useState<boolean>(false);
  const fileInputRef = React.useRef<HTMLInputElement | null>(null);

  // Step 3: Preview & commit
  const [preview, setPreview] = React.useState<CsvPreviewResponse | null>(null);
  const [isPreviewing, setIsPreviewing] = React.useState<boolean>(false);
  const [previewError, setPreviewError] = React.useState<string | null>(null);

  const [isCommitting, setIsCommitting] = React.useState<boolean>(false);
  const [commitError, setCommitError] = React.useState<string | null>(null);
  const [commitResult, setCommitResult] =
    React.useState<CsvCommitResponse | null>(null);

  const loadInitialData = React.useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoadingInitial(true);
    setInitialError(null);
    try {
      const [presetsRes, accountsRes] = await Promise.all([
        importsApi.listPresets(),
        accountsApi.list(),
      ]);
      const fetchedPresets = presetsRes.presets ?? [];
      const activeAccounts = (accountsRes.accounts ?? []).filter(
        (a) => !a.is_hidden
      );

      setPresets(fetchedPresets);
      setAccounts(activeAccounts);

      // Select preset from URL ?preset= if present, else first preset
      if (fetchedPresets.length > 0) {
        const normalizedParam = presetParam?.trim().toLowerCase();
        const matched = normalizedParam
          ? fetchedPresets.find(
              (p) => p.id.toLowerCase() === normalizedParam
            )
          : undefined;
        const initialPreset = matched ?? fetchedPresets[0];
        setSelectedPresetId((prev) => prev || initialPreset.id);
      }

      // Default account mode based on whether accounts exist
      if (activeAccounts.length > 0) {
        setSelectedAccountId((prev) => prev || activeAccounts[0].id);
      } else {
        setAccountMode("new");
      }
    } catch (err) {
      setInitialError(
        err instanceof ApiRequestError
          ? err.detail
          : "Unable to load CSV import presets and accounts."
      );
    } finally {
      setIsLoadingInitial(false);
    }
  }, [isAuthenticated, presetParam]);

  React.useEffect(() => {
    void loadInitialData();
  }, [loadInitialData]);

  // React to ?preset= changes when navigating from AI Companion action cards
  React.useEffect(() => {
    if (!presetParam || presets.length === 0) return;
    const normalizedParam = presetParam.trim().toLowerCase();
    const matched = presets.find(
      (p) => p.id.toLowerCase() === normalizedParam
    );
    if (matched) {
      setSelectedPresetId(matched.id);
    }
  }, [presetParam, presets]);

  const selectedPreset = React.useMemo<CsvPresetOut | null>(
    () => presets.find((p) => p.id === selectedPresetId) ?? presets[0] ?? null,
    [presets, selectedPresetId]
  );

  // Smartly sync default offline account name/type & reset sign override when preset changes
  React.useEffect(() => {
    if (!selectedPreset) return;
    setInvertSignsOverride(null);
    setNewAccountSubtype("");
    setNewAccountType(normalizeAccountType(selectedPreset.account_type));
    if (!newAccountNameTouched) {
      setNewAccountName(
        selectedPreset.id === "generic" ? "Offline Account" : selectedPreset.name
      );
    }
  }, [selectedPreset, newAccountNameTouched]);

  const effectiveInvertSigns =
    invertSignsOverride ?? Boolean(selectedPreset?.default_invert_signs);

  // Automatic preview whenever CSV text, preset, invertSignsOverride, or existing account changes
  React.useEffect(() => {
    if (!csvText.trim() || !isAuthenticated) {
      setPreview(null);
      setPreviewError(null);
      return;
    }

    let cancelled = false;
    const runPreview = async () => {
      setIsPreviewing(true);
      setPreviewError(null);
      setCommitError(null);
      try {
        const res = await importsApi.preview({
          csv_text: csvText,
          preset: selectedPresetId || undefined,
          invert_signs: invertSignsOverride ?? undefined,
          account_id:
            accountMode === "existing" && selectedAccountId
              ? selectedAccountId
              : undefined,
        });
        if (!cancelled) {
          setPreview(res);
          if (res.holdings && res.holdings.length > 0) {
            setNewAccountType("INVESTMENT");
            if (res.suggested_account_name && !newAccountNameTouched) {
              setNewAccountName(res.suggested_account_name);
            }
            if (res.suggested_account_subtype) {
              setNewAccountSubtype((prev) =>
                prev.trim() ? prev : res.suggested_account_subtype ?? ""
              );
            }
          }
        }
      } catch (err) {
        if (!cancelled) {
          setPreview(null);
          setPreviewError(
            err instanceof ApiRequestError
              ? err.detail
              : "Could not parse this CSV file. Check the format or try Generic CSV."
          );
        }
      } finally {
        if (!cancelled) {
          setIsPreviewing(false);
        }
      }
    };

    void runPreview();
    return () => {
      cancelled = true;
    };
  }, [
    csvText,
    selectedPresetId,
    invertSignsOverride,
    accountMode,
    selectedAccountId,
    isAuthenticated,
  ]);

  const handleFileSelected = async (file: File | null | undefined) => {
    if (!file) return;
    setCommitResult(null);
    setCommitError(null);
    setPreviewError(null);
    setNewAccountSubtype("");

    try {
      const text = await file.text();
      if (!text.trim()) {
        setPreviewError("The selected file is empty.");
        return;
      }
      setFileName(file.name);
      setFileSize(file.size);
      setCsvText(text);
    } catch {
      setPreviewError("Unable to read the selected CSV file.");
    }
  };

  const handleFileInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    void handleFileSelected(file);
    e.target.value = "";
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragging(false);
    const file = e.dataTransfer.files?.[0];
    void handleFileSelected(file);
  };

  const handleClearFile = () => {
    setFileName(null);
    setFileSize(0);
    setCsvText("");
    setPreview(null);
    setPreviewError(null);
    setCommitError(null);
    setCommitResult(null);
    setNewAccountSubtype("");
    setNewAccountMask("");
    setNewAccountBalance("");
    setNewAccountNameTouched(false);
    if (selectedPreset) {
      setNewAccountName(
        selectedPreset.id === "generic" ? "Offline Account" : selectedPreset.name
      );
    }
  };

  const resolvedNewAccountCurrency = React.useMemo(() => {
    const candidate =
      newAccountCurrencyChoice === "CUSTOM"
        ? customAccountCurrency
        : newAccountCurrencyChoice;
    return candidate.trim().toUpperCase();
  }, [customAccountCurrency, newAccountCurrencyChoice]);

  const isNewAccountCurrencyValid = /^[A-Z]{3}$/.test(
    resolvedNewAccountCurrency
  );

  const selectedExistingAccount = React.useMemo(
    () => accounts.find((a) => a.id === selectedAccountId) ?? null,
    [accounts, selectedAccountId]
  );

  const currency = React.useMemo(() => {
    if (accountMode === "existing") {
      return normalizeCurrencyCode(
        selectedExistingAccount?.currency,
        activeCurrency
      );
    }
    return isNewAccountCurrencyValid
      ? resolvedNewAccountCurrency
      : activeCurrency;
  }, [
    accountMode,
    activeCurrency,
    isNewAccountCurrencyValid,
    resolvedNewAccountCurrency,
    selectedExistingAccount?.currency,
  ]);

  const handleCommitImport = async () => {
    if (!csvText.trim()) return;
    if (accountMode === "existing" && !selectedAccountId) {
      setCommitError("Please select a target account before importing.");
      return;
    }
    if (accountMode === "new" && !newAccountName.trim()) {
      setCommitError("Please enter a name for your new offline account.");
      return;
    }
    if (accountMode === "new" && !isNewAccountCurrencyValid) {
      setCommitError(
        "Please enter a valid 3-letter ISO-4217 currency code (e.g., USD, CAD, EUR)."
      );
      return;
    }

    const targetCurrency = currency;
    setIsCommitting(true);
    setCommitError(null);
    try {
      const payload =
        accountMode === "existing"
          ? {
              csv_text: csvText,
              preset: selectedPresetId || undefined,
              invert_signs: invertSignsOverride ?? undefined,
              account_id: selectedAccountId,
            }
          : {
              csv_text: csvText,
              preset: selectedPresetId || undefined,
              invert_signs: invertSignsOverride ?? undefined,
              new_account: {
                name: newAccountName.trim(),
                type: newAccountType,
                currency: resolvedNewAccountCurrency,
                subtype: newAccountSubtype.trim() || undefined,
                mask: newAccountMask.trim() || undefined,
                current_balance: newAccountBalance.trim() || undefined,
              },
            };

      const res = await importsApi.commit(payload);
      setCommitResult(res);
      setCommittedCurrency(targetCurrency);

      // Refresh global currencies immediately so a brand-new currency ledger appears in the sidebar
      await refreshCurrencies();
      setActiveCurrency(targetCurrency);

      // Refresh account list so newly created offline account appears immediately
      try {
        const refreshed = await accountsApi.list();
        const activeAccounts = (refreshed.accounts ?? []).filter(
          (a) => !a.is_hidden
        );
        setAccounts(activeAccounts);
        setSelectedAccountId(res.account_id);
        setAccountMode("existing");
      } catch {
        // Non-blocking refresh
      }
    } catch (err) {
      setCommitError(
        err instanceof ApiRequestError
          ? err.detail
          : "Import failed. Please check the preview warnings and try again."
      );
    } finally {
      setIsCommitting(false);
    }
  };

  const previewHoldings = React.useMemo(
    () => preview?.holdings ?? [],
    [preview]
  );

  const canCommit =
    Boolean(csvText.trim()) &&
    Boolean(preview) &&
    !isPreviewing &&
    !isCommitting &&
    ((preview?.valid_rows ?? 0) > 0 || previewHoldings.length > 0) &&
    (accountMode === "existing"
      ? Boolean(selectedAccountId)
      : Boolean(newAccountName.trim()) && isNewAccountCurrencyValid);

  const previewRows = React.useMemo(
    () => (preview?.sample_rows ?? []).slice(0, 20),
    [preview]
  );

  const currentStep = commitResult
    ? 3
    : preview || csvText
    ? 3
    : selectedPreset
    ? 2
    : 1;

  return (
    <AppShell onDataRefresh={() => void loadInitialData()}>
      <div className="space-y-6">
        {/* Page Header */}
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex items-center gap-2.5">
              <h1 className="text-2xl font-bold tracking-tight text-white">
                CSV Statement Importer
              </h1>
              <Badge variant="emerald">AI-Guided</Badge>
            </div>
            <p className="mt-1 text-sm text-slate-400">
              Import Apple Card, credit card, checking, or brokerage CSV
              statements with automatic format detection, deduplication, and
              auto-categorization.
            </p>
          </div>

          {/* Step Indicator Pills */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {[
              { num: 1, label: "Choose Bank" },
              { num: 2, label: "Account & CSV" },
              { num: 3, label: "Preview & Import" },
            ].map((step) => {
              const reached = currentStep >= step.num;
              return (
                <div
                  key={step.num}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-medium",
                    reached
                      ? "border-emerald-500/35 bg-emerald-500/10 text-emerald-300"
                      : "border-slate-800 bg-slate-900/70 text-slate-500"
                  )}
                >
                  <span
                    className={cn(
                      "flex h-4 w-4 items-center justify-center rounded-full font-mono text-[10px] font-bold",
                      reached
                        ? "bg-emerald-500 text-slate-950"
                        : "bg-slate-800 text-slate-400"
                    )}
                  >
                    {step.num}
                  </span>
                  <span>{step.label}</span>
                </div>
              );
            })}
          </div>
        </div>

        {initialError && (
          <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>{initialError}</span>
          </div>
        )}

        {/* Commit Success Banner */}
        {commitResult && (
          <Card className="border-emerald-500/40 bg-gradient-to-br from-emerald-950/40 via-slate-900/90 to-slate-900/90">
            <CardContent className="p-6">
              <div className="flex flex-col gap-5 lg:flex-row lg:items-center lg:justify-between">
                <div className="flex items-start gap-3.5">
                  <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-emerald-500/20 text-emerald-400 ring-1 ring-emerald-500/35">
                    <CheckCircle2 className="h-6 w-6" />
                  </div>
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-base font-bold text-white">
                        Statement Imported Successfully
                      </h2>
                      <Badge variant="emerald">{commitResult.account_name}</Badge>
                      <Badge variant="slate" className="font-mono text-[10px]">
                        {formatPresetBadgeLabel(commitResult.preset_used)}
                      </Badge>
                    </div>
                    <p className="mt-1.5 text-sm text-emerald-100/90">
                      {(commitResult.holdings_imported ?? 0) > 0 && (
                        <>
                          Imported{" "}
                          <strong className="font-mono text-emerald-300">
                            {commitResult.holdings_imported}
                          </strong>{" "}
                          holding
                          {commitResult.holdings_imported === 1 ? "" : "s"} (
                          <strong className="font-mono text-white">
                            {formatCurrency(
                              commitResult.total_holdings_value ?? "0",
                              { currency: committedCurrency }
                            )}
                          </strong>
                          ) ·{" "}
                        </>
                      )}
                      Imported{" "}
                      <strong className="font-mono text-white">
                        {commitResult.rows_imported}
                      </strong>{" "}
                      transaction
                      {commitResult.rows_imported === 1 ? "" : "s"} · Skipped{" "}
                      <strong className="font-mono text-amber-300">
                        {commitResult.duplicates_skipped}
                      </strong>{" "}
                      duplicates · Paired{" "}
                      <strong className="font-mono text-sky-300">
                        {commitResult.transfers_paired}
                      </strong>{" "}
                      transfers · Categorized{" "}
                      <strong className="font-mono text-emerald-300">
                        {commitResult.transactions_categorized}
                      </strong>{" "}
                      items
                      {commitResult.invalid_rows_skipped > 0 && (
                        <span className="text-slate-400">
                          {" "}
                          ({commitResult.invalid_rows_skipped} blank/incomplete
                          rows skipped)
                        </span>
                      )}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2.5">
                  {(commitResult.holdings_imported ?? 0) > 0 && (
                    <Link
                      href="/investments"
                      className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 text-xs font-semibold text-slate-950 transition-colors hover:bg-emerald-400"
                    >
                      <TrendingUp className="h-3.5 w-3.5" />
                      <span>View Investments</span>
                      <ArrowRight className="h-3.5 w-3.5" />
                    </Link>
                  )}
                  <Link
                    href={`/transactions?account_id=${encodeURIComponent(
                      commitResult.account_id
                    )}&currency=${encodeURIComponent(committedCurrency)}`}
                    className={cn(
                      "inline-flex h-9 items-center gap-1.5 rounded-lg px-3.5 text-xs font-semibold transition-colors",
                      (commitResult.holdings_imported ?? 0) > 0
                        ? "border border-slate-700/80 bg-slate-800/90 text-slate-100 hover:bg-slate-700"
                        : "bg-emerald-500 text-slate-950 hover:bg-emerald-400"
                    )}
                  >
                    <span>View Transactions</span>
                    <ArrowRight className="h-3.5 w-3.5" />
                  </Link>
                  <Link
                    href={`/ledgers/${encodeURIComponent(committedCurrency)}`}
                    className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-800/90 px-3.5 text-xs font-semibold text-slate-100 transition-colors hover:bg-slate-700"
                  >
                    <span>
                      View {getCurrencyMeta(committedCurrency).flag}{" "}
                      {committedCurrency} Ledger
                    </span>
                  </Link>
                  <button
                    type="button"
                    onClick={() =>
                      openCompanion({
                        prompt: `Analyze the ${commitResult.rows_imported} transactions I just imported into ${commitResult.account_name} via CSV. Highlight top categories, notable merchants, and any transfers paired.`,
                      })
                    }
                    className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3.5 text-xs font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/25 hover:text-white"
                  >
                    <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
                    <span>Ask AI to analyze this import</span>
                  </button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={handleClearFile}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    <span>Import Another</span>
                  </Button>
                </div>
              </div>
            </CardContent>
          </Card>
        )}

        {/* STEP 1: Choose Your Bank + AI Export Walkthrough */}
        <Card>
          <CardHeader>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <div className="flex items-center gap-2">
                  <span className="flex h-6 w-6 items-center justify-center rounded-lg bg-emerald-500/15 font-mono text-xs font-bold text-emerald-400 ring-1 ring-emerald-500/30">
                    1
                  </span>
                  <CardTitle>Choose Your Bank &amp; Export Walkthrough</CardTitle>
                </div>
                <CardDescription className="mt-1">
                  Pick your financial institution for tailored column mapping and
                  step-by-step CSV export instructions.
                </CardDescription>
              </div>

              {selectedPreset && (
                <button
                  type="button"
                  onClick={() =>
                    openCompanion({
                      prompt: `Walk me through exporting a CSV statement from ${selectedPreset.name} step by step`,
                    })
                  }
                  className="inline-flex h-9 shrink-0 items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3.5 text-xs font-semibold text-emerald-200 transition-colors hover:border-emerald-400/60 hover:bg-emerald-500/25 hover:text-white"
                >
                  <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
                  <span>Walk me through exporting with AI</span>
                </button>
              )}
            </div>
          </CardHeader>

          <CardContent className="space-y-5">
            {isLoadingInitial ? (
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {Array.from({ length: 8 }).map((_, i) => (
                  <div
                    key={i}
                    className="h-20 animate-pulse rounded-xl bg-slate-800/60"
                  />
                ))}
              </div>
            ) : (
              <>
                {/* Preset Card Selector Grid */}
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  {presets.map((preset) => {
                    const isSelected = selectedPreset?.id === preset.id;
                    const vis = getPresetVisual(preset.id, preset.account_type);
                    const TypeIcon = vis.icon;
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        onClick={() => setSelectedPresetId(preset.id)}
                        className={cn(
                          "group flex items-center gap-3 rounded-xl border p-3.5 text-left transition-all",
                          isSelected
                            ? "border-emerald-500/60 bg-emerald-500/10 shadow-sm ring-1 ring-emerald-500/25"
                            : "border-slate-800/80 bg-slate-950/55 hover:border-slate-700 hover:bg-slate-900/80"
                        )}
                      >
                        <div
                          className={cn(
                            "flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border font-mono text-xs font-bold",
                            vis.accent
                          )}
                        >
                          {vis.short}
                        </div>
                        <div className="min-w-0">
                          <p
                            className={cn(
                              "truncate text-sm font-semibold",
                              isSelected ? "text-white" : "text-slate-200"
                            )}
                          >
                            {preset.name}
                          </p>
                          <p className="mt-0.5 flex items-center gap-1 truncate font-mono text-[10px] uppercase tracking-wider text-slate-400">
                            <TypeIcon className="h-3 w-3 shrink-0 opacity-75" />
                            <span className="truncate">{preset.account_type}</span>
                          </p>
                        </div>
                      </button>
                    );
                  })}
                </div>

                {/* Inline Export Steps Panel */}
                {selectedPreset && (
                  <div className="rounded-xl border border-slate-800/90 bg-slate-950/65 p-5">
                    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                      <div>
                        <p className="text-xs font-semibold uppercase tracking-wider text-emerald-400">
                          How to export from {selectedPreset.name}
                        </p>
                        {selectedPreset.notes && (
                          <p className="mt-1 text-xs text-slate-400">
                            {selectedPreset.notes}
                          </p>
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          openCompanion({
                            prompt: `Walk me through exporting a CSV statement from ${selectedPreset.name} step by step`,
                          })
                        }
                        className="inline-flex shrink-0 items-center gap-1.5 text-xs font-medium text-emerald-300 transition-colors hover:text-emerald-200"
                      >
                        <Sparkles className="h-3.5 w-3.5" />
                        <span>Need help? Ask Ledger AI</span>
                      </button>
                    </div>

                    {selectedPreset.export_steps.length > 0 && (
                      <ol className="mt-4 grid grid-cols-1 gap-2.5 md:grid-cols-2">
                        {selectedPreset.export_steps.map((stepText, idx) => (
                          <li
                            key={idx}
                            className="flex items-start gap-2.5 rounded-lg border border-slate-800/70 bg-slate-900/60 px-3 py-2.5 text-xs leading-relaxed text-slate-200"
                          >
                            <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-emerald-500/15 font-mono text-[10px] font-bold text-emerald-300">
                              {idx + 1}
                            </span>
                            <span>{stepText}</span>
                          </li>
                        ))}
                      </ol>
                    )}

                    {selectedPreset.sample_headers.length > 0 && (
                      <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t border-slate-800/70 pt-3">
                        <span className="mr-1 text-[11px] font-medium text-slate-500">
                          Expected CSV headers:
                        </span>
                        {selectedPreset.sample_headers.map((header) => (
                          <span
                            key={header}
                            className="rounded-md border border-slate-800 bg-slate-900 px-2 py-0.5 font-mono text-[10px] text-slate-300"
                          >
                            {header}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>

        {/* STEP 2: Select Target Account & Upload CSV */}
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <span className="flex h-6 w-6 items-center justify-center rounded-lg bg-emerald-500/15 font-mono text-xs font-bold text-emerald-400 ring-1 ring-emerald-500/30">
                2
              </span>
              <CardTitle>Select Target Account &amp; Upload CSV</CardTitle>
            </div>
            <CardDescription>
              Route imported transactions into an existing ledger account or
              spin up a new offline account (great for Apple Card or manual
              statements).
            </CardDescription>
          </CardHeader>

          <CardContent className="grid grid-cols-1 gap-6 lg:grid-cols-12">
            {/* Left: Target Account Configuration */}
            <div className="space-y-4 lg:col-span-6">
              <div className="grid grid-cols-2 gap-1.5 rounded-xl border border-slate-800 bg-slate-950/80 p-1">
                <button
                  type="button"
                  onClick={() => setAccountMode("existing")}
                  disabled={accounts.length === 0}
                  className={cn(
                    "flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-semibold transition-colors disabled:opacity-45",
                    accountMode === "existing"
                      ? "bg-slate-800 text-white shadow-sm"
                      : "text-slate-400 hover:text-slate-200"
                  )}
                >
                  <Building2 className="h-3.5 w-3.5 text-sky-400" />
                  <span>Existing Account ({accounts.length})</span>
                </button>
                <button
                  type="button"
                  onClick={() => setAccountMode("new")}
                  className={cn(
                    "flex items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-semibold transition-colors",
                    accountMode === "new"
                      ? "bg-slate-800 text-white shadow-sm"
                      : "text-slate-400 hover:text-slate-200"
                  )}
                >
                  <PlusCircle className="h-3.5 w-3.5 text-emerald-400" />
                  <span>Create New Offline Account</span>
                </button>
              </div>

              {accountMode === "existing" ? (
                <div className="space-y-2 rounded-xl border border-slate-800/80 bg-slate-950/50 p-4">
                  <label
                    htmlFor="csv-target-account"
                    className="block text-xs font-medium text-slate-300"
                  >
                    Destination Account
                  </label>
                  <select
                    id="csv-target-account"
                    value={selectedAccountId}
                    onChange={(e) => setSelectedAccountId(e.target.value)}
                    className="h-10 w-full rounded-lg border border-slate-700/80 bg-slate-950 px-3 text-sm text-slate-100 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                  >
                    {accounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        {acc.name}
                        {acc.mask ? ` •••• ${acc.mask}` : ""} ({acc.currency} ·{" "}
                        {acc.institution_name || acc.type})
                      </option>
                    ))}
                  </select>
                  <p className="text-[11px] text-slate-400">
                    Duplicate detection checks existing transactions in this
                    account so re-uploading overlapping monthly statements is
                    always safe.
                  </p>
                </div>
              ) : (
                <div className="space-y-3.5 rounded-xl border border-slate-800/80 bg-slate-950/50 p-4">
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <Input
                      label="Account Name"
                      placeholder="e.g., Apple Card"
                      value={newAccountName}
                      onChange={(e) => {
                        setNewAccountNameTouched(true);
                        setNewAccountName(e.target.value);
                      }}
                    />

                    <div className="space-y-1.5">
                      <label
                        htmlFor="new-account-type"
                        className="block text-xs font-medium text-slate-300"
                      >
                        Account Type
                      </label>
                      <select
                        id="new-account-type"
                        value={newAccountType}
                        onChange={(e) =>
                          setNewAccountType(e.target.value as AccountType)
                        }
                        className="h-9 w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 text-sm text-slate-100 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                      >
                        {ACCOUNT_TYPE_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <label
                        htmlFor="new-account-currency"
                        className="block text-xs font-medium text-slate-300"
                      >
                        Currency (ISO-4217)
                      </label>
                      <select
                        id="new-account-currency"
                        value={newAccountCurrencyChoice}
                        onChange={(e) =>
                          setNewAccountCurrencyChoice(e.target.value)
                        }
                        className="h-9 w-full rounded-lg border border-slate-700/80 bg-slate-950/80 px-3 text-sm text-slate-100 focus:border-emerald-500/70 focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                      >
                        {COMMON_CURRENCY_CODES.map((code) => {
                          const meta = getCurrencyMeta(code);
                          return (
                            <option key={code} value={code}>
                              {meta.flag} {code} — {meta.name}
                            </option>
                          );
                        })}
                        <option value="CUSTOM">
                          🌐 Custom 3-letter ISO code...
                        </option>
                      </select>
                    </div>

                    {newAccountCurrencyChoice === "CUSTOM" ? (
                      <Input
                        label="Custom ISO Code"
                        placeholder="e.g., SGD, HKD, MXN"
                        maxLength={3}
                        value={customAccountCurrency}
                        onChange={(e) =>
                          setCustomAccountCurrency(
                            e.target.value.replace(/[^a-zA-Z]/g, "").toUpperCase()
                          )
                        }
                        error={
                          customAccountCurrency.length > 0 &&
                          !isNewAccountCurrencyValid
                            ? "Must be 3 uppercase letters (ISO-4217)"
                            : undefined
                        }
                      />
                    ) : (
                      <Input
                        label="Subtype (Optional)"
                        placeholder="credit card"
                        value={newAccountSubtype}
                        onChange={(e) => setNewAccountSubtype(e.target.value)}
                      />
                    )}
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    {newAccountCurrencyChoice === "CUSTOM" && (
                      <Input
                        label="Subtype (Optional)"
                        placeholder="credit card"
                        value={newAccountSubtype}
                        onChange={(e) => setNewAccountSubtype(e.target.value)}
                      />
                    )}
                    <Input
                      label="Last 4 Digits"
                      placeholder="1234"
                      maxLength={4}
                      value={newAccountMask}
                      onChange={(e) =>
                        setNewAccountMask(e.target.value.replace(/\D/g, ""))
                      }
                    />
                    <Input
                      label={`Current Balance (${
                        isNewAccountCurrencyValid
                          ? resolvedNewAccountCurrency
                          : activeCurrency
                      })`}
                      placeholder="Auto-calculated if blank"
                      inputMode="decimal"
                      value={newAccountBalance}
                      onChange={(e) => setNewAccountBalance(e.target.value)}
                    />
                  </div>
                </div>
              )}
            </div>

            {/* Right: CSV Dropzone + Sign Override */}
            <div className="flex flex-col justify-between space-y-3 lg:col-span-6">
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragging(true);
                }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={handleDrop}
                onClick={() => fileInputRef.current?.click()}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    fileInputRef.current?.click();
                  }
                }}
                className={cn(
                  "flex min-h-[168px] cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-6 text-center transition-all",
                  isDragging
                    ? "border-emerald-400 bg-emerald-500/10"
                    : fileName
                    ? "border-emerald-500/45 bg-emerald-500/5 hover:border-emerald-400/70"
                    : "border-slate-700/80 bg-slate-950/55 hover:border-emerald-500/45 hover:bg-slate-900/70"
                )}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".csv,text/csv"
                  onChange={handleFileInputChange}
                  className="hidden"
                />

                {fileName ? (
                  <div className="flex flex-col items-center">
                    <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-emerald-500/15 text-emerald-400">
                      <FileSpreadsheet className="h-5 w-5" />
                    </div>
                    <p className="mt-2.5 text-sm font-semibold text-white">
                      {fileName}
                    </p>
                    <p className="mt-0.5 font-mono text-xs text-slate-400">
                      {(fileSize / 1024).toFixed(1)} KB · Click or drop to
                      replace
                    </p>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleClearFile();
                      }}
                      className="mt-2.5 inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:border-rose-500/40 hover:text-rose-300"
                    >
                      <X className="h-3 w-3" />
                      <span>Remove file</span>
                    </button>
                  </div>
                ) : (
                  <div className="flex flex-col items-center">
                    <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-slate-800/90 text-emerald-400">
                      <Upload className="h-5 w-5" />
                    </div>
                    <p className="mt-3 text-sm font-semibold text-slate-100">
                      Drop your .csv statement here, or click to browse
                    </p>
                    <p className="mt-1 text-xs text-slate-400">
                      Parsed locally &amp; previewed instantly before anything
                      is saved to your ledger.
                    </p>
                  </div>
                )}
              </div>

              {/* Invert +/- Signs Override */}
              <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-slate-800/80 bg-slate-950/55 px-3.5 py-2.5 text-xs transition-colors hover:border-slate-700">
                <input
                  type="checkbox"
                  checked={effectiveInvertSigns}
                  onChange={(e) => setInvertSignsOverride(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-slate-600 bg-slate-900 text-emerald-500 focus:ring-emerald-500/40"
                />
                <div>
                  <span className="font-medium text-slate-200">
                    Invert +/- signs
                  </span>
                  <p className="mt-0.5 text-[11px] text-slate-400">
                    Enable if inflows and outflows look flipped in the live
                    preview below.
                  </p>
                </div>
              </label>
            </div>
          </CardContent>
        </Card>

        {/* STEP 3: Live Preview & Import */}
        <Card>
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <span className="flex h-6 w-6 items-center justify-center rounded-lg bg-emerald-500/15 font-mono text-xs font-bold text-emerald-400 ring-1 ring-emerald-500/30">
                  3
                </span>
                <CardTitle>Live Preview &amp; Import</CardTitle>
                {preview && (
                  <Badge variant="sky" className="font-mono text-[10px]">
                    Detected:{" "}
                    {presets.find((p) => p.id === preview.detected_preset)?.name ??
                      formatPresetBadgeLabel(preview.detected_preset)}
                  </Badge>
                )}
                {preview?.date_range.min_date && preview?.date_range.max_date && (
                  <Badge variant="slate" className="font-mono text-[10px]">
                    <CalendarRange className="h-3 w-3" />
                    {formatDate(preview.date_range.min_date, "short")} –{" "}
                    {formatDate(preview.date_range.max_date, "medium")}
                  </Badge>
                )}
              </div>
              <CardDescription className="mt-1">
                Verify parsed dates, merchant names, signs, and duplicate
                detection before committing to your ledger.
              </CardDescription>
            </div>

            <Button
              variant="primary"
              size="md"
              disabled={!canCommit}
              isLoading={isCommitting}
              onClick={() => void handleCommitImport()}
            >
              {!isCommitting && <Sparkles className="h-4 w-4" />}
              <span>Import &amp; Auto-Categorize</span>
            </Button>
          </CardHeader>

          <CardContent className="space-y-5">
            {previewError && (
              <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
                <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
                <span>{previewError}</span>
              </div>
            )}

            {commitError && (
              <div className="flex items-center gap-2.5 rounded-xl border border-rose-500/35 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
                <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
                <span>{commitError}</span>
              </div>
            )}

            {isPreviewing ? (
              <div className="flex h-48 flex-col items-center justify-center gap-2.5 rounded-xl border border-slate-800/80 bg-slate-950/50 text-xs text-slate-400">
                <Loader2 className="h-6 w-6 animate-spin text-emerald-400" />
                <span>Parsing CSV &amp; checking for duplicate rows...</span>
              </div>
            ) : !preview ? (
              <div className="flex h-44 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 px-6 text-center">
                <FileSpreadsheet className="h-7 w-7 text-slate-600" />
                <p className="mt-2.5 text-sm font-medium text-slate-300">
                  Upload a CSV statement in Step 2 to generate a live preview
                </p>
                <p className="mt-1 max-w-md text-xs text-slate-500">
                  We will show detected format, inflows/outflows, duplicates,
                  and the first 20 transactions before saving anything.
                </p>
              </div>
            ) : (
              <>
                {/* Preview Warnings */}
                {preview.warnings.length > 0 && (
                  <div className="space-y-1.5 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-3 text-xs text-amber-200">
                    <div className="flex items-center gap-2 font-semibold text-amber-300">
                      <AlertTriangle className="h-4 w-4 shrink-0" />
                      <span>Parser Warnings</span>
                    </div>
                    <ul className="list-disc space-y-1 pl-6 text-amber-100/90">
                      {preview.warnings.map((w, idx) => (
                        <li key={idx}>{w}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Preview Summary Stats */}
                <div className="grid grid-cols-1 gap-3.5 sm:grid-cols-2 xl:grid-cols-4">
                  <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-4">
                    <p className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                      Ready to Import
                    </p>
                    <p className="mt-1.5 font-mono text-2xl font-bold tabular-nums text-white">
                      {preview.valid_rows}
                      <span className="ml-1.5 text-xs font-normal text-slate-400">
                        / {preview.total_rows} rows
                      </span>
                    </p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      {preview.skipped_rows > 0
                        ? `${preview.skipped_rows} invalid/blank rows ignored`
                        : "All non-duplicate rows parsed cleanly"}
                    </p>
                  </div>

                  {/* Duplicates Highlighted Amber */}
                  <div
                    className={cn(
                      "rounded-xl border p-4",
                      preview.duplicate_rows > 0
                        ? "border-amber-500/40 bg-amber-500/10"
                        : "border-slate-800/80 bg-slate-950/60"
                    )}
                  >
                    <div className="flex items-center justify-between">
                      <p
                        className={cn(
                          "text-[11px] font-medium uppercase tracking-wider",
                          preview.duplicate_rows > 0
                            ? "text-amber-300"
                            : "text-slate-400"
                        )}
                      >
                        Duplicates Detected
                      </p>
                      <ShieldCheck
                        className={cn(
                          "h-4 w-4",
                          preview.duplicate_rows > 0
                            ? "text-amber-400"
                            : "text-emerald-400"
                        )}
                      />
                    </div>
                    <p
                      className={cn(
                        "mt-1.5 font-mono text-2xl font-bold tabular-nums",
                        preview.duplicate_rows > 0
                          ? "text-amber-300"
                          : "text-slate-200"
                      )}
                    >
                      {preview.duplicate_rows}
                    </p>
                    <p
                      className={cn(
                        "mt-1 text-[11px]",
                        preview.duplicate_rows > 0
                          ? "text-amber-200/85"
                          : "text-slate-500"
                      )}
                    >
                      {preview.duplicate_rows > 0
                        ? "Re-uploads are safe — duplicates auto-skipped"
                        : "Zero overlapping transactions found"}
                    </p>
                  </div>

                  <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-4">
                    <div className="flex items-center justify-between">
                      <p className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                        Total Inflows
                      </p>
                      <ArrowDownLeft className="h-4 w-4 text-emerald-400" />
                    </div>
                    <p className="mt-1.5 font-mono text-2xl font-bold tabular-nums text-emerald-400">
                      {formatCurrency(preview.total_inflows, { currency })}
                    </p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      Deposits, refunds &amp; credits
                    </p>
                  </div>

                  <div className="rounded-xl border border-slate-800/80 bg-slate-950/60 p-4">
                    <div className="flex items-center justify-between">
                      <p className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                        Total Outflows
                      </p>
                      <ArrowUpRight className="h-4 w-4 text-rose-400" />
                    </div>
                    <p className="mt-1.5 font-mono text-2xl font-bold tabular-nums text-rose-400">
                      {formatCurrency(Math.abs(toNumber(preview.total_outflows)), {
                        currency,
                      })}
                    </p>
                    <p className="mt-1 text-[11px] text-slate-500">
                      Purchases, bills &amp; withdrawals
                    </p>
                  </div>
                </div>

                {/* Holdings Snapshot Preview Table (Vanguard 401k/Retail, Fidelity Positions) */}
                {previewHoldings.length > 0 && (
                  <div className="overflow-hidden rounded-xl border border-emerald-500/35 bg-emerald-500/[0.04]">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-emerald-500/20 bg-emerald-950/35 px-4 py-2.5 text-xs">
                      <div className="flex items-center gap-2">
                        <TrendingUp className="h-4 w-4 text-emerald-400" />
                        <span className="font-semibold text-emerald-200">
                          Holdings Snapshot Detected ({previewHoldings.length}{" "}
                          position{previewHoldings.length === 1 ? "" : "s"})
                        </span>
                        {preview.suggested_account_subtype && (
                          <Badge variant="emerald" className="uppercase">
                            {preview.suggested_account_subtype}
                          </Badge>
                        )}
                      </div>
                      <span className="font-mono font-semibold text-emerald-300 tabular-nums">
                        Total:{" "}
                        {formatCurrency(preview.total_holdings_value ?? "0", {
                          currency,
                        })}
                      </span>
                    </div>
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[600px] border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-b border-slate-800/70 bg-slate-950/40 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            <th className="py-2.5 pl-4 pr-3">Fund / Security</th>
                            <th className="px-3 py-2.5">Plan / Account</th>
                            <th className="px-3 py-2.5 text-right">Shares</th>
                            <th className="px-3 py-2.5 text-right">Price</th>
                            <th className="py-2.5 pl-3 pr-4 text-right">
                              Market Value
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-800/60">
                          {previewHoldings.map((h, idx) => (
                            <tr
                              key={`${h.security_name}-${idx}`}
                              className="hover:bg-slate-800/35"
                            >
                              <td className="py-2.5 pl-4 pr-3">
                                <p className="font-medium text-slate-100">
                                  {h.security_name}
                                </p>
                                <p className="font-mono text-[10px] text-slate-400">
                                  {h.ticker_symbol ? `${h.ticker_symbol} · ` : ""}
                                  {h.asset_class}
                                </p>
                              </td>
                              <td className="px-3 py-2.5 text-slate-300">
                                {h.plan_name || h.account_number || "—"}
                              </td>
                              <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums text-slate-200">
                                {h.shares}
                              </td>
                              <td className="whitespace-nowrap px-3 py-2.5 text-right font-mono tabular-nums text-slate-300">
                                {formatCurrency(h.price, { currency })}
                              </td>
                              <td className="whitespace-nowrap py-2.5 pl-3 pr-4 text-right font-mono font-semibold tabular-nums text-emerald-300">
                                {formatCurrency(h.total_value, { currency })}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {/* First 20 Sample Rows Preview Table */}
                {previewRows.length > 0 ? (
                  <div className="overflow-hidden rounded-xl border border-slate-800/80">
                    <div className="flex items-center justify-between border-b border-slate-800/80 bg-slate-950/75 px-4 py-2.5 text-xs">
                      <span className="font-semibold text-slate-200">
                        Previewing first {previewRows.length} parsed row
                        {previewRows.length === 1 ? "" : "s"}
                      </span>
                      <span className="text-[11px] text-slate-400">
                        Positive = Inflow · Negative = Outflow
                      </span>
                    </div>
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[640px] border-collapse text-left text-xs">
                        <thead>
                          <tr className="border-b border-slate-800/80 bg-slate-950/40 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                            <th className="py-2.5 pl-4 pr-3">Posted Date</th>
                            <th className="px-3 py-2.5">
                              Merchant / Description
                            </th>
                            <th className="px-3 py-2.5 text-right">Amount</th>
                            <th className="py-2.5 pl-3 pr-4 text-right">
                              Status
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-800/60">
                          {previewRows.map((row, idx) => {
                            const amt = toNumber(row.amount);
                            const isInflow = amt > 0;
                            return (
                              <tr
                                key={`${row.posted_date}-${idx}`}
                                className={cn(
                                  "transition-colors",
                                  row.is_duplicate
                                    ? "bg-amber-500/5 text-slate-400"
                                    : "hover:bg-slate-800/35"
                                )}
                              >
                                <td className="whitespace-nowrap py-2.5 pl-4 pr-3 font-mono tabular-nums text-slate-300">
                                  {formatDate(row.posted_date, "medium")}
                                </td>
                                <td className="max-w-[360px] px-3 py-2.5">
                                  <p className="truncate font-medium text-slate-100">
                                    {row.merchant_name || row.raw_description}
                                  </p>
                                  {row.merchant_name &&
                                    row.raw_description &&
                                    row.merchant_name !== row.raw_description && (
                                      <p className="truncate text-[11px] text-slate-500">
                                        {row.raw_description}
                                      </p>
                                    )}
                                </td>
                                <td
                                  className={cn(
                                    "whitespace-nowrap px-3 py-2.5 text-right font-mono font-semibold tabular-nums",
                                    row.is_duplicate
                                      ? "text-slate-500 line-through"
                                      : isInflow
                                      ? "text-emerald-400"
                                      : "text-rose-400"
                                  )}
                                >
                                  {formatCurrency(amt, {
                                    currency,
                                    showSign: true,
                                  })}
                                </td>
                                <td className="whitespace-nowrap py-2.5 pl-3 pr-4 text-right">
                                  {row.is_duplicate ? (
                                    <Badge variant="amber">Duplicate</Badge>
                                  ) : (
                                    <Badge variant="emerald">New</Badge>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : previewHoldings.length > 0 ? (
                  <div className="rounded-xl border border-slate-800/80 bg-slate-950/50 px-4 py-3 text-xs text-slate-300">
                    No posted transactions were found in this CSV export —
                    clicking{" "}
                    <strong className="text-white">
                      Import &amp; Auto-Categorize
                    </strong>{" "}
                    will import the holdings snapshot above and update your
                    account balance and{" "}
                    <span className="font-mono text-emerald-300">
                      /investments
                    </span>{" "}
                    portfolio.
                  </div>
                ) : null}
              </>
            )}
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}

export default function ImportsPage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex min-h-screen flex-col items-center justify-center bg-slate-950 text-slate-300">
          <div className="flex items-center gap-3 rounded-2xl border border-slate-800/80 bg-slate-900/70 px-6 py-4 shadow-card">
            <Loader2 className="h-5 w-5 animate-spin text-emerald-400" />
            <span className="text-sm font-medium">
              Loading CSV Statement Importer...
            </span>
          </div>
        </div>
      }
    >
      <ImportsPageInner />
    </React.Suspense>
  );
}
