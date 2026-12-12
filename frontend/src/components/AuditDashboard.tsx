import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Clock,
  Cloud,
  Database,
  DollarSign,
  Download,
  FileDiff,
  FileJson,
  Gauge,
  RefreshCw,
  Search,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import type {
  AuditMetricsResponse,
  AuditRunEntry,
  AuditRunsResponse,
  RoiEstimateResponse,
} from "../types/modernize";
import { apiFetch } from "../types/workspace";
import { LlmUsagePanel } from "./LlmUsagePanel";
import { SecurityPatchPanel } from "./SecurityPatchPanel";

type StatusFilter = "ALL" | "VERIFIED_PARITY" | "PARITY_FAILED" | "CITATION_ERROR";
type InspectMode = "diff" | "json";
type AuditSubTab = "ledger" | "usage" | "security";

interface AuditDashboardProps {
  workspaceScopeKey?: string;
  initialTab?: AuditSubTab;
}

export const AuditDashboard: React.FC<AuditDashboardProps> = ({ workspaceScopeKey, initialTab = "ledger" }) => {
  const [subTab, setSubTab] = useState<AuditSubTab>(initialTab);
  const [runs, setRuns] = useState<AuditRunEntry[]>([]);
  const [metrics, setMetrics] = useState<AuditMetricsResponse | null>(null);
  const [roiEstimate, setRoiEstimate] = useState<RoiEstimateResponse | null>(null);
  const [storageBackend, setStorageBackend] = useState<string>("local_sqlite_fallback");
  const [gcpConfigured, setGcpConfigured] = useState<boolean>(false);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [query, setQuery] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [selectedRun, setSelectedRun] = useState<AuditRunEntry | null>(null);
  const [inspectMode, setInspectMode] = useState<InspectMode>("diff");
  const abortRef = useRef<AbortController | null>(null);

  const loadAuditData = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setIsLoading(true);
    setErrorMsg(null);
    try {
      const [runsRes, metricsRes, roiRes] = await Promise.all([
        apiFetch("/api/audit/runs?limit=100", { signal: controller.signal }),
        apiFetch("/api/audit/metrics", { signal: controller.signal }),
        apiFetch("/api/audit/roi-estimate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({}),
        }),
      ]);
      if (!runsRes.ok) {
        const errBody = (await runsRes.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(
          errBody?.detail || `Failed to fetch /api/audit/runs (HTTP ${runsRes.status}).`
        );
      }
      if (!metricsRes.ok) {
        const errBody = (await metricsRes.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(
          errBody?.detail || `Failed to fetch /api/audit/metrics (HTTP ${metricsRes.status}).`
        );
      }
      const runsData = (await runsRes.json()) as AuditRunsResponse;
      const metricsData = (await metricsRes.json()) as AuditMetricsResponse;
      const roiData = roiRes.ok ? ((await roiRes.json()) as RoiEstimateResponse) : null;

      setRuns(runsData.runs);
      setStorageBackend(runsData.storage_backend);
      setGcpConfigured(runsData.gcp_configured);
      setMetrics(metricsData);
      setRoiEstimate(roiData);
      setSelectedRun((prev) => {
        if (!prev) return runsData.runs[0] ?? null;
        return runsData.runs.find((r) => r.run_id === prev.run_id) ?? runsData.runs[0] ?? null;
      });
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Cannot reach /api/audit endpoints. Start FastAPI with scripts/dev.ps1."
      );
    } finally {
      if (abortRef.current === controller) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadAuditData();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadAuditData, workspaceScopeKey]);

  const filteredRuns = useMemo(() => {
    const q = query.trim().toLowerCase();
    return runs.filter((run) => {
      if (statusFilter !== "ALL" && run.status !== statusFilter) return false;
      if (!q) return true;
      return (
        run.file_path.toLowerCase().includes(q) ||
        run.run_id.toLowerCase().includes(q) ||
        run.target_runtime.toLowerCase().includes(q)
      );
    });
  }, [runs, query, statusFilter]);

  const selectedDiffLines = useMemo(
    () =>
      selectedRun
        ? (selectedRun.unified_diff || "No diff recorded for this run.").split("\n")
        : [],
    [selectedRun]
  );

  const handleDownloadComplianceReport = () => {
    const payload = {
      generated_at: new Date().toISOString(),
      storage_backend: storageBackend,
      gcp_configured: gcpConfigured,
      metrics,
      runs: filteredRuns,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "baselinex-compliance-report.json";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="flex-1 flex flex-col min-h-0 overflow-y-auto p-4 gap-4 bg-[#0A0A0C]">
      {/* Header Toolbar */}
      <section className="rounded-lg bg-[#111114] border border-white/[0.08] px-4 py-3 flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-2">
          <div>
            <h1 className="text-sm font-semibold tracking-tight text-zinc-100">
              Audit Ledger, ROI &amp; Usage
            </h1>
            <p className="text-xs text-zinc-400">
              Modernization parity records, monthly quota metering, and BYO-LLM configuration.
            </p>
          </div>

          <div
            role="tablist"
            aria-label="Audit dashboard sections"
            className="inline-flex items-center gap-1 rounded-md bg-[#070709] border border-white/[0.08] p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={subTab === "ledger"}
              onClick={() => setSubTab("ledger")}
              className={`h-7 px-3 rounded text-xs font-medium transition-colors ${
                subTab === "ledger"
                  ? "bg-white/[0.08] text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Ledger &amp; ROI
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subTab === "usage"}
              onClick={() => setSubTab("usage")}
              className={`h-7 px-3 rounded text-xs font-medium transition-colors ${
                subTab === "usage"
                  ? "bg-white/[0.08] text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Usage &amp; BYO-LLM
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subTab === "security"}
              onClick={() => setSubTab("security")}
              className={`h-7 px-3 rounded text-xs font-medium transition-colors ${
                subTab === "security"
                  ? "bg-white/[0.08] text-zinc-100"
                  : "text-zinc-400 hover:text-zinc-200"
              }`}
            >
              Security Patch
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={isLoading}
            onClick={() => void loadAuditData()}
            className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-200 transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 text-zinc-400 ${isLoading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>

          <button
            type="button"
            disabled={runs.length === 0}
            onClick={handleDownloadComplianceReport}
            className="h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-xs font-medium text-white transition-colors"
          >
            <Download className="w-3.5 h-3.5" />
            <span>Download Report</span>
          </button>
        </div>
      </section>

      {subTab === "usage" ? (
        <LlmUsagePanel workspaceScopeKey={workspaceScopeKey} />
      ) : subTab === "security" ? (
        <SecurityPatchPanel workspaceScopeKey={workspaceScopeKey} />
      ) : (
        <>
          {errorMsg && (
            <div
              role="alert"
              className="rounded-lg bg-rose-500/10 border border-rose-500/30 px-3.5 py-2.5 text-xs text-rose-300 flex items-center gap-2"
            >
              <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

      {/* 4 KPI Cards */}
      <section
        aria-label="Key parity metrics"
        className="bx-audit-metrics gap-3"
      >
        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-[var(--bx-muted)]">
            <span>Baseline Parity Rate</span>
            <CheckCircle2 className="w-4 h-4 text-[var(--bx-pass)]" />
          </div>
          <div className="text-2xl font-bold text-[var(--bx-ink)] tabular-nums">
            {metrics ? `${metrics.parity_pass_rate}%` : "0.0%"}
          </div>
          <div className="font-mono text-[11px] text-[var(--bx-muted)] tabular-nums">
            {metrics?.total_runs ?? 0} total runs recorded
          </div>
        </div>

        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-[var(--bx-muted)]">
            <span>Valid Citation Accuracy</span>
            <ShieldCheck className="w-4 h-4 text-[var(--bx-signal)]" />
          </div>
          <div className="text-2xl font-bold text-[var(--bx-ink)] tabular-nums">
            {metrics ? `${metrics.citation_accuracy_rate}%` : "0.0%"}
          </div>
          <div className="font-mono text-[11px] text-[var(--bx-muted)]">
            Bounds-checked AST spans
          </div>
        </div>

        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-[var(--bx-muted)]">
            <span>Regressions Caught</span>
            <ShieldAlert className="w-4 h-4 text-[var(--bx-signal)]" />
          </div>
          <div className="text-2xl font-bold text-[var(--bx-ink)] tabular-nums">
            {metrics?.regressions_caught_and_healed ?? 0}
          </div>
          <div className="font-mono text-[11px] text-[var(--bx-muted)] tabular-nums">
            Blocked or self-healed (avg {metrics?.avg_latency_ms ?? 0} ms)
          </div>
        </div>

        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] p-3.5 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-[var(--bx-muted)]">
            <span>Cloud Sync Status</span>
            {gcpConfigured ? (
              <Cloud className="w-4 h-4 text-[var(--bx-pass)]" />
            ) : (
              <Database className="w-4 h-4 text-[var(--bx-signal)]" />
            )}
          </div>
          <div className="text-base font-semibold text-[var(--bx-ink)] pt-1">
            {storageBackend === "gcp_firestore"
              ? "Cloud Firestore + GCS"
              : storageBackend === "postgresql" ? "PostgreSQL Ledger" : "Local SQLite Ledger"}
          </div>
          <div className="font-mono text-[11px] text-[var(--bx-muted)]">
            {gcpConfigured ? "GCP_PROJECT_ID active" : storageBackend === "postgresql" ? "Durable database storage" : "Offline resilient fallback"}
          </div>
        </div>
      </section>

      {/* Executive ROI Summary Row */}
      <section
        aria-label="Executive ROI summary"
        className="grid grid-cols-1 sm:grid-cols-3 gap-3"
      >
        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] px-3.5 py-3 flex items-center justify-between gap-3">
          <div className="space-y-0.5 min-w-0">
            <div className="text-[11px] text-[var(--bx-muted)]">
              Total Engineering Hours Saved
            </div>
            <div className="text-xl font-bold text-[var(--bx-ink)] tabular-nums">
              {roiEstimate ? `${roiEstimate.estimated_manual_hours_saved.toFixed(1)} hrs` : "0.0 hrs"}
            </div>
            <div className="font-mono text-[10px] text-[var(--bx-muted)] tabular-nums">
              {roiEstimate ? `${roiEstimate.total_loc_analyzed} LOC across ${roiEstimate.total_files_analyzed} run(s)` : "Pending audit runs"}
            </div>
          </div>
          <Clock className="w-5 h-5 text-[var(--bx-signal)] shrink-0" />
        </div>

        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] px-3.5 py-3 flex items-center justify-between gap-3">
          <div className="space-y-0.5 min-w-0">
            <div className="text-[11px] text-[var(--bx-muted)]">
              Estimated Engineering Cost Avoided
            </div>
            <div className="text-xl font-bold text-emerald-300 tabular-nums">
              ${roiEstimate ? roiEstimate.estimated_engineering_cost_saved_usd.toLocaleString("en-US", { maximumFractionDigits: 0 }) : "0"}
            </div>
            <div className="font-mono text-[10px] text-[var(--bx-muted)] tabular-nums">
              @${roiEstimate?.hourly_rate_usd ?? 95}/hr blended engineering rate
            </div>
          </div>
          <DollarSign className="w-5 h-5 text-[var(--bx-pass)] shrink-0" />
        </div>

        <div className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] px-3.5 py-3 flex items-center justify-between gap-3">
          <div className="space-y-0.5 min-w-0">
            <div className="text-[11px] text-[var(--bx-muted)]">
              Average Compute Speedup
            </div>
            <div
              className={`text-xl font-bold tabular-nums ${
                roiEstimate && roiEstimate.projected_compute_delta_pct < 0
                  ? "text-emerald-400"
                  : roiEstimate && roiEstimate.projected_compute_delta_pct > 0
                  ? "text-rose-400"
                  : "text-zinc-100"
              }`}
            >
              {!roiEstimate || roiEstimate.telemetry_runs_sampled === 0
                ? "0.0%"
                : roiEstimate.projected_compute_delta_pct < 0
                ? `${Math.abs(roiEstimate.projected_compute_delta_pct).toFixed(1)}% faster`
                : roiEstimate.projected_compute_delta_pct > 0
                ? `+${roiEstimate.projected_compute_delta_pct.toFixed(1)}% delta`
                : "0.0% parity"}
            </div>
            <div className="font-mono text-[10px] text-[var(--bx-muted)] tabular-nums">
              {roiEstimate ? `${roiEstimate.telemetry_runs_sampled} timed parity run(s) sampled` : "Baseline vs modernized telemetry"}
            </div>
          </div>
          <Gauge className="w-5 h-5 text-[var(--bx-signal)] shrink-0" />
        </div>
      </section>

      {/* Filter Bar + Table + Diff/JSON Inspector */}
      <div className="bx-audit-detail gap-3 flex-1 min-h-[340px]">
        {/* Left: Filterable Runs Table */}
        <section className="rounded-lg bg-[#111114] border border-white/[0.08] flex flex-col overflow-hidden min-h-[320px]">
          <div className="p-3 border-b border-white/[0.08] flex flex-wrap items-center gap-2 shrink-0">
            <div className="relative flex-1 min-w-[200px]">
              <Search className="w-3.5 h-3.5 text-zinc-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter by file path, run ID, or runtime..."
                aria-label="Filter audit runs"
                className="h-8 w-full rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 pl-8 pr-2.5 text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
              />
            </div>

            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
              aria-label="Filter by parity status"
              className="h-8 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 text-xs text-zinc-100 transition-colors"
            >
              <option value="ALL">All statuses</option>
              <option value="VERIFIED_PARITY">VERIFIED_PARITY</option>
              <option value="PARITY_FAILED">PARITY_FAILED</option>
              <option value="CITATION_ERROR">CITATION_ERROR</option>
            </select>
          </div>

          <div className="flex-1 overflow-auto">
            {filteredRuns.length === 0 ? (
              <div className="p-8 text-center text-xs text-[var(--bx-muted)]">
                {runs.length === 0
                  ? "No audit runs logged yet. Run a parity check from the Workbench tab."
                  : "No runs match the current filter."}
              </div>
            ) : (
              <table className="w-full text-left border-collapse text-xs">
                <thead className="sticky top-0 bg-[var(--bx-canvas)] border-b border-[var(--bx-border)] text-[11px] text-[var(--bx-muted)] font-mono">
                  <tr>
                    <th className="py-2 px-3 font-medium">File</th>
                    <th className="py-2 px-2 font-medium">Runtime</th>
                    <th className="py-2 px-2 font-medium">Status</th>
                    <th className="py-2 px-2 font-medium text-right">Attempts</th>
                    <th className="py-2 px-3 font-medium text-right">Latency</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--bx-border)]">
                  {filteredRuns.map((run) => {
                    const selected = selectedRun?.run_id === run.run_id;
                    const isVerified =
                      run.status === "VERIFIED_PARITY" && run.parity_verified;
                    return (
                      <tr
                        key={run.run_id}
                        tabIndex={0}
                        aria-selected={selected}
                        onClick={() => setSelectedRun(run)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setSelectedRun(run);
                          }
                        }}
                        className={`cursor-pointer transition-colors focus:outline-none focus-visible:ring-1 focus-visible:ring-[var(--bx-signal)] ${
                          selected
                            ? "bg-[var(--bx-signal)]/10"
                            : "hover:bg-white/[0.03]"
                        }`}
                      >
                        <td className="py-2.5 px-3 font-mono text-[11px] text-[var(--bx-ink)]">
                          <div className="truncate max-w-[200px]" title={run.file_path}>
                            {run.file_path}
                          </div>
                          <div className="text-[10px] text-[var(--bx-muted)]">{run.run_id}</div>
                        </td>
                        <td className="py-2.5 px-2 text-[11px] text-zinc-300">
                          {run.target_runtime}
                        </td>
                        <td className="py-2.5 px-2">
                          <span
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono text-[10px] border ${
                              isVerified
                                ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/35 text-emerald-300"
                                : "bg-[var(--bx-fail)]/10 border-[var(--bx-fail)]/35 text-rose-300"
                            }`}
                          >
                            {isVerified ? (
                              <CheckCircle2 className="w-3 h-3" />
                            ) : (
                              <XCircle className="w-3 h-3" />
                            )}
                            <span>{run.status}</span>
                          </span>
                        </td>
                        <td className="py-2.5 px-2 font-mono text-[11px] text-right tabular-nums text-zinc-300">
                          {run.attempts_used}
                        </td>
                        <td className="py-2.5 px-3 font-mono text-[11px] text-right tabular-nums text-[var(--bx-muted)]">
                          {run.duration_ms.toFixed(0)} ms
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </section>

        {/* Right: Selected Run Diff & JSON Inspector */}
        <section className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] flex flex-col overflow-hidden min-h-[320px]">
          <div className="h-10 px-3 border-b border-[var(--bx-border)] flex items-center justify-between gap-2 shrink-0">
            <span className="font-mono text-xs font-semibold text-[var(--bx-ink)] truncate">
              {selectedRun ? `Run ${selectedRun.run_id}` : "Run inspector"}
            </span>

            <div className="flex items-center rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-0.5">
              <button
                type="button"
                onClick={() => setInspectMode("diff")}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium transition-colors ${
                  inspectMode === "diff"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <FileDiff className="w-3 h-3" />
                <span>Unified diff</span>
              </button>
              <button
                type="button"
                onClick={() => setInspectMode("json")}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium transition-colors ${
                  inspectMode === "json"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <FileJson className="w-3 h-3" />
                <span>Audit JSON</span>
              </button>
            </div>
          </div>

          <pre className="flex-1 p-3.5 bg-[var(--bx-well)] font-mono text-[11px] leading-relaxed overflow-auto">
            {!selectedRun ? (
              <span className="text-[var(--bx-muted)]">
                Select any audit run to inspect its unified diff or JSON compliance record.
              </span>
            ) : inspectMode === "diff" ? (
              selectedDiffLines.map((line, idx) => (
                <div
                  key={idx}
                  className={
                    line.startsWith("+") && !line.startsWith("+++")
                      ? "text-emerald-300"
                      : line.startsWith("-") && !line.startsWith("---")
                      ? "text-rose-300"
                      : "text-zinc-400"
                  }
                >
                  {line}
                </div>
              ))
            ) : (
              <code className="text-zinc-200">{JSON.stringify(selectedRun, null, 2)}</code>
            )}
          </pre>
        </section>
      </div>
        </>
      )}
    </div>
  );
};
