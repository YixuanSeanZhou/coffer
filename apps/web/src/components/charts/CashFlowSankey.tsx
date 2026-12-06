"use client";

import * as React from "react";
import {
  sankey as d3Sankey,
  sankeyLeft,
  sankeyLinkHorizontal,
  type SankeyGraph,
  type SankeyLink,
  type SankeyNode,
} from "d3-sankey";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { formatCurrency, formatPercent } from "@/lib/format";
import type { CashFlowSankeyData, SankeyNodeData } from "@/lib/types";

type NodeExtra = SankeyNodeData & {
  [key: string]: unknown;
};

type LinkExtra = {
  [key: string]: unknown;
};

type LayoutNode = SankeyNode<NodeExtra, LinkExtra>;
type LayoutLink = SankeyLink<NodeExtra, LinkExtra>;

interface TooltipState {
  x: number;
  y: number;
  title: string;
  subtitle?: string;
  amount: number;
  percentOfInflows: number | null;
  accentColor: string;
}

export interface CashFlowSankeyProps {
  data: CashFlowSankeyData;
  totalInflows: number;
  currency?: string;
  selectedNodeId?: string | null;
  onSelectNode?: (node: SankeyNodeData) => void;
  /** Width in px of an overlapping right-side drawer; unlocks exact horizontal scroll range when > 0. */
  rightOverlayWidth?: number;
}

export function CashFlowSankey({
  data,
  totalInflows,
  currency = "USD",
  selectedNodeId = null,
  onSelectNode,
  rightOverlayWidth = 0,
}: CashFlowSankeyProps) {
  const containerRef = React.useRef<HTMLDivElement>(null);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = React.useState({ width: 920, height: 390 });
  const [drawerOverlapPx, setDrawerOverlapPx] = React.useState(0);
  const [hoveredNodeId, setHoveredNodeId] = React.useState<string | null>(null);
  const [hoveredLinkIdx, setHoveredLinkIdx] = React.useState<number | null>(null);
  const [tooltip, setTooltip] = React.useState<TooltipState | null>(null);

  React.useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const updateSize = () => {
      const nextWidth = Math.max(320, Math.floor(el.clientWidth));
      const nextHeight = nextWidth < 640 ? 340 : 410;
      setDimensions((prev) =>
        prev.width === nextWidth && prev.height === nextHeight
          ? prev
          : { width: nextWidth, height: nextHeight }
      );
    };

    updateSize();
    const observer = new ResizeObserver(updateSize);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // Measure exact overlap between this Sankey card's right edge and the open right-side drawer
  React.useEffect(() => {
    const computeOverlap = () => {
      if (rightOverlayWidth <= 0 || !containerRef.current) {
        setDrawerOverlapPx(0);
        return;
      }
      const rect = containerRef.current.getBoundingClientRect();
      const drawerLeftEdge = window.innerWidth - rightOverlayWidth;
      const rawOverlap = Math.ceil(rect.right - drawerLeftEdge + 24);
      const clamped = Math.max(0, Math.min(rawOverlap, rightOverlayWidth + 24));
      setDrawerOverlapPx(clamped);
    };

    computeOverlap();
    window.addEventListener("resize", computeOverlap);
    return () => window.removeEventListener("resize", computeOverlap);
  }, [rightOverlayWidth, dimensions.width]);

  // Reset scroll smoothly when drawer closes
  React.useEffect(() => {
    if (drawerOverlapPx === 0 && scrollRef.current) {
      scrollRef.current.scrollTo({ left: 0, behavior: "smooth" });
    }
  }, [drawerOverlapPx]);

  const layout = React.useMemo<SankeyGraph<NodeExtra, LinkExtra> | null>(() => {
    if (!data?.nodes?.length || !data?.links?.length) return null;

    const validLinks = data.links
      .filter(
        (l) =>
          typeof l.value === "number" &&
          l.value > 0 &&
          l.source >= 0 &&
          l.source < data.nodes.length &&
          l.target >= 0 &&
          l.target < data.nodes.length &&
          l.source !== l.target
      )
      .map((l) => ({
        source: l.source,
        target: l.target,
        value: l.value,
      }));

    if (validLinks.length === 0) return null;

    const padX = dimensions.width < 640 ? 12 : 20;
    const padY = 18;

    try {
      const generator = d3Sankey<NodeExtra, LinkExtra>()
        .nodeWidth(14)
        .nodePadding(18)
        .nodeAlign(sankeyLeft)
        .extent([
          [padX, padY],
          [dimensions.width - padX, dimensions.height - padY],
        ]);

      const nodesCopy: NodeExtra[] = data.nodes.map((n) => ({ ...n }));
      return generator({
        nodes: nodesCopy,
        links: validLinks,
      });
    } catch {
      return null;
    }
  }, [data, dimensions.width, dimensions.height]);

  const linkPathGenerator = React.useMemo(
    () => sankeyLinkHorizontal<NodeExtra, LinkExtra>(),
    []
  );

  // Auto-pan horizontally when a selected node would be covered by the right-side drawer
  React.useEffect(() => {
    if (!selectedNodeId || drawerOverlapPx <= 0 || !layout || !scrollRef.current) {
      return;
    }
    const selNode = layout.nodes.find((n) => n.id === selectedNodeId);
    if (!selNode) return;

    const scrollEl = scrollRef.current;
    const unobstructedWidth = Math.max(120, dimensions.width - drawerOverlapPx);
    const nodeLeft = selNode.x0 ?? 0;
    const nodeRight = selNode.x1 ?? nodeLeft + 14;
    const visibleLeft = scrollEl.scrollLeft;
    const visibleRight = visibleLeft + unobstructedWidth;

    if (nodeRight + 20 > visibleRight) {
      const targetLeft = Math.min(
        drawerOverlapPx,
        Math.max(0, nodeRight + 24 - unobstructedWidth)
      );
      scrollEl.scrollTo({ left: targetLeft, behavior: "smooth" });
    } else if (nodeLeft - 20 < visibleLeft) {
      scrollEl.scrollTo({ left: Math.max(0, nodeLeft - 24), behavior: "smooth" });
    }
  }, [selectedNodeId, drawerOverlapPx, layout, dimensions.width]);

  const panHorizontal = (direction: "left" | "right") => {
    const scrollEl = scrollRef.current;
    if (!scrollEl) return;
    const step = Math.max(180, Math.round(drawerOverlapPx * 0.65));
    scrollEl.scrollBy({
      left: direction === "right" ? step : -step,
      behavior: "smooth",
    });
  };

  const handleMouseMove = (
    event: React.MouseEvent,
    nextTooltip: Omit<TooltipState, "x" | "y">
  ) => {
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect) return;
    const relX = event.clientX - rect.left;
    const relY = event.clientY - rect.top;
    const maxVisibleRight = Math.max(
      120,
      rect.width - drawerOverlapPx - 110
    );
    setTooltip({
      ...nextTooltip,
      x: Math.min(Math.max(relX, 110), maxVisibleRight),
      y: Math.max(relY - 14, 16),
    });
  };

  if (!layout) {
    return (
      <div
        ref={containerRef}
        className="flex h-[320px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-950/40 px-6 text-center"
      >
        <p className="text-sm font-medium text-slate-300">
          Not enough cash flow data for this period
        </p>
        <p className="mt-1 max-w-md text-xs text-slate-500">
          Once income and expense transactions are synced and categorized for the
          selected date range, your interactive cash flow diagram will appear here.
        </p>
      </div>
    );
  }

  const maxDepth = layout.nodes.reduce(
    (acc, n) => Math.max(acc, n.depth ?? 0),
    0
  );

  const activeFocusNodeId = hoveredNodeId ?? selectedNodeId;

  const toNodeData = (node: LayoutNode): SankeyNodeData => ({
    id: node.id,
    name: node.name,
    group: node.group,
    color: node.color,
  });

  const isLinkHighlighted = (link: LayoutLink, idx: number): boolean => {
    if (hoveredLinkIdx !== null) return hoveredLinkIdx === idx;
    if (activeFocusNodeId !== null) {
      const src = link.source as LayoutNode;
      const tgt = link.target as LayoutNode;
      return src.id === activeFocusNodeId || tgt.id === activeFocusNodeId;
    }
    return true;
  };

  const isNodeHighlighted = (node: LayoutNode): boolean => {
    if (activeFocusNodeId === null && hoveredLinkIdx === null) return true;
    if (activeFocusNodeId === node.id) return true;
    if (hoveredLinkIdx !== null) {
      const link = layout.links[hoveredLinkIdx];
      if (!link) return false;
      const src = link.source as LayoutNode;
      const tgt = link.target as LayoutNode;
      return src.id === node.id || tgt.id === node.id;
    }
    return layout.links.some((link) => {
      const src = link.source as LayoutNode;
      const tgt = link.target as LayoutNode;
      return (
        (src.id === activeFocusNodeId && tgt.id === node.id) ||
        (tgt.id === activeFocusNodeId && src.id === node.id)
      );
    });
  };

  return (
    <div ref={containerRef} className="relative w-full select-none">
      <div
        ref={scrollRef}
        data-sankey-scroll-zone="true"
        className={
          drawerOverlapPx > 0
            ? "w-full overflow-x-auto pb-2"
            : "w-full overflow-x-hidden"
        }
      >
        <div
          style={{
            width: dimensions.width + drawerOverlapPx,
            paddingRight: drawerOverlapPx,
          }}
        >
          <svg
            width={dimensions.width}
            height={dimensions.height}
            viewBox={`0 0 ${dimensions.width} ${dimensions.height}`}
            className="block overflow-visible"
            role="img"
            aria-label="Household cash flow Sankey diagram"
          >
        <defs>
          {layout.links.map((link, idx) => {
            const src = link.source as LayoutNode;
            const tgt = link.target as LayoutNode;
            return (
              <linearGradient
                key={`grad-${idx}`}
                id={`sankey-grad-${idx}`}
                gradientUnits="userSpaceOnUse"
                x1={src.x1 ?? 0}
                x2={tgt.x0 ?? 0}
              >
                <stop offset="0%" stopColor={src.color || "#10b981"} />
                <stop offset="100%" stopColor={tgt.color || "#64748b"} />
              </linearGradient>
            );
          })}
        </defs>

        {/* Links / Ribbons */}
        <g fill="none">
          {layout.links.map((link, idx) => {
            const d = linkPathGenerator(link) ?? "";
            const src = link.source as LayoutNode;
            const tgt = link.target as LayoutNode;
            const highlighted = isLinkHighlighted(link, idx);
            const strokeWidth = Math.max(2, link.width ?? 2);
            const pct =
              totalInflows > 0 ? (link.value / totalInflows) * 100 : null;

            return (
              <path
                key={`link-${src.id}-${tgt.id}-${idx}`}
                data-sankey-interactive="true"
                d={d}
                stroke={`url(#sankey-grad-${idx})`}
                strokeWidth={strokeWidth}
                strokeOpacity={
                  hoveredLinkIdx === idx
                    ? 0.72
                    : highlighted
                    ? selectedNodeId && hoveredNodeId === null
                      ? 0.56
                      : 0.36
                    : 0.08
                }
                className="cursor-pointer transition-opacity duration-150"
                onClick={(e) => {
                  e.stopPropagation();
                  if (!onSelectNode) return;
                  const targetNode =
                    tgt.id === "hub_total_inflows" ? src : tgt;
                  onSelectNode(toNodeData(targetNode));
                }}
                onMouseEnter={(e) => {
                  setHoveredLinkIdx(idx);
                  handleMouseMove(e, {
                    title: `${src.name} → ${tgt.name}`,
                    subtitle: `${tgt.group || "Flow"}`,
                    amount: link.value,
                    percentOfInflows: pct,
                    accentColor: tgt.color || src.color || "#10b981",
                  });
                }}
                onMouseMove={(e) => {
                  handleMouseMove(e, {
                    title: `${src.name} → ${tgt.name}`,
                    subtitle: `${tgt.group || "Flow"}`,
                    amount: link.value,
                    percentOfInflows: pct,
                    accentColor: tgt.color || src.color || "#10b981",
                  });
                }}
                onMouseLeave={() => {
                  setHoveredLinkIdx(null);
                  setTooltip(null);
                }}
              />
            );
          })}
        </g>

        {/* Nodes & Crisp Labels */}
        <g>
          {layout.nodes.map((node) => {
            const x0 = node.x0 ?? 0;
            const x1 = node.x1 ?? 0;
            const y0 = node.y0 ?? 0;
            const y1 = node.y1 ?? 0;
            const nodeHeight = Math.max(4, y1 - y0);
            const nodeValue = node.value ?? 0;
            const highlighted = isNodeHighlighted(node);
            const isRightEdge = (node.depth ?? 0) >= maxDepth;
            const labelX = isRightEdge ? x0 - 10 : x1 + 10;
            const textAnchor = isRightEdge ? "end" : "start";
            const midY = y0 + nodeHeight / 2;
            const pct =
              totalInflows > 0 ? (nodeValue / totalInflows) * 100 : null;

            const isSelected = selectedNodeId === node.id;

            return (
              <g
                key={node.id}
                data-sankey-interactive="true"
                role="button"
                tabIndex={onSelectNode ? 0 : undefined}
                aria-label={`Inspect transactions for ${node.name}`}
                className="cursor-pointer transition-opacity duration-150 focus:outline-none"
                opacity={highlighted ? 1 : 0.28}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectNode?.(toNodeData(node));
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onSelectNode?.(toNodeData(node));
                  }
                }}
                onMouseEnter={(e) => {
                  setHoveredNodeId(node.id);
                  handleMouseMove(e, {
                    title: node.name,
                    subtitle: node.group,
                    amount: nodeValue,
                    percentOfInflows: pct,
                    accentColor: node.color || "#10b981",
                  });
                }}
                onMouseMove={(e) => {
                  handleMouseMove(e, {
                    title: node.name,
                    subtitle: node.group,
                    amount: nodeValue,
                    percentOfInflows: pct,
                    accentColor: node.color || "#10b981",
                  });
                }}
                onMouseLeave={() => {
                  setHoveredNodeId(null);
                  setTooltip(null);
                }}
              >
                {isSelected && (
                  <rect
                    x={x0 - 3}
                    y={y0 - 3}
                    width={Math.max(4, x1 - x0) + 6}
                    height={nodeHeight + 6}
                    rx={6}
                    fill="none"
                    stroke="#f8fafc"
                    strokeOpacity={0.85}
                    strokeWidth={1.75}
                  />
                )}
                <rect
                  x={x0}
                  y={y0}
                  width={Math.max(4, x1 - x0)}
                  height={nodeHeight}
                  rx={4}
                  fill={node.color || "#10b981"}
                  stroke={isSelected ? "#ffffff" : "#0f172a"}
                  strokeWidth={isSelected ? 1.5 : 1}
                />

                {nodeHeight >= 16 && (
                  <>
                    <text
                      x={labelX}
                      y={nodeHeight >= 28 ? midY - 6 : midY + 4}
                      textAnchor={textAnchor}
                      className="fill-slate-100 text-[12px] font-semibold"
                    >
                      {node.name}
                    </text>
                    {nodeHeight >= 28 && (
                      <text
                        x={labelX}
                        y={midY + 10}
                        textAnchor={textAnchor}
                        className="fill-slate-400 font-mono text-[11px]"
                        style={{ fontVariantNumeric: "tabular-nums" }}
                      >
                        {formatCurrency(nodeValue, {
                          currency,
                          compact: dimensions.width < 640,
                          decimals: 0,
                        })}
                        {pct !== null ? ` (${formatPercent(pct, { decimals: 1 })})` : ""}
                      </text>
                    )}
                  </>
                )}
              </g>
            );
          })}
        </g>
          </svg>
        </div>
      </div>

      {/* Horizontal Pan Bar when the right-side drawer overlaps the Sankey */}
      {drawerOverlapPx > 0 && (
        <div
          data-sankey-interactive="true"
          className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-slate-400"
        >
          <div className="inline-flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-950/80 p-0.5">
            <button
              type="button"
              onClick={() => panHorizontal("left")}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-slate-300 transition-colors hover:bg-slate-800 hover:text-white"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              <span>Pan Left</span>
            </button>
            <button
              type="button"
              onClick={() => panHorizontal("right")}
              className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-slate-300 transition-colors hover:bg-slate-800 hover:text-white"
            >
              <span>Pan Right</span>
              <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
          <span className="text-slate-500">
            Scroll left/right inside the diagram to inspect flows behind the drawer.
          </span>
        </div>
      )}

      {/* Interactive Floating Tooltip */}
      {tooltip && (
        <div
          className="pointer-events-none absolute z-20 -translate-x-1/2 -translate-y-full rounded-xl border border-slate-700/90 bg-slate-950/95 px-3.5 py-2.5 shadow-2xl backdrop-blur-md"
          style={{ left: tooltip.x, top: tooltip.y }}
        >
          <div className="flex items-center gap-2">
            <span
              className="h-2.5 w-2.5 shrink-0 rounded-full"
              style={{ backgroundColor: tooltip.accentColor }}
            />
            <span className="whitespace-nowrap text-xs font-semibold text-slate-100">
              {tooltip.title}
            </span>
          </div>
          <div className="mt-1.5 flex items-baseline justify-between gap-4">
            <span className="font-mono text-sm font-bold tabular-nums text-white">
              {formatCurrency(tooltip.amount, { currency })}
            </span>
            {tooltip.percentOfInflows !== null && (
              <span className="font-mono text-[11px] tabular-nums text-slate-400">
                {formatPercent(tooltip.percentOfInflows, { decimals: 1 })} of inflows
              </span>
            )}
          </div>
          {onSelectNode && (
            <p className="mt-1.5 border-t border-slate-800/90 pt-1 text-[10px] font-medium text-emerald-400/90">
              Click to inspect transactions
            </p>
          )}
        </div>
      )}
    </div>
  );
}
