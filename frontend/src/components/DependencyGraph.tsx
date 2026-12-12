import React, { useMemo } from "react";
import { Check, CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";
import type {
  BatchNodeStatus,
  DependencyEdge,
  RepoFileEntry,
} from "../types/modernize";

interface DependencyGraphProps {
  files: RepoFileEntry[];
  edges: DependencyEdge[];
  selectedPath: string | null;
  statuses: Record<string, BatchNodeStatus>;
  onSelectFile: (entry: RepoFileEntry) => void;
}

interface PositionedNode {
  entry: RepoFileEntry;
  col: number;
  row: number;
  x: number;
  y: number;
}

const NODE_W = 172;
const NODE_H = 56;
const COL_GAP = 54;
const ROW_GAP = 14;
const PAD_X = 14;
const PAD_TOP = 32;
const PAD_BOTTOM = 14;

function truncateLabel(path: string, maxLen = 19): string {
  const name = path.split("/").pop() || path;
  if (name.length <= maxLen) return name;
  return `${name.slice(0, maxLen - 2)}..`;
}

function nodePalette(status: BatchNodeStatus): {
  fill: string;
  stroke: string;
  badgeText: string;
  label: string;
  accent: string;
} {
  switch (status) {
    case "verifying":
      return {
        fill: "rgb(var(--bx-accent-rgb) / 0.13)",
        stroke: "var(--bx-signal)",
        badgeText: "var(--bx-signal)",
        label: "Verifying",
        accent: "var(--bx-signal)",
      };
    case "VERIFIED_PARITY":
      return {
        fill: "rgba(16, 185, 129, 0.12)",
        stroke: "#10b981",
        badgeText: "#6ee7b7",
        label: "Verified",
        accent: "#10b981",
      };
    case "SELF_HEALED":
      return {
        fill: "rgb(var(--bx-accent-rgb) / 0.12)",
        stroke: "var(--bx-signal)",
        badgeText: "var(--bx-signal)",
        label: "Self-healed",
        accent: "var(--bx-signal)",
      };
    case "PARITY_FAILED":
      return {
        fill: "rgba(239, 68, 68, 0.13)",
        stroke: "#ef4444",
        badgeText: "#fda4af",
        label: "Parity failed",
        accent: "#ef4444",
      };
    case "queued":
    default:
      return {
        fill: "var(--bx-well)",
        stroke: "rgba(236, 238, 242, 0.18)",
        badgeText: "var(--bx-muted)",
        label: "Queued",
        accent: "var(--bx-muted)",
      };
  }
}

function computeDagLayout(files: RepoFileEntry[]): {
  nodes: PositionedNode[];
  byPath: Map<string, PositionedNode>;
  width: number;
  height: number;
} {
  const ordered = [...files].sort(
    (a, b) => a.modernization_order - b.modernization_order || a.relative_path.localeCompare(b.relative_path)
  );
  const orderIndex = new Map<string, number>();
  ordered.forEach((entry, idx) => orderIndex.set(entry.relative_path, idx));

  const layerByPath = new Map<string, number>();
  for (const entry of ordered) {
    const selfIdx = orderIndex.get(entry.relative_path) ?? 0;
    const forwardDeps = entry.dependencies.filter((dep) => {
      const depIdx = orderIndex.get(dep);
      return depIdx !== undefined && depIdx < selfIdx;
    });
    if (forwardDeps.length === 0) {
      layerByPath.set(entry.relative_path, 0);
    } else {
      const maxDepLayer = Math.max(...forwardDeps.map((d) => layerByPath.get(d) ?? 0));
      layerByPath.set(entry.relative_path, maxDepLayer + 1);
    }
  }

  const columns = new Map<number, RepoFileEntry[]>();
  for (const entry of ordered) {
    const col = layerByPath.get(entry.relative_path) ?? 0;
    const list = columns.get(col) ?? [];
    list.push(entry);
    columns.set(col, list);
  }

  const numCols = Math.max(1, columns.size);
  let maxRows = 1;
  const nodes: PositionedNode[] = [];
  const byPath = new Map<string, PositionedNode>();

  for (let col = 0; col < numCols; col++) {
    const colItems = columns.get(col) ?? [];
    if (colItems.length > maxRows) maxRows = colItems.length;
    colItems.forEach((entry, row) => {
      const node: PositionedNode = {
        entry,
        col,
        row,
        x: PAD_X + col * (NODE_W + COL_GAP),
        y: PAD_TOP + row * (NODE_H + ROW_GAP),
      };
      nodes.push(node);
      byPath.set(entry.relative_path, node);
    });
  }

  const width = PAD_X * 2 + numCols * NODE_W + Math.max(0, numCols - 1) * COL_GAP;
  const height = PAD_TOP + PAD_BOTTOM + maxRows * NODE_H + Math.max(0, maxRows - 1) * ROW_GAP;
  return { nodes, byPath, width, height };
}

export const DependencyGraph: React.FC<DependencyGraphProps> = ({
  files,
  edges,
  selectedPath,
  statuses,
  onSelectFile,
}) => {
  const layout = useMemo(() => computeDagLayout(files), [files]);

  if (files.length === 0) {
    return (
      <div className="p-4 text-xs text-[var(--bx-muted)]">
        No .py or .js files found to render in dependency graph.
      </div>
    );
  }

  return (
    <div className="flex-1 flex flex-col min-h-0">
      <div className="px-3 py-1.5 border-b border-[var(--bx-border)] bg-[var(--bx-canvas)]/70 flex items-center justify-between text-[10px] font-mono text-[var(--bx-muted)] shrink-0">
        <span>Leaves (left)</span>
        <span>Import dependents (right)</span>
      </div>

      <div className="flex-1 overflow-auto bg-[var(--bx-well)]/50 p-1">
        <svg
          role="img"
          aria-label="Topological dependency DAG"
          width={layout.width}
          height={layout.height}
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          className="block select-none"
        >
          <defs>
            <marker
              id="bx-dag-arrow"
              viewBox="0 0 10 10"
              refX="8.5"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto"
            >
              <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgba(236, 238, 242, 0.35)" />
            </marker>
            <marker
              id="bx-dag-arrow-active"
              viewBox="0 0 10 10"
              refX="8.5"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto"
            >
              <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--bx-graph-accent)" />
            </marker>
            <marker
              id="bx-dag-arrow-pass"
              viewBox="0 0 10 10"
              refX="8.5"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto"
            >
              <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="#10b981" />
            </marker>
          </defs>

          {/* Directed edges: dependency (target) -> dependent caller (source) */}
          <g>
            {edges.map((edge, idx) => {
              const caller = layout.byPath.get(edge.source);
              const dep = layout.byPath.get(edge.target);
              if (!caller || !dep) return null;

              const isRelated =
                selectedPath === edge.source || selectedPath === edge.target;
              const depStatus = statuses[edge.target] ?? "queued";
              const isDepPassing =
                depStatus === "VERIFIED_PARITY" || depStatus === "SELF_HEALED";

              const stroke = isRelated
                ? "var(--bx-graph-accent)"
                : isDepPassing
                ? "rgba(16, 185, 129, 0.55)"
                : "rgba(236, 238, 242, 0.24)";
              const markerEnd = isRelated
                ? "url(#bx-dag-arrow-active)"
                : isDepPassing
                ? "url(#bx-dag-arrow-pass)"
                : "url(#bx-dag-arrow)";

              if (dep.col < caller.col) {
                const x1 = dep.x + NODE_W;
                const y1 = dep.y + NODE_H / 2;
                const x2 = caller.x - 2;
                const y2 = caller.y + NODE_H / 2;
                const midX = (x1 + x2) / 2;
                return (
                  <path
                    key={`${edge.source}->${edge.target}-${idx}`}
                    d={`M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}`}
                    fill="none"
                    pathLength={1}
                    stroke={stroke}
                    strokeWidth={isRelated ? 1.8 : 1.3}
                    markerEnd={markerEnd}
                  >
                    <title>{`${edge.target} -> ${edge.source}`}</title>
                  </path>
                );
              }

              // Mutual/back-edge cycle curve
              const x1 = dep.x + NODE_W / 2;
              const y1 = dep.y;
              const x2 = caller.x + NODE_W / 2;
              const y2 = caller.y;
              const arcY = Math.min(y1, y2) - 18;
              return (
                <path
                  key={`${edge.source}->${edge.target}-${idx}`}
                  d={`M ${x1} ${y1} Q ${(x1 + x2) / 2} ${arcY}, ${x2} ${y2 - 2}`}
                  fill="none"
                  stroke={stroke}
                  strokeDasharray="4 3"
                  strokeWidth={1.3}
                  markerEnd={markerEnd}
                >
                  <title>{`Cycle edge: ${edge.target} -> ${edge.source}`}</title>
                </path>
              );
            })}
          </g>

          {/* Module Nodes */}
          <g>
            {layout.nodes.map(({ entry, x, y }) => {
              const status = statuses[entry.relative_path] ?? "queued";
              const palette = nodePalette(status);
              const isSelected = selectedPath === entry.relative_path;
              const orderDigits = String(entry.modernization_order).length;
              const labelOffsetX = 22 + orderDigits * 6;
              const label = truncateLabel(entry.relative_path, orderDigits >= 2 ? 17 : 19);

              return (
                <g
                  key={entry.relative_path}
                  role="button"
                  tabIndex={0}
                  aria-label={`${entry.relative_path}, order ${entry.modernization_order}, status ${palette.label}, risk ${entry.risk_score}`}
                  onClick={() => onSelectFile(entry)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onSelectFile(entry);
                    }
                  }}
                  className="cursor-pointer focus:outline-none"
                >
                  <title>
                    {`${entry.relative_path}\nOrder #${entry.modernization_order} | Risk ${entry.risk_score} | Status: ${palette.label}`}
                  </title>

                  {isSelected && (
                    <rect
                      x={x - 3}
                      y={y - 3}
                      width={NODE_W + 6}
                      height={NODE_H + 6}
                      rx={8}
                      fill="none"
                      stroke="var(--bx-graph-accent)"
                      strokeWidth={1.5}
                      strokeOpacity={0.9}
                    />
                  )}

                  <rect
                    x={x}
                    y={y}
                    width={NODE_W}
                    height={NODE_H}
                    rx={6}
                    fill={palette.fill}
                    stroke={palette.stroke}
                    strokeWidth={1.35}
                    className={status === "verifying" ? "animate-pulse" : undefined}
                  />

                  {/* Top row: order index + filename */}
                  <text
                    x={x + 9}
                    y={y + 20}
                    fill="var(--bx-muted)"
                    fontSize="10"
                    fontFamily="IBM Plex Mono, monospace"
                  >
                    #{entry.modernization_order}
                  </text>
                  <text
                    x={x + labelOffsetX}
                    y={y + 20}
                    fill="var(--bx-ink)"
                    fontSize="11"
                    fontWeight="600"
                    fontFamily="IBM Plex Mono, monospace"
                  >
                    {label}
                  </text>

                  {/* Status glyph top-right */}
                  {status === "verifying" ? (
                    <circle
                      cx={x + NODE_W - 14}
                      cy={y + 16}
                      r={4.5}
                      fill="var(--bx-signal)"
                      className="animate-pulse"
                    />
                  ) : status === "VERIFIED_PARITY" || status === "SELF_HEALED" ? (
                    <g transform={`translate(${x + NODE_W - 20}, ${y + 10})`}>
                      <circle cx={6} cy={6} r={5.5} fill={palette.accent} fillOpacity={0.22} />
                      <path
                        d="M 3.3 6.2 L 5.2 8.1 L 8.9 4.1"
                        fill="none"
                        stroke={palette.accent}
                        strokeWidth={1.5}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </g>
                  ) : status === "PARITY_FAILED" ? (
                    <g transform={`translate(${x + NODE_W - 20}, ${y + 10})`}>
                      <circle cx={6} cy={6} r={5.5} fill="#ef4444" fillOpacity={0.22} />
                      <path
                        d="M 4 4 L 8 8 M 8 4 L 4 8"
                        fill="none"
                        stroke="#ef4444"
                        strokeWidth={1.5}
                        strokeLinecap="round"
                      />
                    </g>
                  ) : (
                    <circle
                      cx={x + NODE_W - 14}
                      cy={y + 16}
                      r={3.5}
                      fill="none"
                      stroke="var(--bx-muted)"
                      strokeWidth={1.2}
                    />
                  )}

                  {/* Bottom row: live status + risk score */}
                  <text
                    x={x + 9}
                    y={y + 42}
                    fill={palette.badgeText}
                    fontSize="10"
                    fontFamily="IBM Plex Mono, monospace"
                  >
                    {palette.label}
                  </text>
                  <text
                    x={x + NODE_W - 9}
                    y={y + 42}
                    textAnchor="end"
                    fill={entry.risk_score > 0 ? "var(--bx-signal)" : "var(--bx-muted)"}
                    fontSize="10"
                    fontFamily="IBM Plex Mono, monospace"
                  >
                    risk {entry.risk_score}
                  </text>
                </g>
              );
            })}
          </g>
        </svg>
      </div>

      {/* Compact Legend */}
      <div className="px-2.5 py-2 border-t border-[var(--bx-border)] bg-[var(--bx-canvas)] flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] font-mono text-[var(--bx-muted)] shrink-0">
        <span className="inline-flex items-center gap-1">
          <Circle className="w-2.5 h-2.5 text-bx-muted" />
          <span>Queued</span>
        </span>
        <span className="inline-flex items-center gap-1 text-[var(--bx-signal)]">
          <Loader2 className="w-2.5 h-2.5" />
          <span>Verifying</span>
        </span>
        <span className="inline-flex items-center gap-1 text-emerald-400">
          <CheckCircle2 className="w-2.5 h-2.5" />
          <span>Verified</span>
        </span>
        <span className="inline-flex items-center gap-1 text-brand-400">
          <Check className="w-2.5 h-2.5" />
          <span>Self-healed</span>
        </span>
        <span className="inline-flex items-center gap-1 text-rose-300">
          <XCircle className="w-2.5 h-2.5" />
          <span>Failed</span>
        </span>
      </div>
    </div>
  );
};
