"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { normalizeCurrencyCode } from "@/components/CurrencyProvider";
import { CashFlowDashboard } from "@/components/dashboard/CashFlowDashboard";

export default function CurrencyLedgerPage() {
  const params = useParams<{ currency?: string | string[] }>();
  const rawParam = Array.isArray(params?.currency)
    ? params.currency[0]
    : params?.currency;

  const currencyCode = React.useMemo(() => {
    if (!rawParam) return "USD";
    let decoded = rawParam;
    try {
      decoded = decodeURIComponent(rawParam);
    } catch {
      // keep raw param
    }
    return normalizeCurrencyCode(decoded, "USD");
  }, [rawParam]);

  return <CashFlowDashboard currencyOverride={currencyCode} />;
}
