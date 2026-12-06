"use client";

import * as React from "react";
import {
  Bar,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  formatCurrency,
  formatPercent,
  formatPeriodLabel,
  toNumber,
} from "@/lib/format";
import type { CashFlowTrendPoint } from "@/lib/types";

interface ChartDatum {
  period: string;
  label: string;
  inflows: number;
  outflows: number;
  net: number;
  savings_rate: number;
}

interface CustomTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: ChartDatum }>;
  currency: string;
}

function TrendTooltip({ active, payload, currency }: CustomTooltipProps) {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;

  return (
    <div className="rounded-xl border border-slate-700/90 bg-slate-950/95 p-3.5 text-xs shadow-2xl backdrop-blur-md">
      <p className="mb-2 font-semibold text-slate-100">{d.label}</p>
      <div className="space-y-1.5 font-mono tabular-nums">
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-400">
            <span className="h-2 w-2 rounded-full bg-emerald-400" />
            Inflows
          </span>
          <span className="font-semibold text-emerald-400">
            {formatCurrency(d.inflows, { currency })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-400">
            <span className="h-2 w-2 rounded-full bg-rose-400" />
            Outflows
          </span>
          <span className="font-semibold text-rose-400">
            {formatCurrency(d.outflows, { currency })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-6 border-t border-slate-800 pt-1.5">
          <span className="font-sans text-slate-300">Net Cash Flow</span>
          <span
            className={
              d.net >= 0
                ? "font-semibold text-emerald-300"
                : "font-semibold text-rose-300"
            }
          >
            {formatCurrency(d.net, { currency, showSign: true })}
          </span>
        </div>
        <div className="flex items-center justify-between gap-6">
          <span className="flex items-center gap-1.5 font-sans text-slate-400">
            <span className="h-2 w-2 rounded-full bg-sky-400" />
            Savings Rate
          </span>
          <span className="font-semibold text-sky-300">
            {formatPercent(d.savings_rate, { decimals: 1 })}
          </span>
        </div>
      </div>
    </div>
  );
}

export interface CashFlowTrendChartProps {
  trend: CashFlowTrendPoint[];
  currency?: string;
}

export function CashFlowTrendChart({
  trend,
  currency = "USD",
}: CashFlowTrendChartProps) {
  const chartData = React.useMemo<ChartDatum[]>(
    () =>
      trend.map((pt) => ({
        period: pt.period,
        label: formatPeriodLabel(pt.period),
        inflows: Math.abs(toNumber(pt.inflows)),
        outflows: Math.abs(toNumber(pt.outflows)),
        net: toNumber(pt.net),
        savings_rate: toNumber(pt.savings_rate),
      })),
    [trend]
  );

  if (chartData.length === 0) {
    return (
      <div className="flex h-[300px] items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 text-xs text-slate-500">
        No trend history available for the selected range.
      </div>
    );
  }

  return (
    <div className="h-[320px] w-full">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          data={chartData}
          margin={{ top: 10, right: 8, left: 0, bottom: 4 }}
          barGap={4}
        >
          <CartesianGrid
            strokeDasharray="3 3"
            stroke="#1e293b"
            vertical={false}
          />
          <XAxis
            dataKey="label"
            stroke="#64748b"
            fontSize={11}
            tickLine={false}
            axisLine={false}
          />
          <YAxis
            yAxisId="money"
            stroke="#64748b"
            fontSize={11}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v: number) =>
              formatCurrency(v, { currency, compact: true, decimals: 0 })
            }
          />
          <YAxis
            yAxisId="rate"
            orientation="right"
            stroke="#38bdf8"
            fontSize={11}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v: number) => `${v}%`}
            domain={["auto", "auto"]}
          />
          <Tooltip
            content={<TrendTooltip currency={currency} />}
            cursor={{ fill: "rgba(148, 163, 184, 0.08)" }}
          />
          <Legend
            wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }}
            iconType="circle"
          />
          <Bar
            yAxisId="money"
            dataKey="inflows"
            name="Inflows"
            fill="#10b981"
            radius={[6, 6, 0, 0]}
            maxBarSize={32}
          />
          <Bar
            yAxisId="money"
            dataKey="outflows"
            name="Outflows"
            fill="#f43f5e"
            radius={[6, 6, 0, 0]}
            maxBarSize={32}
          />
          <Line
            yAxisId="rate"
            type="monotone"
            dataKey="savings_rate"
            name="Savings Rate (%)"
            stroke="#38bdf8"
            strokeWidth={2.5}
            dot={{ r: 3.5, fill: "#0f172a", stroke: "#38bdf8", strokeWidth: 2 }}
            activeDot={{ r: 5, fill: "#38bdf8" }}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
