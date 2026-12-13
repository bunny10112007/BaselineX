import React, { useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  DollarSign,
  FileCode2,
  Flame,
  FolderArchive,
  GitBranch,
  GitFork,
  ListTree,
  Loader2,
  Play,
  RotateCcw,
  ShieldAlert,
  ShieldCheck,
  Square,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import type {
  BatchNodeStatus,
  BatchProgressSummary,
  RepoFileEntry,
  RepoScanResponse,
  RoiEstimateResponse,
} from "../types/modernize";
import { DependencyGraph } from "./DependencyGraph";

interface RepoExplorerProps {
  repoScan: RepoScanResponse | null;
  selectedPath: string | null;
  isUploading: boolean;
  isImportingGithub: boolean;
  uploadError: string | null;
  batchStatuses: Record<string, BatchNodeStatus>;
  batchSummary: BatchProgressSummary;
  isBatchRunning: boolean;
  policyEnabled: boolean;
  policyYaml: string;
  roiEstimate: RoiEstimateResponse | null;
  isLoadingRoi: boolean;
  onUploadZip: (file: File) => Promise<void>;
  onImportGithub: (repoUrl: string, branch?: string) => Promise<void>;
  onSelectFile: (entry: RepoFileEntry) => void;
  onClearRepo: () => void;
  onStartBatch: () => void;
  onStopBatch: () => void;
  onTogglePolicy: (enabled: boolean) => void;
  onChangePolicyYaml: (yaml: string) => void;
  onResetPolicyYaml: () => void;
}

const MAX_BYTES = 10 * 1024 * 1024;

function riskBadgeClass(score: number): string {
  if (score === 0) {
    return "bg-[var(--bx-pass)]/10 text-emerald-300 border-[var(--bx-pass)]/30";
  }
  if (score <= 2) {
    return "bg-[var(--bx-signal)]/15 text-[var(--bx-signal)] border-[var(--bx-signal)]/35";
  }
  return "bg-[var(--bx-fail)]/15 text-rose-300 border-[var(--bx-fail)]/35";
}

function renderBatchStatusBadge(status: BatchNodeStatus) {
  switch (status) {
    case "verifying":
      return (
        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] border bg-[var(--bx-signal)]/15 border-[var(--bx-signal)]/40 text-[var(--bx-signal)] animate-pulse">
          <Loader2 className="w-2.5 h-2.5 animate-spin" />
          <span>Verifying</span>
        </span>
      );
    case "VERIFIED_PARITY":
      return (
        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] border bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/35 text-emerald-300">
          <CheckCircle2 className="w-2.5 h-2.5" />
          <span>Verified</span>
        </span>
      );
    case "SELF_HEALED":
      return (
        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] border bg-brand-500/10 border-brand-500/30 text-brand-300">
          <Check className="w-2.5 h-2.5" />
          <span>Self-healed</span>
        </span>
      );
    case "PARITY_FAILED":
      return (
        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] border bg-[var(--bx-fail)]/15 border-[var(--bx-fail)]/40 text-rose-300">
          <XCircle className="w-2.5 h-2.5" />
          <span>Failed</span>
        </span>
      );
    case "queued":
    default:
      return (
        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded font-mono text-[10px] border border-[var(--bx-border)] bg-[var(--bx-canvas)] text-[var(--bx-muted)]">
          <span>Queued</span>
        </span>
      );
  }
}

export const RepoExplorer: React.FC<RepoExplorerProps> = ({
  repoScan,
  selectedPath,
  isUploading,
  isImportingGithub,
  uploadError,
  batchStatuses,
  batchSummary,
  isBatchRunning,
  policyEnabled,
  policyYaml,
  roiEstimate,
  isLoadingRoi,
  onUploadZip,
  onImportGithub,
  onSelectFile,
  onClearRepo,
  onStartBatch,
  onStopBatch,
  onTogglePolicy,
  onChangePolicyYaml,
  onResetPolicyYaml,
}) => {
  const inputRef = useRef<HTMLInputElement>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [githubUrl, setGithubUrl] = useState("");
  const [viewMode, setViewMode] = useState<"queue" | "graph">("queue");
  const [policyDrawerOpen, setPolicyDrawerOpen] = useState(false);

  const handleFile = (file: File | undefined | null) => {
    if (!file) return;
    setLocalError(null);
    if (!file.name.toLowerCase().endsWith(".zip")) {
      setLocalError("Choose a .zip archive containing .py or .js files.");
      return;
    }
    if (file.size > MAX_BYTES) {
      setLocalError("Archive exceeds the 10 MB upload limit.");
      return;
    }
    void onUploadZip(file);
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    handleFile(e.dataTransfer.files?.[0]);
  };

  const displayError = localError || uploadError;
  const selectedEntry = useMemo(
    () => (repoScan && selectedPath ? repoScan.files.find((f) => f.relative_path === selectedPath) ?? null : null),
    [repoScan, selectedPath]
  );

  return (
    <aside
      aria-label="Repository explorer"
      className={`bx-repository w-full shrink-0 rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] flex flex-col overflow-hidden transition-[width] ${
        repoScan && viewMode === "graph" ? "bx-repository-graph" : ""
      }`}
    >
      <div className="h-10 px-3 border-b border-[var(--bx-border)] flex items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <FolderArchive className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
          <span className="text-xs font-semibold text-[var(--bx-ink)] truncate">
            Repo scanner
          </span>
        </div>
        {repoScan && (
          <button
            type="button"
            onClick={onClearRepo}
            title="Close scanned repository"
            aria-label="Close scanned repository"
            className="p-1 rounded hover:bg-white/10 text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {/* Drag-and-drop .zip uploader */}
      <div className="p-2.5 border-b border-[var(--bx-border)] shrink-0 space-y-2">
        <div
          role="button"
          tabIndex={0}
          onClick={() => inputRef.current?.click()}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              inputRef.current?.click();
            }
          }}
          onDragOver={(e) => {
            e.preventDefault();
            setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={handleDrop}
          className={`rounded-md border border-dashed px-3 py-2.5 text-center cursor-pointer transition-colors ${
            isDragging
              ? "border-[var(--bx-signal)] bg-[var(--bx-signal)]/10"
              : "border-[var(--bx-border)] bg-[var(--bx-well)] hover:border-white/25"
          }`}
        >
          <input
            ref={inputRef}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            onChange={(e) => {
              handleFile(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <div className="flex items-center justify-center gap-2 text-xs font-medium text-[var(--bx-ink)]">
            {isUploading ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--bx-signal)]" />
            ) : (
              <Upload className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
            )}
            <span>{isUploading ? "Scanning archive..." : "Drop .zip repo or browse"}</span>
          </div>
          <p className="text-[11px] text-[var(--bx-muted)] mt-0.5">
            Max 10 MB, .py and .js files
          </p>
        </div>

        {/* Direct Public GitHub URL Importer */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const trimmed = githubUrl.trim();
            if (!trimmed || isImportingGithub || isUploading) return;
            setLocalError(null);
            void onImportGithub(trimmed);
          }}
          className="flex items-center gap-1.5"
        >
          <div className="relative flex-1 min-w-0">
            <GitBranch className="w-3 h-3 text-[var(--bx-muted)] absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              aria-label="Import GitHub URL"
              value={githubUrl}
              onChange={(e) => setGithubUrl(e.target.value)}
              placeholder="https://github.com/owner/repo"
              className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] pl-6 pr-2 py-1.5 font-mono text-[11px] text-[var(--bx-ink)] placeholder:text-bx-subtle"
            />
          </div>
          <button
            type="submit"
            disabled={!githubUrl.trim() || isImportingGithub || isUploading}
            className="shrink-0 inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] disabled:opacity-40 text-[11px] font-medium text-[var(--bx-ink)] transition-colors"
          >
            {isImportingGithub ? (
              <Loader2 className="w-3 h-3 animate-spin text-[var(--bx-signal)]" />
            ) : null}
            <span>{isImportingGithub ? "Cloning..." : "Import"}</span>
          </button>
        </form>

        {displayError && (
          <div
            role="alert"
            className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 p-2 text-[11px] text-rose-200 flex items-start gap-1.5"
          >
            <ShieldAlert className="w-3.5 h-3.5 text-[var(--bx-fail)] shrink-0 mt-0.5" />
            <span>{displayError}</span>
          </div>
        )}
      </div>

      {/* Collapsible Policy-as-Code (.baselinex.yml) Drawer */}
      <div className="border-b border-[var(--bx-border)] bg-[var(--bx-canvas)]/70 shrink-0">
        <button
          type="button"
          onClick={() => setPolicyDrawerOpen((prev) => !prev)}
          aria-expanded={policyDrawerOpen}
          className="w-full px-2.5 py-2 flex items-center justify-between gap-2 text-left hover:bg-white/[0.03] transition-colors"
        >
          <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-[var(--bx-ink)] truncate">
            {policyDrawerOpen ? (
              <ChevronDown className="w-3.5 h-3.5 text-[var(--bx-muted)] shrink-0" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-[var(--bx-muted)] shrink-0" />
            )}
            <ShieldCheck className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
            <span className="truncate">Policy Gate (.baselinex.yml)</span>
          </span>
          <span
            className={`shrink-0 px-1.5 py-0.5 rounded font-mono text-[10px] border ${
              policyEnabled
                ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/35 text-emerald-300"
                : "bg-[var(--bx-well)] border-[var(--bx-border)] text-[var(--bx-muted)]"
            }`}
          >
            {policyEnabled ? "Enforced" : "Off"}
          </span>
        </button>

        {policyDrawerOpen && (
          <div className="px-2.5 pb-2.5 space-y-2">
            <div className="flex items-center justify-between gap-2 text-[11px]">
              <label className="inline-flex items-center gap-1.5 text-[var(--bx-ink)] cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={policyEnabled}
                  onChange={(e) => onTogglePolicy(e.target.checked)}
                  className="accent-[var(--bx-signal)]"
                />
                <span>Enforce policy gate</span>
              </label>
              <button
                type="button"
                onClick={onResetPolicyYaml}
                className="inline-flex items-center gap-1 text-[10px] font-mono text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
              >
                <RotateCcw className="w-3 h-3" />
                <span>Reset preset</span>
              </button>
            </div>
            <textarea
              aria-label="Policy-as-Code YAML editor"
              rows={7}
              spellCheck={false}
              value={policyYaml}
              onChange={(e) => onChangePolicyYaml(e.target.value)}
              className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-2 font-mono text-[10px] leading-relaxed text-[var(--bx-ink)] focus:outline-none focus:border-[var(--bx-signal)]/60 resize-y"
            />
          </div>
        )}
      </div>

      {/* Topological Modernization Queue & Dependency Graph */}
      {repoScan ? (
        <div className="flex-1 flex flex-col min-h-0">
          {/* Batch Run Queue Action Bar */}
          {repoScan.files.length > 0 && (
            <div className="p-2.5 border-b border-[var(--bx-border)] bg-[var(--bx-canvas)]/80 space-y-2 shrink-0">
              <div className="flex items-center gap-1.5">
                {!isBatchRunning ? (
                  <button
                    type="button"
                    onClick={onStartBatch}
                    className="h-8 flex-1 inline-flex items-center justify-center gap-1.5 px-2.5 rounded-md bg-brand-500 hover:bg-brand-400 text-xs font-medium text-bx-on-accent transition-colors"
                  >
                    <Play className="w-3 h-3 fill-current" />
                    <span>{["paused", "error", "stopped"].includes(batchSummary.state) ? "Resume queue" : "Modernize Entire Repo"}</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={onStopBatch}
                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-2.5 py-1.5 rounded-md bg-rose-500/15 hover:bg-rose-500/25 border border-rose-500/40 text-xs font-semibold text-rose-200 transition"
                  >
                    <Square className="w-3 h-3 fill-current" />
                    <span>Stop queue</span>
                  </button>
                )}
              </div>

              {batchSummary.state !== "idle" && (
                <div className="rounded bg-[var(--bx-well)] border border-[var(--bx-border)] px-2 py-1.5 text-[10px] font-mono tabular-nums flex items-center justify-between gap-2">
                  {batchSummary.state === "running" && (
                    <span className="inline-flex items-center gap-1.5 text-bx-soft truncate">
                      <Loader2 className="w-3 h-3 animate-spin text-brand-400 shrink-0" />
                      <span className="truncate">
                        Verifying {batchSummary.activeFile ?? "..."}
                      </span>
                    </span>
                  )}
                  {batchSummary.state === "paused" && (
                    <span className="inline-flex items-center gap-1.5 text-rose-300 truncate">
                      <ShieldAlert className="w-3 h-3 shrink-0" />
                      <span className="truncate">
                        Paused at {batchSummary.pausedOn ?? "module"}
                      </span>
                    </span>
                  )}
                  {batchSummary.state === "finished" && (
                    <span className="inline-flex items-center gap-1.5 text-emerald-300 truncate">
                      <CheckCircle2 className="w-3 h-3 shrink-0" />
                      <span>Queue finished</span>
                    </span>
                  )}
                  {batchSummary.state === "stopped" && (
                    <span className="text-[var(--bx-muted)] truncate">
                      Queue stopped
                    </span>
                  )}
                  {batchSummary.state === "error" && (
                    <span className="text-rose-300 truncate" title={batchSummary.errorMessage}>
                      {batchSummary.errorMessage ?? "Batch error"}
                    </span>
                  )}
                  <span className="text-[var(--bx-muted)] shrink-0">
                    {batchSummary.verifiedCount}/{batchSummary.totalFiles}
                    {batchSummary.failedCount > 0 ? ` · ${batchSummary.failedCount} fail` : ""}
                  </span>
                </div>
              )}
              {batchSummary.state === "paused" && batchSummary.errorMessage && (
                <p role="alert" className="text-xs text-rose-300 leading-relaxed">{batchSummary.errorMessage}</p>
              )}
            </div>
          )}

          {/* Compact FinOps Migration ROI & Blast-Radius Card */}
          {(isLoadingRoi || roiEstimate) && (
            <div
              aria-label="Migration ROI and blast radius summary"
              className="p-2.5 border-b border-[var(--bx-border)] bg-[var(--bx-well)]/70 space-y-2 shrink-0"
            >
              <div className="flex items-center justify-between text-[11px] font-medium text-[var(--bx-ink)]">
                <span className="inline-flex items-center gap-1.5">
                  <Flame className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
                  <span>Migration ROI &amp; Blast Radius</span>
                </span>
                {roiEstimate && (
                  <span className="font-mono text-[10px] text-[var(--bx-muted)] tabular-nums">
                    Effort estimate
                  </span>
                )}
              </div>

              {isLoadingRoi ? (
                <div className="flex items-center gap-1.5 text-[11px] text-[var(--bx-muted)]">
                  <Loader2 className="w-3 h-3 animate-spin text-[var(--bx-signal)]" />
                  <span>Estimating FinOps ROI...</span>
                </div>
              ) : roiEstimate ? (
                <>
                  <div className="grid grid-cols-2 gap-1.5 font-mono text-[10px] tabular-nums">
                    <div className="rounded bg-[var(--bx-canvas)] border border-[var(--bx-border)] px-2 py-1">
                      <div className="inline-flex items-center gap-1 text-[var(--bx-muted)]">
                        <Clock className="w-2.5 h-2.5 text-[var(--bx-signal)]" />
                        <span>Hours saved</span>
                      </div>
                      <div className="text-xs font-semibold text-[var(--bx-ink)] mt-0.5">
                        {roiEstimate.estimated_manual_hours_saved.toFixed(1)}h
                      </div>
                    </div>
                    <div className="rounded bg-[var(--bx-canvas)] border border-[var(--bx-border)] px-2 py-1">
                      <div className="inline-flex items-center gap-1 text-[var(--bx-muted)]">
                        <DollarSign className="w-2.5 h-2.5 text-emerald-400" />
                        <span>Cost avoided</span>
                      </div>
                      <div className="text-xs font-semibold text-emerald-300 mt-0.5">
                        ${roiEstimate.estimated_engineering_cost_saved_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}
                      </div>
                    </div>
                  </div>

                  {roiEstimate.top_blast_radius_modules.length > 0 && (
                    <div className="space-y-1">
                      <div className="text-[10px] font-mono text-[var(--bx-muted)]">
                        Top blast radius (fan-in x risk)
                      </div>
                      <div className="space-y-1">
                        {roiEstimate.top_blast_radius_modules.map((mod) => (
                          <button
                            key={mod.relative_path}
                            type="button"
                            onClick={() => {
                              const target = repoScan.files.find(
                                (f) => f.relative_path === mod.relative_path
                              );
                              if (target) onSelectFile(target);
                            }}
                            className="w-full flex items-center justify-between gap-2 rounded bg-[var(--bx-canvas)] hover:bg-white/5 border border-[var(--bx-border)] px-2 py-1 text-left font-mono text-[10px] transition-colors"
                          >
                            <span className="truncate text-[var(--bx-ink)]" title={mod.relative_path}>
                              {mod.relative_path}
                            </span>
                            <span className="shrink-0 text-brand-300 tabular-nums">
                              {mod.fan_in}x{mod.risk_score}={mod.blast_radius_score}
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : null}
            </div>
          )}

          {/* Header Stats + Queue List / Dependency Graph Toggle */}
          <div className="px-2.5 py-2 border-b border-[var(--bx-border)] bg-[var(--bx-canvas)] flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-[var(--bx-muted)] font-mono shrink-0">
            <span className="tabular-nums truncate" title={repoScan.truncated ? `${repoScan.skipped_files ?? 0} file(s) skipped due to 100-file / 50 KB limits` : undefined}>
              {repoScan.total_files} files · {repoScan.dependency_edges.length} edges
              {repoScan.truncated ? ` (${repoScan.skipped_files ?? 0} skipped)` : ""}
            </span>
            <div
              role="group"
              aria-label="Repository view mode"
              className="inline-flex items-center rounded border border-[var(--bx-border)] bg-[var(--bx-well)] p-0.5 shrink-0"
            >
              <button
                type="button"
                onClick={() => setViewMode("queue")}
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${
                  viewMode === "queue"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <ListTree className="w-3 h-3" />
                <span>Queue List</span>
              </button>
              <button
                type="button"
                onClick={() => setViewMode("graph")}
                className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${
                  viewMode === "graph"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <GitFork className="w-3 h-3" />
                <span>Dependency Graph</span>
              </button>
            </div>
          </div>

          {repoScan.files.length === 0 ? (
            <div className="p-4 text-xs text-[var(--bx-muted)]">
              No .py or .js files found inside this archive.
            </div>
          ) : viewMode === "graph" ? (
            <DependencyGraph
              files={repoScan.files}
              edges={repoScan.dependency_edges}
              selectedPath={selectedPath}
              statuses={batchStatuses}
              onSelectFile={onSelectFile}
            />
          ) : (
            <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
              {repoScan.files.map((entry) => {
                const active = selectedPath === entry.relative_path;
                const nodeStatus = batchStatuses[entry.relative_path] ?? "queued";
                const showBatchBadge =
                  batchSummary.state !== "idle" || nodeStatus !== "queued";

                return (
                  <button
                    key={entry.relative_path}
                    type="button"
                    onClick={() => onSelectFile(entry)}
                    className={`w-full text-left rounded-md border p-2.5 transition-colors space-y-1.5 ${
                      active
                        ? "bg-[var(--bx-signal)]/10 border-[var(--bx-signal)]/50"
                        : "bg-[var(--bx-well)] border-[var(--bx-border)] hover:border-white/20"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 font-mono text-[11px] text-[var(--bx-ink)] truncate">
                        <span className="text-[var(--bx-muted)] tabular-nums">
                          #{entry.modernization_order}
                        </span>
                        <FileCode2 className="w-3 h-3 text-[var(--bx-signal)] shrink-0" />
                        <span className="truncate">{entry.relative_path}</span>
                      </span>
                      <span
                        title={`${entry.risk_score} deprecated pattern(s)`}
                        className={`shrink-0 px-1.5 py-0.5 rounded font-mono text-[10px] border tabular-nums ${riskBadgeClass(
                          entry.risk_score
                        )}`}
                      >
                        risk {entry.risk_score}
                      </span>
                    </div>

                    <div className="flex items-center justify-between gap-1.5 text-[10px] font-mono text-[var(--bx-muted)]">
                      <span>{entry.line_count} lines</span>
                      <div className="flex items-center gap-1.5">
                        {showBatchBadge && renderBatchStatusBadge(nodeStatus)}
                        <span>
                          {entry.dependencies.length > 0
                            ? `deps: ${entry.dependencies.length}`
                            : "leaf module"}
                        </span>
                      </div>
                    </div>

                    {entry.dependencies.length > 0 && (
                      <div className="text-[10px] font-mono text-bx-muted truncate">
                        imports: {entry.dependencies.join(", ")}
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          )}

          {/* Active file risk & dependency summary */}
          {selectedEntry && (
            <div className="p-2.5 border-t border-[var(--bx-border)] bg-[var(--bx-canvas)] space-y-1.5 shrink-0 max-h-36 overflow-y-auto">
              <div className="flex items-center justify-between text-[11px] font-medium text-[var(--bx-ink)]">
                <span className="inline-flex items-center gap-1">
                  <AlertTriangle className="w-3 h-3 text-[var(--bx-signal)]" />
                  <span>Static scan findings</span>
                </span>
                <span className="font-mono text-[10px] text-[var(--bx-muted)]">
                  order #{selectedEntry.modernization_order}
                </span>
              </div>
              {selectedEntry.risk_findings.length === 0 ? (
                <p className="text-[11px] text-[var(--bx-muted)]">
                  No deprecated patterns detected.
                </p>
              ) : (
                <ul className="space-y-0.5 text-[11px] font-mono text-brand-300">
                  {selectedEntry.risk_findings.slice(0, 4).map((item, idx) => (
                    <li key={idx} className="truncate" title={item}>
                      {item}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="p-3.5 text-xs text-[var(--bx-muted)] leading-relaxed">
          Upload a multi-file repository archive to map intra-repo imports, score deprecated
          patterns, and modernize leaf modules first.
        </div>
      )}
    </aside>
  );
};
