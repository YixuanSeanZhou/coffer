"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { Cell, Pie, PieChart, ResponsiveContainer, Tooltip } from "recharts";
import { ArrowUpRight, BarChart3, PieChart as PieChartIcon } from "lucide-react";
import { formatCurrency, formatPercent, toNumber } from "@/lib/format";
import type { CategoryBreakdownItem } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";

const FALLBACK_COLORS = [
  "#10b981",
  "#38bdf8",
  "#8b5cf6",
  "#f59e0b",
  "#f43f5e",
  "#14b8a6",
  "#ec4899",
  "#6366f1",
];

interface PieDatum {
  category_id: string | null;
  name: string;
  group_type: string;
  color: string;
  amount: number;
  percent: number;
  tx_count: number;
}

interface DonutTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: PieDatum }>;
  currency: string;
}

function DonutTooltip({ active, payload, currency }: DonutTooltipProps) {
  if (!active || !payload?.length) return null;
  const item = payload[0].payload;
  return (
    <div className="rounded-xl border border-slate-700/90 bg-slate-950/95 px-3 py-2 text-xs shadow-xl">
      <div className="flex items-center gap-2">
        <span
          className="h-2.5 w-2.5 rounded-full"
          style={{ backgroundColor: item.color }}
        />
        <span className="font-semibold text-slate-100">{item.name}</span>
      </div>
      <p className="mt-1 font-mono font-bold tabular-nums text-white">
        {formatCurrency(item.amount, { currency })}
        <span className="ml-2 font-normal text-slate-400">
          ({formatPercent(item.percent, { decimals: 1 })})
        </span>
      </p>
      <p className="mt-0.5 text-[11px] text-slate-400">
        {item.tx_count} {item.tx_count === 1 ? "transaction" : "transactions"} · Click to drill down
      </p>
    </div>
  );
}

export interface CategoryBreakdownChartProps {
  categories: CategoryBreakdownItem[];
  startDate: string;
  endDate: string;
  currency?: string;
}

export function CategoryBreakdownChart({
  categories,
  startDate,
  endDate,
  currency = "USD",
}: CategoryBreakdownChartProps) {
  const router = useRouter();
  const [viewMode, setViewMode] = React.useState<"bars" | "donut">("bars");

  const items = React.useMemo<PieDatum[]>(
    () =>
      categories
        .map((cat, idx) => ({
          category_id: cat.category_id,
          name: cat.name,
          group_type: cat.group_type,
          color: cat.color || FALLBACK_COLORS[idx % FALLBACK_COLORS.length],
          amount: Math.abs(toNumber(cat.amount)),
          percent: toNumber(cat.percent),
          tx_count: cat.tx_count,
        }))
        .sort((a, b) => b.amount - a.amount),
    [categories]
  );

  const navigateToCategory = (categoryId: string | null) => {
    const params = new URLSearchParams();
    if (categoryId) params.set("category_id", categoryId);
    if (startDate) params.set("start_date", startDate);
    if (endDate) params.set("end_date", endDate);
    if (currency) params.set("currency", currency);
    router.push(`/transactions?${params.toString()}`);
  };

  if (items.length === 0) {
    return (
      <div className="flex h-[300px] items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 text-xs text-slate-500">
        No categorized expenses recorded in this period.
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* View switcher */}
      <div className="flex items-center justify-between">
        <p className="text-xs text-slate-400">
          Click any category to filter transactions
        </p>
        <div className="inline-flex rounded-lg border border-slate-800 bg-slate-950/70 p-0.5">
          <button
            type="button"
            onClick={() => setViewMode("bars")}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors",
              viewMode === "bars"
                ? "bg-slate-800 text-slate-100"
                : "text-slate-400 hover:text-slate-200"
            )}
          >
            <BarChart3 className="h-3.5 w-3.5" />
            Bars
          </button>
          <button
            type="button"
            onClick={() => setViewMode("donut")}
            className={cn(
              "inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition-colors",
              viewMode === "donut"
                ? "bg-slate-800 text-slate-100"
                : "text-slate-400 hover:text-slate-200"
            )}
          >
            <PieChartIcon className="h-3.5 w-3.5" />
            Donut
          </button>
        </div>
      </div>

      {viewMode === "donut" && (
        <div className="h-[220px] w-full">
          <ResponsiveContainer width="100%" height="100%">
            <PieChart>
              <Pie
                data={items}
                dataKey="amount"
                nameKey="name"
                cx="50%"
                cy="50%"
                innerRadius={58}
                outerRadius={92}
                paddingAngle={2}
                onClick={(_data, index) => {
                  const item = items[index];
                  if (item) navigateToCategory(item.category_id);
                }}
                className="cursor-pointer outline-none"
              >
                {items.map((entry, idx) => (
                  <Cell
                    key={`${entry.name}-${idx}`}
                    fill={entry.color}
                    stroke="#0f172a"
                    strokeWidth={2}
                  />
                ))}
              </Pie>
              <Tooltip content={<DonutTooltip currency={currency} />} />
            </PieChart>
          </ResponsiveContainer>
        </div>
      )}

      {/* Interactive Category List */}
      <div className="max-h-[280px] space-y-2 overflow-y-auto pr-1">
        {items.slice(0, 10).map((cat, idx) => (
          <button
            key={`${cat.category_id ?? cat.name}-${idx}`}
            type="button"
            onClick={() => navigateToCategory(cat.category_id)}
            className="group block w-full rounded-xl border border-slate-800/70 bg-slate-950/50 px-3 py-2.5 text-left transition-all hover:border-slate-700 hover:bg-slate-900"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2">
                <span
                  className="h-2.5 w-2.5 shrink-0 rounded-full"
                  style={{ backgroundColor: cat.color }}
                />
                <span className="truncate text-xs font-semibold text-slate-100 group-hover:text-white">
                  {cat.name}
                </span>
                <Badge
                  variant={cat.group_type === "FIXED" ? "sky" : "violet"}
                  className="px-1.5 py-0 text-[10px]"
                >
                  {cat.group_type}
                </Badge>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <span className="font-mono text-xs font-semibold tabular-nums text-slate-100">
                  {formatCurrency(cat.amount, { currency })}
                </span>
                <ArrowUpRight className="h-3.5 w-3.5 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-emerald-400" />
              </div>
            </div>

            {viewMode === "bars" && (
              <div className="mt-2 flex items-center gap-3">
                <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-800">
                  <div
                    className="h-full rounded-full transition-all duration-300"
                    style={{
                      width: `${Math.min(100, Math.max(2, cat.percent))}%`,
                      backgroundColor: cat.color,
                    }}
                  />
                </div>
                <span className="w-16 text-right font-mono text-[11px] tabular-nums text-slate-400">
                  {formatPercent(cat.percent, { decimals: 1 })} · {cat.tx_count}
                </span>
              </div>
            )}
          </button>
        ))}
      </div>
    </div>
  );
}
