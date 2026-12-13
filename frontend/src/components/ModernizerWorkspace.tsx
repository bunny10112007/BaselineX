import React, { useEffect, useMemo, useRef, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Braces,
  Check,
  CheckCircle2,
  Code2,
  Copy,
  Cpu,
  Database,
  Eye,
  FileCode2,
  FileDiff,
  FlaskConical,
  FolderArchive,
  Gauge,
  GitCompare,
  GitPullRequest,
  Loader2,
  Lock,
  Pencil,
  Play,
  RefreshCw,
  Save,
  ShieldAlert,
  ShieldCheck,
  Shuffle,
  XCircle,
} from "lucide-react";
import type {
  ApplyPatchResponse,
  BatchNodeStatus,
  BatchProgressSummary,
  GitHubConnectionStatus,
  LineCitation,
  ModernizationReport,
  ReadinessStatus,
  RepoFileEntry,
  RepoScanResponse,
  RoiEstimateResponse,
  SecurityFinding,
  VerificationReceipt,
} from "../types/modernize";
import { WORKSPACE_CHANGE_EVENT, apiFetch } from "../types/workspace";
import { EvidencePanel, deriveEvidenceState } from "./EvidencePanel";
import { PrCheckPanel } from "./PrCheckPanel";
import { PrExportModal } from "./PrExportModal";
import { RepoExplorer } from "./RepoExplorer";
import { RepositoryPage } from "./RepositoryPage";

interface ModernizerWorkspaceProps {
  cloudMode?: boolean;
  onOpenSettings?: () => void;
  onRunInTerminal: (cmd: string) => void;
}

type OutputTab = "diff" | "modernized" | "tests" | "trace";
type SourceMode = "inspect" | "edit";
type SampleLang = "py" | "js" | "sql" | "java" | "cs";

const SAMPLE_BUTTONS: ReadonlyArray<{
  lang: SampleLang;
  label: string;
  icon: typeof Code2;
  accent?: boolean;
}> = [
  { lang: "py", label: "Python Legacy Payroll", icon: Code2, accent: true },
  { lang: "js", label: "JS Legacy Invoice", icon: Code2 },
  { lang: "sql", label: "SQL Legacy Billing", icon: Database },
  { lang: "java", label: "Java 8 Legacy Ledger", icon: Braces },
  { lang: "cs", label: ".NET Legacy Tax Service", icon: Cpu },
];

function runtimeForRepoEntry(entry: RepoFileEntry): string {
  if (entry.language === "javascript") return "Node 22 + TypeScript";
  if (entry.language === "java") return "java21";
  if (entry.language === "csharp") return "dotnet8";
  return "Python 3.12";
}

const DEFAULT_POLICY_YAML = `# BaseLineX Policy-as-Code Gate (.baselinex.yml)
max_complexity_increase_pct: 0.0
min_maintainability_score: 65.0
min_type_coverage_pct: 50.0
block_high_severity_sinks: true
require_zero_leaked_secrets: true
`;

function parseSseFrame(rawFrame: string): { event: string; data: unknown } | null {
  let eventName = "message";
  const dataLines: string[] = [];
  for (const line of rawFrame.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }
  if (dataLines.length === 0) return null;
  try {
    return { event: eventName, data: JSON.parse(dataLines.join("\n")) };
  } catch {
    return null;
  }
}

async function parseErrorDetail(res: Response, fallback: string): Promise<string> {
  const raw = await res.text().catch(() => "");
  if (!raw) return fallback;
  try {
    const parsed = JSON.parse(raw) as { detail?: string | Array<{ msg?: string }> };
    if (typeof parsed.detail === "string" && parsed.detail.trim()) {
      return parsed.detail;
    }
    if (Array.isArray(parsed.detail) && parsed.detail[0]?.msg) {
      return parsed.detail[0].msg;
    }
  } catch {
    return raw.slice(0, 220);
  }
  return fallback;
}

export const ModernizerWorkspace: React.FC<ModernizerWorkspaceProps> = ({
  onOpenSettings,
  cloudMode = false,
  onRunInTerminal,
}) => {
  const [filePath, setFilePath] = useState("legacy_payroll_calc.py");
  const [targetRuntime, setTargetRuntime] = useState("Python 3.12");
  const [sampleLang, setSampleLang] = useState<SampleLang>("py");
  const [legacyCode, setLegacyCode] = useState("");
  const [sourceMode, setSourceMode] = useState<SourceMode>("edit");

  const [report, setReport] = useState<ModernizationReport | null>(null);
  const [serverReceipt, setServerReceipt] = useState<VerificationReceipt | null>(null);
  const [receiptLoading, setReceiptLoading] = useState(false);
  const [receiptError, setReceiptError] = useState<string | null>(null);
  const [readiness, setReadiness] = useState<ReadinessStatus | null>(null);
  const [githubConnection, setGithubConnection] = useState<GitHubConnectionStatus | null>(null);
  const [activeTab, setActiveTab] = useState<OutputTab>("diff");
  const [selectedCitation, setSelectedCitation] = useState<LineCitation | null>(null);

  const [isLoadingSample, setIsLoadingSample] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [isApplying, setIsApplying] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [applyStatus, setApplyStatus] = useState<ApplyPatchResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [isPrModalOpen, setIsPrModalOpen] = useState(false);

  const [repoOpen, setRepoOpen] = useState(true);
  const [repositoryStage, setRepositoryStage] = useState(true);
  const [repoScan, setRepoScan] = useState<RepoScanResponse | null>(null);
  const [selectedRepoEntry, setSelectedRepoEntry] = useState<RepoFileEntry | null>(null);
  const [isUploadingZip, setIsUploadingZip] = useState(false);
  const [isImportingGithub, setIsImportingGithub] = useState(false);
  const [zipError, setZipError] = useState<string | null>(null);
  const [batchStatuses, setBatchStatuses] = useState<Record<string, BatchNodeStatus>>({});
  const [batchReports, setBatchReports] = useState<Record<string, ModernizationReport>>({});
  const [isBatchRunning, setIsBatchRunning] = useState(false);
  const [batchSummary, setBatchSummary] = useState<BatchProgressSummary>({
    state: "idle",
    verifiedCount: 0,
    failedCount: 0,
    totalFiles: 0,
  });
  const [policyEnabled, setPolicyEnabled] = useState(false);
  const [policyYaml, setPolicyYaml] = useState(DEFAULT_POLICY_YAML);
  const [roiEstimate, setRoiEstimate] = useState<RoiEstimateResponse | null>(null);
  const [isLoadingRoi, setIsLoadingRoi] = useState(false);

  const lineRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const sampleAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const zipAbortRef = useRef<AbortController | null>(null);
  const githubAbortRef = useRef<AbortController | null>(null);
  const batchAbortRef = useRef<AbortController | null>(null);
  const batchContextRef = useRef<string | null>(null);
  const roiAbortRef = useRef<AbortController | null>(null);
  const activeRepoPathRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  const numberedLines = useMemo(() => legacyCode.split("\n"), [legacyCode]);
  const diffLines = useMemo(
    () => (report ? (report.unified_diff || "No diff lines generated.").split("\n") : []),
    [report]
  );
  const repoFilesMap = useMemo(() => {
    if (!repoScan) return undefined;
    const map: Record<string, string> = {};
    for (const entry of repoScan.files) {
      map[entry.relative_path] = entry.source_code;
    }
    return map;
  }, [repoScan]);

  // Abort in-flight requests and clear timers on unmount
  useEffect(() => {
    return () => {
      sampleAbortRef.current?.abort();
      runAbortRef.current?.abort();
      zipAbortRef.current?.abort();
      githubAbortRef.current?.abort();
      batchAbortRef.current?.abort();
      roiAbortRef.current?.abort();
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  // Load readiness (key mode + runner state) and GitHub connection status
  useEffect(() => {
    let active = true;
    const controller = new AbortController();

    const loadReadinessAndGithub = async () => {
      try {
        const [readinessRes, ghRes] = await Promise.allSettled([
          apiFetch("/api/modernize/readiness", { signal: controller.signal }),
          apiFetch("/api/github/connection", { signal: controller.signal, optionalAuth: true }),
        ]);
        if (!active || controller.signal.aborted) return;
        if (readinessRes.status === "fulfilled" && readinessRes.value.ok) {
          const data = (await readinessRes.value.json()) as ReadinessStatus;
          setReadiness(data);
        }
        if (ghRes.status === "fulfilled") {
          if (ghRes.value.ok) {
            const ghData = (await ghRes.value.json()) as GitHubConnectionStatus;
            setGithubConnection(ghData);
          } else {
            setGithubConnection({ connected: false, login: null });
          }
        }
      } catch {
        // Ignore abort / offline startup errors
      }
    };

    void loadReadinessAndGithub();
    const onWorkspaceChanged = () => {
      void loadReadinessAndGithub();
    };
    window.addEventListener(WORKSPACE_CHANGE_EVENT, onWorkspaceChanged);
    return () => {
      active = false;
      controller.abort();
      window.removeEventListener(WORKSPACE_CHANGE_EVENT, onWorkspaceChanged);
    };
  }, []);

  // Fetch authoritative server receipt whenever report.receipt_id changes
  useEffect(() => {
    const receiptId = report?.receipt_id ?? null;
    if (!receiptId) {
      setServerReceipt(null);
      setReceiptLoading(false);
      setReceiptError(null);
      return;
    }
    const controller = new AbortController();
    setServerReceipt(null);
    setReceiptLoading(true);
    setReceiptError(null);

    void (async () => {
      try {
        const res = await apiFetch(
          `/api/modernize/receipts/${encodeURIComponent(receiptId)}`,
          { signal: controller.signal, optionalAuth: true }
        );
        if (controller.signal.aborted) return;
        if (!res.ok) {
          const detail = await parseErrorDetail(
            res,
            res.status === 401
              ? "Sign in to fetch authoritative server receipt"
              : `Receipt lookup returned HTTP ${res.status}`
          );
          setReceiptError(detail);
          return;
        }
        const data = (await res.json()) as VerificationReceipt;
        setServerReceipt(data);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setReceiptError("Could not load server receipt");
      } finally {
        if (!controller.signal.aborted) {
          setReceiptLoading(false);
        }
      }
    })();

    return () => controller.abort();
  }, [report?.receipt_id]);

  // Smoothly scroll highlighted line span into view when selecting a citation
  useEffect(() => {
    if (!selectedCitation || sourceMode !== "inspect") return;
    const targetLine = lineRefs.current[selectedCitation.start_line];
    if (targetLine) {
      targetLine.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [selectedCitation, sourceMode]);

  const loadSampleModule = async (lang: SampleLang = sampleLang) => {
    sampleAbortRef.current?.abort();
    const controller = new AbortController();
    sampleAbortRef.current = controller;

    setErrorMsg(null);
    setApplyStatus(null);
    setSampleLang(lang);
    setIsLoadingSample(true);
    try {
      const res = await apiFetch(`/api/modernize/sample?lang=${lang}`, {
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Sample load failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as {
        file_path: string;
        legacy_code: string;
        target_runtime: string;
      };
      setFilePath(data.file_path);
      setLegacyCode(data.legacy_code);
      setTargetRuntime(data.target_runtime);
      activeRepoPathRef.current = null;
      setSelectedRepoEntry(null);
      setSourceMode("inspect");
      setReport(null);
      setSelectedCitation(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Cannot reach /api/modernize/sample. Start the FastAPI server with scripts/dev.ps1."
      );
    } finally {
      if (sampleAbortRef.current === controller) {
        setIsLoadingSample(false);
      }
    }
  };

  const fetchRepoRoiEstimate = async (scan: RepoScanResponse) => {
    roiAbortRef.current?.abort();
    const controller = new AbortController();
    roiAbortRef.current = controller;
    setIsLoadingRoi(true);
    setRoiEstimate(null);
    try {
      const res = await apiFetch("/api/audit/roi-estimate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify(scan),
      });
      if (!res.ok) return;
      const data = (await res.json()) as RoiEstimateResponse;
      if (roiAbortRef.current === controller) {
        setRoiEstimate(data);
      }
    } catch {
      // Non-fatal FinOps telemetry fallback
    } finally {
      if (roiAbortRef.current === controller) {
        setIsLoadingRoi(false);
      }
    }
  };

  const applyRepoScanResult = (data: RepoScanResponse) => {
    setRepoScan(data);
    setRepositoryStage(true);

    const initialStatuses: Record<string, BatchNodeStatus> = {};
    for (const entry of data.files) {
      initialStatuses[entry.relative_path] = "queued";
    }
    setBatchStatuses(initialStatuses);
    setBatchReports({});
    setBatchSummary({
      state: "idle",
      verifiedCount: 0,
      failedCount: 0,
      totalFiles: data.total_files,
    });

    if (data.files.length > 0) {
      handleSelectRepoFile(data.files[0], {});
      void fetchRepoRoiEstimate(data);
    } else {
      setSelectedRepoEntry(null);
      activeRepoPathRef.current = null;
      setRoiEstimate(null);
    }
  };

  const handleUploadZip = async (file: File) => {
    zipAbortRef.current?.abort();
    githubAbortRef.current?.abort();
    batchAbortRef.current?.abort();
    const controller = new AbortController();
    zipAbortRef.current = controller;

    setZipError(null);
    setErrorMsg(null);
    setIsUploadingZip(true);
    setIsBatchRunning(false);
    setBatchSummary((prev) =>
      prev.state === "running" ? { ...prev, state: "stopped", activeFile: undefined } : prev
    );
    setRepoOpen(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      const res = await apiFetch("/api/modernize/upload-zip", {
        method: "POST",
        body: formData,
        signal: controller.signal,
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Archive scan failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as RepoScanResponse;
      applyRepoScanResult(data);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setZipError(
        err instanceof Error
          ? err.message
          : "Cannot reach /api/modernize/upload-zip. Check that FastAPI is running on port 8000."
      );
    } finally {
      if (zipAbortRef.current === controller) {
        setIsUploadingZip(false);
      }
    }
  };

  const handleImportGithub = async (repoUrl: string, branch?: string) => {
    githubAbortRef.current?.abort();
    zipAbortRef.current?.abort();
    batchAbortRef.current?.abort();
    const controller = new AbortController();
    githubAbortRef.current = controller;

    setZipError(null);
    setErrorMsg(null);
    setIsImportingGithub(true);
    setIsBatchRunning(false);
    setBatchSummary((prev) =>
      prev.state === "running" ? { ...prev, state: "stopped", activeFile: undefined } : prev
    );
    setRepoOpen(true);
    try {
      const res = await apiFetch("/api/modernize/import-github", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          repo_url: repoUrl.trim(),
          branch: branch?.trim() || null,
        }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `GitHub import failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as RepoScanResponse;
      applyRepoScanResult(data);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setZipError(
        err instanceof Error
          ? err.message
          : "Cannot reach /api/modernize/import-github. Check that FastAPI is running on port 8000."
      );
    } finally {
      if (githubAbortRef.current === controller) {
        setIsImportingGithub(false);
      }
    }
  };

  const handleSelectRepoFile = (
    entry: RepoFileEntry,
    reportsOverride?: Record<string, ModernizationReport>
  ) => {
    setErrorMsg(null);
    setApplyStatus(null);
    setSelectedRepoEntry(entry);
    activeRepoPathRef.current = entry.relative_path;
    setFilePath(entry.relative_path);
    setLegacyCode(entry.source_code);
    setTargetRuntime(runtimeForRepoEntry(entry));
    setSourceMode("inspect");

    const cachedReport = (reportsOverride ?? batchReports)[entry.relative_path] ?? null;
    setReport(cachedReport);
    setSelectedCitation(cachedReport ? (cachedReport.valid_citations[0] ?? null) : null);
    if (cachedReport) {
      setActiveTab("diff");
    }
  };

  const handleClearRepo = () => {
    batchAbortRef.current?.abort();
    batchAbortRef.current = null;
    roiAbortRef.current?.abort();
    roiAbortRef.current = null;
    activeRepoPathRef.current = null;
    setIsBatchRunning(false);
    setRepoScan(null);
    setSelectedRepoEntry(null);
    setRoiEstimate(null);
    setIsLoadingRoi(false);
    setBatchStatuses({});
    setBatchReports({});
    setBatchSummary({ state: "idle", verifiedCount: 0, failedCount: 0, totalFiles: 0 });
    setZipError(null);
  };

  const handleStopBatch = () => {
    batchAbortRef.current?.abort();
    batchAbortRef.current = null;
    setIsBatchRunning(false);
    setBatchStatuses((prev) => {
      const next: Record<string, BatchNodeStatus> = {};
      for (const [key, val] of Object.entries(prev)) {
        next[key] = val === "verifying" ? "queued" : val;
      }
      return next;
    });
    setBatchSummary((prev) => ({
      ...prev,
      state: "stopped",
      activeFile: undefined,
    }));
  };

  const handleStartBatch = async () => {
    if (!repoScan || repoScan.files.length === 0 || isBatchRunning) return;
    if (cloudMode && readiness && !readiness.runner_ready) {
      setErrorMsg("Repository execution needs a dedicated runner. Ask the workspace administrator to configure its HTTPS URL and service token.");
      return;
    }
    batchAbortRef.current?.abort();
    const controller = new AbortController();
    batchAbortRef.current = controller;

    setErrorMsg(null);
    setApplyStatus(null);
    setIsBatchRunning(true);

    const batchContext = JSON.stringify({
      files: repoScan.files.map(entry => [entry.relative_path, entry.source_code, runtimeForRepoEntry(entry)]),
      policy: policyEnabled ? policyYaml : null,
    });
    const resuming = ["paused", "error", "stopped"].includes(batchSummary.state) && batchContextRef.current === batchContext;
    batchContextRef.current = batchContext;
    const preservedReports: Record<string, ModernizationReport> = {};
    if (resuming) {
      for (const entry of repoScan.files) {
        const previous = batchReports[entry.relative_path];
        if (previous?.status === "VERIFIED_PARITY" && previous.parity.parity_verified &&
            previous.target_runtime === runtimeForRepoEntry(entry) &&
            (previous.policy_evaluation?.passed ?? true)) {
          preservedReports[entry.relative_path] = previous;
        }
      }
    }
    const pendingFiles = repoScan.files.filter(entry => !preservedReports[entry.relative_path]);
    const preservedCount = Object.keys(preservedReports).length;
    if (pendingFiles.length === 0) {
      batchAbortRef.current = null;
      setIsBatchRunning(false);
      setBatchSummary({ state: "finished", verifiedCount: preservedCount, failedCount: 0, totalFiles: repoScan.files.length });
      return;
    }
    const queuedStatuses: Record<string, BatchNodeStatus> = {};
    for (const entry of repoScan.files) {
      queuedStatuses[entry.relative_path] = preservedReports[entry.relative_path] ? "VERIFIED_PARITY" : "queued";
    }
    setBatchStatuses(queuedStatuses);
    setBatchReports(preservedReports);
    setBatchSummary({
      state: "running",
      verifiedCount: preservedCount,
      failedCount: 0,
      totalFiles: repoScan.total_files,
      activeFile: pendingFiles[0]?.relative_path,
    });

    const reportsMap: Record<string, ModernizationReport> = { ...preservedReports };
    let verified = preservedCount;
    let failed = 0;

    const processEvent = (eventName: string, payload: Record<string, unknown>) => {
      if (eventName === "file_started") {
        const rel = String(payload.relative_path ?? "");
        setBatchStatuses((prev) => ({ ...prev, [rel]: "verifying" }));
        setBatchSummary((prev) => ({ ...prev, activeFile: rel }));
        return;
      }
      if (eventName === "file_completed") {
        const rel = String(payload.relative_path ?? "");
        const completedReport = payload.report as ModernizationReport;
        const status = String(payload.status ?? "PARITY_FAILED");
        const parityVerified = Boolean(payload.parity_verified);
        const policyPassed = payload.policy_passed === undefined ? true : Boolean(payload.policy_passed);
        const attemptsUsed = Number(payload.attempts_used ?? 1);
        const nodeStatus: BatchNodeStatus =
          !parityVerified || status !== "VERIFIED_PARITY" || !policyPassed
            ? "PARITY_FAILED"
            : attemptsUsed > 1
            ? "SELF_HEALED"
            : "VERIFIED_PARITY";

        reportsMap[rel] = completedReport;
        if (nodeStatus === "PARITY_FAILED") {
          failed += 1;
        } else {
          verified += 1;
        }

        setBatchReports((prev) => ({ ...prev, [rel]: completedReport }));
        setBatchStatuses((prev) => ({ ...prev, [rel]: nodeStatus }));
        setBatchSummary((prev) => ({
          ...prev,
          verifiedCount: verified,
          failedCount: failed,
        }));

        if (activeRepoPathRef.current === rel) {
          setReport(completedReport);
          setSelectedCitation(completedReport.valid_citations[0] ?? null);
          setSourceMode("inspect");
          setActiveTab("diff");
        }
        return;
      }
      if (eventName === "batch_paused") {
        const pausedRel = String(payload.relative_path ?? "");
        const detail = typeof payload.detail === "string" ? payload.detail : undefined;
        if (detail) {
          setErrorMsg(detail);
          setBatchStatuses(prev => ({ ...prev, [pausedRel]: "queued" }));
        }
        setBatchSummary({
          state: "paused",
          verifiedCount: preservedCount + Number(payload.verified_count ?? (verified - preservedCount)),
          failedCount: Number(payload.failed_count ?? failed),
          totalFiles: repoScan.files.length,
          pausedOn: pausedRel,
          errorMessage: detail,
        });
        const failedEntry = repoScan.files.find((f) => f.relative_path === pausedRel);
        if (failedEntry) {
          handleSelectRepoFile(failedEntry, reportsMap);
        }
        return;
      }
      if (eventName === "batch_finished") {
        setBatchSummary({
          state: "finished",
          verifiedCount: preservedCount + Number(payload.verified_count ?? (verified - preservedCount)),
          failedCount: Number(payload.failed_count ?? failed),
          totalFiles: repoScan.files.length,
        });
      }
    };

    try {
      const res = await apiFetch("/api/modernize/batch-stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          files: pendingFiles.map((entry) => ({
            relative_path: entry.relative_path,
            source_code: entry.source_code,
            target_runtime: runtimeForRepoEntry(entry),
          })),
          stop_on_failure: true,
          repo_files: repoFilesMap,
          policy_yaml: policyEnabled ? policyYaml : undefined,
        }),
      });
      if (!res.ok || !res.body) {
        throw new Error(await parseErrorDetail(res, `Batch stream failed (HTTP ${res.status}).`));
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (value) {
          buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, "\n");
          let boundary = buffer.indexOf("\n\n");
          while (boundary !== -1) {
            const rawFrame = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const parsed = parseSseFrame(rawFrame);
            if (parsed && typeof parsed.data === "object" && parsed.data !== null) {
              processEvent(parsed.event, parsed.data as Record<string, unknown>);
            }
            boundary = buffer.indexOf("\n\n");
          }
        }
        if (done) break;
      }

      const tail = (buffer + decoder.decode()).replace(/\r\n/g, "\n").trim();
      if (tail) {
        const parsed = parseSseFrame(tail);
        if (parsed && typeof parsed.data === "object" && parsed.data !== null) {
          processEvent(parsed.event, parsed.data as Record<string, unknown>);
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      const msg =
        err instanceof Error
          ? err.message
          : "Batch stream interrupted while contacting /api/modernize/batch-stream.";
      setErrorMsg(msg);
      setBatchSummary((prev) => ({
        ...prev,
        state: "error",
        errorMessage: msg,
      }));
    } finally {
      if (batchAbortRef.current === controller) {
        batchAbortRef.current = null;
        setIsBatchRunning(false);
      }
    }
  };

  const runModernize = async () => {
    if (!legacyCode.trim() || isRunning) return;
    // A manually edited single-file run must not be reused as evidence for the
    // unchanged repository snapshot on a later queue resume.
    batchContextRef.current = null;
    const publicCompiler = targetRuntime === "Python 3.14";
    if (publicCompiler && !window.confirm("Run PUBLIC, non-sensitive code with OnlineCompiler.io? Source and output may be retained for 365 days. Never submit private repositories, personal data or credentials. Python 3.14 stdout and pytest only; no fuzzing or tracing.")) return;
    runAbortRef.current?.abort();
    const controller = new AbortController();
    runAbortRef.current = controller;

    setErrorMsg(null);
    setApplyStatus(null);
    setIsRunning(true);
    try {
      const targetPath = filePath.trim() || "module.py";
      const res = await apiFetch("/api/modernize/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          file_path: targetPath,
          legacy_code: legacyCode,
          target_runtime: targetRuntime,
          allow_public_compiler: publicCompiler,
          repo_files: selectedRepoEntry && repoFilesMap ? repoFilesMap : undefined,
          policy_yaml: policyEnabled ? policyYaml : undefined,
        }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Parity check failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as ModernizationReport;
      setReport(data);
      setSelectedCitation(data.valid_citations[0] ?? null);
      setSourceMode("inspect");
      setActiveTab("diff");

      if (selectedRepoEntry && selectedRepoEntry.relative_path === targetPath) {
        const policyOk = data.policy_evaluation ? data.policy_evaluation.passed : true;
        const nodeStatus: BatchNodeStatus =
          !data.parity.parity_verified || data.status !== "VERIFIED_PARITY" || !policyOk
            ? "PARITY_FAILED"
            : data.attempts.length > 1
            ? "SELF_HEALED"
            : "VERIFIED_PARITY";
        setBatchReports((prev) => ({ ...prev, [selectedRepoEntry.relative_path]: data }));
        setBatchStatuses((prev) => ({ ...prev, [selectedRepoEntry.relative_path]: nodeStatus }));
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Cannot reach /api/modernize/run. Check that FastAPI is running on port 8000."
      );
    } finally {
      if (runAbortRef.current === controller) {
        setIsRunning(false);
      }
    }
  };

  const isVerifiedParity =
    report !== null &&
    report.status === "VERIFIED_PARITY" &&
    report.parity.parity_verified;
  const evidence = deriveEvidenceState(report, serverReceipt);
  const trustedVerifiedPass = evidence?.trustedPass ?? false;
  const policyEval = report?.policy_evaluation ?? null;
  const policyFailed = policyEval !== null && !policyEval.passed;
  const canApplyPatch = trustedVerifiedPass && !policyFailed && !cloudMode;

  const handleApplyPatch = async () => {
    if (cloudMode || !canApplyPatch || !report || isApplying) return;
    setErrorMsg(null);
    setIsApplying(true);
    try {
      const res = await apiFetch("/api/modernize/apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_path: report.file_path,
          modernized_code: report.modernized_code,
          policy_evaluation: policyEval,
        }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Patch apply failed (HTTP ${res.status}).`));
      }
      const applied = (await res.json()) as ApplyPatchResponse;
      setApplyStatus(applied);
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? err.message
          : "Cannot apply patch. Verify target path is inside the workspace."
      );
    } finally {
      setIsApplying(false);
    }
  };

  const handleCopyCode = async () => {
    if (!report) return;
    const textToCopy =
      activeTab === "diff"
        ? report.unified_diff || "No diff lines generated."
        : activeTab === "tests"
        ? report.characterization_tests
        : report.modernized_code;
    try {
      await navigator.clipboard.writeText(textToCopy);
      setCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        copyTimerRef.current = null;
      }, 1600);
    } catch {
      setErrorMsg("Clipboard write blocked by browser permissions. Copy directly from the Modernized tab.");
    }
  };

  const canInspect = legacyCode.trim().length > 0;
  const executionUnavailable = cloudMode && !!readiness && (targetRuntime === "Python 3.14" ? !readiness.public_compiler_configured : !readiness.runner_ready);
  const selfHealed =
    report !== null &&
    report.attempts.length === 2 &&
    !report.attempts[0].parity_verified &&
    report.attempts[1].parity_verified;
  const secretsRedacted = report?.secrets_redacted_count ?? 0;
  const dangerousSinks: SecurityFinding[] = (report?.security_findings ?? []).filter(
    (finding) => finding.category === "dangerous_sink"
  );
  const baselineMs = report?.parity.baseline_duration_ms ?? 0;
  const modernizedMs = report?.parity.modernized_duration_ms ?? 0;
  const baselineKb = report?.parity.baseline_peak_kb ?? 0;
  const modernizedKb = report?.parity.modernized_peak_kb ?? 0;
  const hasTelemetry = baselineMs > 0 || modernizedMs > 0 || baselineKb > 0 || modernizedKb > 0;
  const scorecard = report?.quality_scorecard ?? null;

  if (repositoryStage) {
    return <RepositoryPage
      scan={repoScan}
      selected={selectedRepoEntry}
      busy={isUploadingZip || isImportingGithub}
      error={zipError}
      statuses={batchStatuses}
      onUpload={handleUploadZip}
      onImport={handleImportGithub}
      onSelect={handleSelectRepoFile}
      onClear={handleClearRepo}
      onContinue={() => setRepositoryStage(false)}
    />;
  }

  return (
    <div className="bx-verification-page flex-1 min-h-0 overflow-y-auto p-3.5 space-y-3 bg-bx-canvas">
      <button type="button" className="rs-return" disabled={isRunning || isBatchRunning} onClick={() => setRepositoryStage(true)}>
        <FolderArchive size={15} /> Back to {repoScan ? "repository map" : "repository import"}
      </button>
      {/* Control Strip */}
      <section
        aria-label="Modernization controls"
        className="rounded-lg bg-bx-panel border border-white/[0.08] px-3 py-2 flex flex-wrap items-center justify-between gap-2.5"
      >
        <div className="flex flex-wrap items-center gap-2 flex-1 min-w-[240px]">
          <FileCode2 className="w-4 h-4 text-brand-400 shrink-0" />
          <label htmlFor="bx-file-path" className="sr-only">
            Target file path
          </label>
          <input
            id="bx-file-path"
            type="text"
            value={filePath}
            onChange={(e) => setFilePath(e.target.value)}
            placeholder="legacy_payroll_calc.py"
            className="h-8 w-52 max-w-full rounded-md bg-bx-well border border-white/[0.08] hover:border-white/[0.15] focus:border-brand-500 px-2.5 font-mono text-xs text-bx-ink placeholder:text-bx-subtle transition-colors"
          />
          <label htmlFor="bx-runtime" className="sr-only">
            Target runtime
          </label>
          <select
            id="bx-runtime"
            value={targetRuntime}
            onChange={(e) => setTargetRuntime(e.target.value)}
            className="h-8 rounded-md bg-bx-well border border-white/[0.08] hover:border-white/[0.15] focus:border-brand-500 px-2.5 text-xs text-bx-ink transition-colors"
          >
            <option value="Python 3.12">Python 3.12</option>
            <option value="Python 3.13">Python 3.13</option>
            <option value="Python 3.14">Python 3.14 (public compiler)</option>
            <option value="Node 22 + TypeScript">Node 22 + TypeScript</option>
            <option value="PostgreSQL 16">PostgreSQL 16</option>
            <option value="java21">Java 21 (java21)</option>
            <option value="dotnet8">.NET 8 (dotnet8)</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {readiness && (
            <span
              title={`Provider: ${readiness.provider} (${readiness.model})`}
              className={`h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md border font-mono text-[11px] ${
                readiness.key_mode === "byo_request_key"
                  ? "bg-brand-500/10 border-brand-500/35 text-brand-300"
                  : readiness.key_mode === "operator_provided"
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                  : "bg-amber-500/10 border-amber-500/35 text-amber-300"
              }`}
            >
              <span>{readiness.key_mode_label}</span>
            </span>
          )}

          <button
            type="button"
            onClick={() => setRepoOpen((v) => !v)}
            aria-expanded={repoOpen}
            className={`h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md border text-xs font-medium transition-colors ${
              repoOpen
                ? "bg-brand-500/15 border-brand-500/40 text-bx-ink"
                : "bg-bx-well border-white/[0.08] hover:border-white/[0.15] text-bx-muted hover:text-bx-ink"
            }`}
          >
            <FolderArchive className="w-3.5 h-3.5 text-brand-400" />
            <span>Repo scanner</span>
          </button>

          <button
            type="button"
            disabled={isRunning || !canInspect || executionUnavailable}
            onClick={() => void runModernize()}
            className="h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-brand-500 hover:bg-brand-400 disabled:opacity-40 text-xs font-medium text-bx-on-accent transition-colors"
          >
            {isRunning ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Checking parity...</span>
              </>
            ) : (
              <>
                <Play className="w-3.5 h-3.5 fill-current" />
                <span>Run parity check</span>
              </>
            )}
          </button>
        </div>
      </section>

      {readiness && (!readiness.runner_ready || readiness.warnings.length > 0) && (
        <div
          role="status"
          aria-label="Provider and runner readiness"
          className={`rounded-lg border px-3.5 py-2 text-xs flex flex-wrap items-start gap-2.5 ${
            !readiness.runner_ready
              ? "bg-rose-500/10 border-rose-500/35 text-rose-200"
              : "bg-amber-500/10 border-amber-500/30 text-amber-200"
          }`}
        >
          <AlertTriangle
            className={`w-4 h-4 shrink-0 mt-0.5 ${
              !readiness.runner_ready ? "text-rose-400" : "text-amber-400"
            }`}
          />
          <div className="space-y-0.5">
            <div className="font-semibold">
              {!readiness.runner_ready
                ? "Execution runner setup required"
                : `Key mode: ${readiness.key_mode_label}`}
            </div>
            {!readiness.runner_ready && (
              <p className="text-[11px] opacity-90">
                The AI key generates code. Running code requires a separate execution service configured by the workspace administrator.
              </p>
            )}
            {onOpenSettings && <button type="button" className="mt-2 underline underline-offset-4" onClick={onOpenSettings}>Open AI &amp; GitHub settings</button>}
            {readiness.warnings.map((warn, idx) => (
              <div key={idx} className="text-[11px] opacity-90">
                {warn}
              </div>
            ))}
          </div>
        </div>
      )}

      {errorMsg && (
        <div
          role="alert"
          className="rounded-lg bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 px-3.5 py-2.5 text-xs text-rose-200 flex items-center gap-2.5"
        >
          <ShieldAlert className="w-4 h-4 text-[var(--bx-fail)] shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Main Body: Optional Repo Explorer + Split Source & Parity Workbench */}
      <div className="bx-editor-layout flex gap-3 w-full">
        {repoOpen && (
          <RepoExplorer
            repoScan={repoScan}
            selectedPath={selectedRepoEntry?.relative_path ?? null}
            isUploading={isUploadingZip}
            isImportingGithub={isImportingGithub}
            uploadError={zipError}
            batchStatuses={batchStatuses}
            batchSummary={batchSummary}
            isBatchRunning={isBatchRunning}
            policyEnabled={policyEnabled}
            policyYaml={policyYaml}
            roiEstimate={roiEstimate}
            isLoadingRoi={isLoadingRoi}
            onUploadZip={handleUploadZip}
            onImportGithub={handleImportGithub}
            onSelectFile={(entry) => handleSelectRepoFile(entry)}
            onClearRepo={handleClearRepo}
            onStartBatch={() => void handleStartBatch()}
            onStopBatch={handleStopBatch}
            onTogglePolicy={setPolicyEnabled}
            onChangePolicyYaml={setPolicyYaml}
            onResetPolicyYaml={() => setPolicyYaml(DEFAULT_POLICY_YAML)}
          />
        )}

        <div className="bx-editor-grid gap-3 flex-auto min-w-0">
          {/* Left Pane: Unified Source Editor / Line-Numbered Citation Inspector */}
          <section className="rounded-lg bg-bx-panel border border-white/[0.08] flex flex-col overflow-hidden h-[clamp(500px,64vh,680px)]">
            <div className="border-b border-white/[0.08] shrink-0">
              <div className="min-h-[40px] px-3.5 py-1.5 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2.5 min-w-0">
                  <span className="text-xs font-semibold text-bx-ink whitespace-nowrap">
                    Legacy source
                  </span>
                  <span className="font-mono text-[11px] text-bx-subtle tabular-nums whitespace-nowrap">
                    {canInspect ? `${numberedLines.length} lines` : "empty"}
                  </span>
                  {selectedRepoEntry && (
                    <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-white/[0.05] text-bx-soft border border-white/[0.08] tabular-nums whitespace-nowrap">
                      risk {selectedRepoEntry.risk_score}
                    </span>
                  )}
                  {selectedCitation && sourceMode === "inspect" && (
                    <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-brand-500/15 text-brand-300 border border-brand-500/30 tabular-nums whitespace-nowrap">
                      L{selectedCitation.start_line}-L{selectedCitation.end_line}
                    </span>
                  )}
                </div>

                <div className="flex items-center rounded-md bg-bx-well border border-white/[0.08] p-0.5 shrink-0">
                  <button
                    type="button"
                    disabled={!canInspect}
                    onClick={() => setSourceMode("inspect")}
                    className={`inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium whitespace-nowrap transition-colors disabled:opacity-40 ${
                      sourceMode === "inspect"
                        ? "bg-bx-panel text-bx-ink"
                        : "text-bx-muted hover:text-bx-ink"
                    }`}
                  >
                    <Eye className="w-3 h-3 shrink-0" />
                    <span>Inspect lines</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setSourceMode("edit")}
                    className={`inline-flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium whitespace-nowrap transition-colors ${
                      sourceMode === "edit"
                        ? "bg-bx-panel text-bx-ink"
                        : "text-bx-muted hover:text-bx-ink"
                    }`}
                  >
                    <Pencil className="w-3 h-3 shrink-0" />
                    <span>Edit source</span>
                  </button>
                </div>
              </div>

              {/* Quick-Load Sample Toolbar */}
              <div
                role="group"
                aria-label="Load sample module"
                className="px-3 py-1.5 border-t border-white/[0.08] bg-bx-well flex flex-wrap items-center gap-1.5"
              >
                <span className="text-[11px] font-mono text-bx-subtle whitespace-nowrap mr-0.5">
                  Samples:
                </span>
                {SAMPLE_BUTTONS.map((item) => {
                  const Icon = item.icon;
                  const isActive = sampleLang === item.lang && canInspect;
                  const isSpinning = isLoadingSample && sampleLang === item.lang;
                  return (
                    <button
                      key={item.lang}
                      type="button"
                      disabled={isLoadingSample || isRunning}
                      onClick={() => void loadSampleModule(item.lang)}
                      className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[11px] font-medium whitespace-nowrap transition-colors disabled:opacity-50 ${
                        isActive
                          ? "bg-bx-panel border-white/[0.15] text-bx-ink"
                          : "bg-bx-panel/60 border-white/[0.08] hover:border-white/[0.15] text-bx-muted hover:text-bx-ink"
                      }`}
                    >
                      {isSpinning ? (
                        <Loader2 className="w-3 h-3 animate-spin text-brand-400 shrink-0" />
                      ) : (
                        <Icon
                          className={`w-3 h-3 shrink-0 ${
                            item.accent || isActive ? "text-brand-400" : "text-bx-muted"
                          }`}
                        />
                      )}
                      <span>{item.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>

          {selectedRepoEntry && (
            <div className="px-3.5 py-1.5 border-b border-white/[0.08] bg-bx-canvas flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-bx-muted shrink-0">
              <span className="truncate">
                {selectedRepoEntry.dependencies.length > 0
                  ? `deps: ${selectedRepoEntry.dependencies.join(", ")}`
                  : "deps: none (leaf module)"}
              </span>
              <span className="tabular-nums text-bx-muted">
                order #{selectedRepoEntry.modernization_order}
              </span>
            </div>
          )}

          {sourceMode === "edit" || !canInspect ? (
            <textarea
              value={legacyCode}
              onChange={(e) => {
                setLegacyCode(e.target.value);
                if (report) setReport(null);
                if (selectedCitation) setSelectedCitation(null);
                if (applyStatus) setApplyStatus(null);
              }}
              placeholder="Paste legacy Python, JavaScript, SQL, Java, or C#/.NET code here, or load a sample module above."
              className="flex-1 min-h-0 w-full bg-bx-well p-3.5 font-mono text-xs leading-6 text-bx-ink placeholder:text-bx-subtle focus:outline-none resize-none"
              spellCheck={false}
              aria-label="Legacy source editor"
            />
          ) : (
            <div className="flex-1 min-h-0 overflow-y-auto bg-bx-well p-2.5 font-mono text-xs leading-6">
              {numberedLines.map((line, i) => {
                const lineNum = i + 1;
                const isHighlighted =
                  selectedCitation !== null &&
                  lineNum >= selectedCitation.start_line &&
                  lineNum <= selectedCitation.end_line;
                return (
                  <div
                    key={lineNum}
                    ref={(el) => {
                      lineRefs.current[lineNum] = el;
                    }}
                    className={`flex gap-3 px-2 rounded transition-colors ${
                      isHighlighted
                        ? "bg-[var(--bx-signal)]/15 border-l-2 border-[var(--bx-signal)] text-[var(--bx-ink)]"
                        : "border-l-2 border-transparent text-bx-muted"
                    }`}
                  >
                    <span
                      className={`w-11 text-right select-none shrink-0 tabular-nums ${
                        isHighlighted ? "text-[var(--bx-signal)] font-semibold" : "text-bx-subtle"
                      }`}
                    >
                      L{String(lineNum).padStart(4, "0")}
                    </span>
                    <span className="whitespace-pre overflow-x-auto">{line || " "}</span>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {/* Right Pane: Parity Gate, Self-Heal Timeline, Diff / Code / Tests & Apply Patch */}
        <section className="rounded-lg bg-bx-panel border border-white/[0.08] flex flex-col overflow-hidden min-h-[clamp(500px,64vh,680px)]">
          {!report ? (
            <div className="flex flex-col flex-1 min-h-0">
              <EvidencePanel
                isRunning={isRunning}
                report={null}
                receipt={null}
                receiptLoading={false}
                receiptError={null}
                githubConnection={githubConnection}
                onOpenPrModal={() => setIsPrModalOpen(true)}
              />
              <div className="flex-1 flex flex-col items-start justify-center p-8 max-w-md mx-auto gap-3">
                <div className="w-9 h-9 rounded-md bg-bx-well border border-white/[0.08] flex items-center justify-center">
                  <ShieldCheck className="w-5 h-5 text-brand-400" />
                </div>
                <h2 className="text-base font-semibold text-bx-ink tracking-tight">
                  Verify before you merge
                </h2>
                <p className="text-xs leading-relaxed text-bx-muted">
                  BaseLineX numbers every source line, verifies citations stay within file bounds,
                  executes legacy and modernized modules side-by-side, and runs a second self-heal
                  pass automatically if Attempt 1 drifts. Pick a sample in the Legacy source toolbar
                  or paste your own code, then run a parity check.
                </p>
              </div>
            </div>
          ) : (
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ duration: 0.18, ease: "easeOut" }}
              className="flex flex-col flex-1 min-h-0"
            >
              {/* Parity Verdict Header */}
              <div
                className={`px-3.5 py-2.5 border-b border-[var(--bx-border)] flex flex-wrap items-center justify-between gap-2 shrink-0 ${
                  trustedVerifiedPass
                    ? "bg-[var(--bx-pass)]/10"
                    : isVerifiedParity
                    ? "bg-amber-500/10"
                    : "bg-[var(--bx-fail)]/10"
                }`}
              >
                <div className="flex items-center gap-2 text-xs font-semibold">
                  {trustedVerifiedPass ? (
                    <>
                      <CheckCircle2 className="w-4 h-4 text-[var(--bx-pass)] shrink-0" />
                      <span className="text-emerald-200">
                        {selfHealed
                          ? "Parity verified after Attempt 2 self-heal"
                          : "Parity verified (100% stdout match)"}
                      </span>
                    </>
                  ) : isVerifiedParity ? (
                    <>
                      <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
                      <span className="text-amber-200">
                        UNVERIFIED REVIEW DRAFT ({evidence?.verificationScope ?? "insufficient"} ·{" "}
                        {evidence?.casesPassed ?? 0}/{evidence?.casesRun ?? 0} cases)
                      </span>
                    </>
                  ) : (
                    <>
                      <AlertTriangle className="w-4 h-4 text-[var(--bx-fail)] shrink-0" />
                      <span className="text-rose-200">
                        Parity check failed ({report.status}) — write blocked
                      </span>
                    </>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {report.parity.fuzz_summary && report.parity.fuzz_summary.fuzz_cases_run > 0 && (
                    <span
                      title={
                        report.parity.fuzz_summary.fuzz_mismatches.length === 0
                          ? "All deterministic boundary fuzz cases matched legacy output."
                          : report.parity.fuzz_summary.fuzz_mismatches
                              .map(
                                (m) =>
                                  `${m.function_name}${m.inputs_repr}: legacy=${m.legacy_output} != modern=${m.modernized_output}`
                              )
                              .join(" | ")
                      }
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border font-mono text-[11px] tabular-nums ${
                        report.parity.fuzz_summary.fuzz_mismatches.length === 0
                          ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                          : "bg-rose-500/10 border-rose-500/35 text-rose-300"
                      }`}
                    >
                      <Shuffle className="w-3 h-3 shrink-0" />
                      <span>
                        {report.parity.fuzz_summary.fuzz_mismatches.length === 0
                          ? `${report.parity.fuzz_summary.fuzz_cases_passed}/${report.parity.fuzz_summary.fuzz_cases_run} boundary cases passed`
                          : `${report.parity.fuzz_summary.fuzz_mismatches.length} fuzz mismatch(es) (${report.parity.fuzz_summary.fuzz_cases_passed}/${report.parity.fuzz_summary.fuzz_cases_run})`}
                      </span>
                    </span>
                  )}
                  <span
                    title="Secrets detected before Gemini handoff are replaced locally with placeholders and restored only inside the parity sandbox."
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 font-mono text-[11px] text-emerald-300 tabular-nums"
                  >
                    <Lock className="w-3 h-3 shrink-0" />
                    <span>0 secrets leaked · {secretsRedacted} redacted</span>
                  </span>
                  <span className="font-mono text-[11px] text-[var(--bx-muted)]">
                    {report.parity.runner_backend}
                  </span>
                </div>
              </div>

              {/* Compact Evidence Panel */}
              <EvidencePanel
                isRunning={isRunning}
                report={report}
                receipt={serverReceipt}
                receiptLoading={receiptLoading}
                receiptError={receiptError}
                githubConnection={githubConnection}
                onOpenPrModal={() => setIsPrModalOpen(true)}
              />

              {/* Policy-as-Code Compliance Gate Banner */}
              {policyEval && (
                <div
                  aria-label="Policy compliance evaluation"
                  className={`px-3.5 py-2 border-b border-[var(--bx-border)] flex flex-col gap-1.5 shrink-0 text-[11px] ${
                    policyEval.passed ? "bg-[var(--bx-pass)]/5" : "bg-[var(--bx-fail)]/10"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 font-semibold">
                      {policyEval.passed ? (
                        <>
                          <ShieldCheck className="w-3.5 h-3.5 text-[var(--bx-pass)] shrink-0" />
                          <span className="text-emerald-300">
                            Policy Gate Passed (.baselinex.yml)
                          </span>
                        </>
                      ) : (
                        <>
                          <ShieldAlert className="w-3.5 h-3.5 text-[var(--bx-fail)] shrink-0" />
                          <span className="text-rose-200">
                            Policy Gate Blocked ({policyEval.violations.length} violation(s)) — resolve before applying
                          </span>
                        </>
                      )}
                    </span>
                    {policyEval.violations.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5 font-mono">
                        {policyEval.violations.map((v, idx) => (
                          <span
                            key={`${v.rule}-${idx}`}
                            title={v.message}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-500/15 border border-rose-500/40 text-rose-200 text-[10px]"
                          >
                            <span>{v.rule}</span>
                            {v.actual && <span className="text-rose-300">({v.actual} vs {v.threshold})</span>}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                  {!policyEval.passed && (
                    <ul className="space-y-0.5 text-[11px] text-rose-200/90 font-mono">
                      {policyEval.violations.map((v, idx) => (
                        <li key={idx}>{v.message}</li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {/* Performance Delta, Quality Scorecard & Dangerous Sink Security Strip */}
              {(hasTelemetry || scorecard !== null || dangerousSinks.length > 0) && (
                <div
                  aria-label="Security gate, performance telemetry, and quality scorecard"
                  className="px-3.5 py-2 border-b border-[var(--bx-border)] bg-[var(--bx-well)]/60 flex flex-wrap items-center justify-between gap-2 shrink-0 text-[11px] font-mono tabular-nums"
                >
                  {(hasTelemetry || scorecard !== null) && (
                    <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1.5 text-bx-soft">
                      {hasTelemetry && (
                        <>
                          <span className="inline-flex items-center gap-1.5">
                            <Gauge className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
                            <span className="text-[var(--bx-muted)]">Latency</span>
                            <span>
                              {baselineMs.toFixed(1)}ms <ArrowRight className="inline w-3 h-3 text-[var(--bx-muted)]" />{" "}
                              {modernizedMs.toFixed(1)}ms
                            </span>
                            {baselineMs > 0 && modernizedMs > 0 && (
                              <span
                                className={
                                  modernizedMs <= baselineMs
                                    ? "text-emerald-300"
                                    : "text-bx-muted"
                                }
                              >
                                ({modernizedMs <= baselineMs ? "" : "+"}
                                {(modernizedMs - baselineMs).toFixed(1)}ms)
                              </span>
                            )}
                          </span>
                          <span className="inline-flex items-center gap-1.5">
                            <Cpu className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
                            <span className="text-[var(--bx-muted)]">Peak Mem</span>
                            <span>
                              {baselineKb} KB <ArrowRight className="inline w-3 h-3 text-[var(--bx-muted)]" />{" "}
                              {modernizedKb} KB
                            </span>
                            {baselineKb > 0 && modernizedKb > 0 && (
                              <span
                                className={
                                  modernizedKb <= baselineKb
                                    ? "text-emerald-300"
                                    : "text-bx-muted"
                                }
                              >
                                ({modernizedKb <= baselineKb ? "" : "+"}
                                {modernizedKb - baselineKb} KB)
                              </span>
                            )}
                          </span>
                        </>
                      )}

                      {scorecard && (
                        <>
                          <span className="inline-flex items-center gap-1.5">
                            <Activity className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
                            <span className="text-[var(--bx-muted)]">Complexity</span>
                            <span>
                              {scorecard.before_complexity}{" "}
                              <ArrowRight className="inline w-3 h-3 text-[var(--bx-muted)]" />{" "}
                              {scorecard.after_complexity}
                            </span>
                            <span
                              className={
                                scorecard.complexity_delta_pct <= 0
                                  ? "text-emerald-400"
                                  : "text-rose-400"
                              }
                            >
                              ({scorecard.complexity_delta_pct > 0 ? "+" : ""}
                              {scorecard.complexity_delta_pct.toFixed(0)}%)
                            </span>
                          </span>
                          <span className="inline-flex items-center gap-1.5">
                            <Braces className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
                            <span className="text-[var(--bx-muted)]">Types</span>
                            <span>
                              {scorecard.before_type_coverage_pct.toFixed(0)}%{" "}
                              <ArrowRight className="inline w-3 h-3 text-[var(--bx-muted)]" />{" "}
                              <span
                                className={
                                  scorecard.after_type_coverage_pct >
                                  scorecard.before_type_coverage_pct
                                    ? "text-emerald-300"
                                    : undefined
                                }
                              >
                                {scorecard.after_type_coverage_pct.toFixed(0)}%
                              </span>
                            </span>
                          </span>
                          <span className="inline-flex items-center gap-1.5">
                            <span className="text-[var(--bx-muted)]">Maintainability</span>
                            <span>
                              {scorecard.before_maintainability.toFixed(0)}{" "}
                              <ArrowRight className="inline w-3 h-3 text-[var(--bx-muted)]" />{" "}
                              <span
                                className={
                                  scorecard.after_maintainability >=
                                  scorecard.before_maintainability
                                    ? "text-emerald-400"
                                    : "text-rose-400"
                                }
                              >
                                {scorecard.after_maintainability.toFixed(0)}
                              </span>
                            </span>
                          </span>
                        </>
                      )}
                    </div>
                  )}

                  {dangerousSinks.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {dangerousSinks.map((sink, idx) => (
                        <button
                          key={`${sink.rule_id}-${sink.line}-${idx}`}
                          type="button"
                          title={sink.message}
                          onClick={() => {
                            setSelectedCitation({
                              file_path: report.file_path,
                              start_line: sink.line,
                              end_line: sink.line,
                              finding: `${sink.rule_id} (${sink.severity}): ${sink.message}`,
                            });
                            setSourceMode("inspect");
                          }}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border transition-colors ${
                            sink.severity === "HIGH"
                              ? "bg-rose-500/10 border-rose-500/35 text-rose-300 hover:bg-rose-500/20"
                              : "bg-brand-500/10 border-brand-500/35 text-brand-300 hover:bg-brand-500/20"
                          }`}
                        >
                          <ShieldAlert className="w-3 h-3 shrink-0" />
                          <span>
                            L{sink.line} {sink.rule_id}
                          </span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* Compact Self-Heal Attempt Timeline */}
              {report.attempts.length > 0 && (
                <div
                  aria-label="Self-heal attempt timeline"
                  className="px-3.5 py-2 border-b border-[var(--bx-border)] bg-[var(--bx-canvas)] flex flex-col gap-1.5 shrink-0"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--bx-muted)]">
                      <RefreshCw className="w-3 h-3 text-[var(--bx-signal)]" />
                      <span>Parity loop</span>
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {report.attempts.map((attempt, idx) => (
                        <React.Fragment key={attempt.attempt_number}>
                          <span
                            title={attempt.self_heal_reason}
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono text-[11px] border tabular-nums ${
                              attempt.parity_verified
                                ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/35 text-emerald-300"
                                : "bg-[var(--bx-fail)]/10 border-[var(--bx-fail)]/35 text-rose-300"
                            }`}
                          >
                            {attempt.parity_verified ? (
                              <CheckCircle2 className="w-3 h-3" />
                            ) : (
                              <XCircle className="w-3 h-3" />
                            )}
                            <span>
                              Attempt {attempt.attempt_number}:{" "}
                              {attempt.parity_verified ? "Verified" : "Failed"}
                            </span>
                          </span>
                          {idx < report.attempts.length - 1 && (
                            <ArrowRight className="w-3 h-3 text-[var(--bx-muted)]" />
                          )}
                        </React.Fragment>
                      ))}
                    </div>
                  </div>
                  {report.attempts.length > 1 && (
                    <p className="text-[11px] text-bx-muted leading-snug">
                      {report.attempts[report.attempts.length - 1].self_heal_reason}
                    </p>
                  )}
                </div>
              )}

              {/* Output Tabs + Quick Actions */}
              <div className="px-3 py-2 border-b border-[var(--bx-border)] flex flex-wrap items-center justify-between gap-2 bg-[var(--bx-canvas)] shrink-0">
                <div role="tablist" aria-label="Modernization outputs" className="flex items-center gap-1">
                  {(
                    [
                      { id: "diff", label: "Smart diff", icon: FileDiff },
                      { id: "modernized", label: "Modernized", icon: Code2 },
                      { id: "tests", label: "Parity tests", icon: FlaskConical },
                      { id: "trace", label: "Trace", icon: GitCompare },
                    ] as const
                  ).map((tab) => {
                    const Icon = tab.icon;
                    const active = activeTab === tab.id;
                    return (
                      <button
                        key={tab.id}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        onClick={() => setActiveTab(tab.id)}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
                          active
                            ? "bg-[var(--bx-panel)] text-[var(--bx-ink)] border border-[var(--bx-border)]"
                            : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)] border border-transparent"
                        }`}
                      >
                        <Icon className="w-3.5 h-3.5" />
                        <span>{tab.label}</span>
                      </button>
                    );
                  })}
                </div>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => void handleCopyCode()}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-[var(--bx-panel)] hover:bg-white/5 border border-[var(--bx-border)] text-xs text-[var(--bx-ink)] transition-colors"
                  >
                    {copied ? (
                      <Check className="w-3.5 h-3.5 text-[var(--bx-pass)]" />
                    ) : (
                      <Copy className="w-3.5 h-3.5 text-[var(--bx-muted)]" />
                    )}
                    <span>{copied ? "Copied" : "Copy"}</span>
                  </button>
                  {!cloudMode && <button
                    type="button"
                    onClick={() => onRunInTerminal("uv run pytest -v")}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-[var(--bx-panel)] hover:bg-white/5 border border-[var(--bx-border)] text-xs text-[var(--bx-ink)] transition-colors"
                  >
                    <Play className="w-3 h-3 text-[var(--bx-signal)]" />
                    <span>Run pytest</span>
                  </button>}
                </div>
              </div>

              {/* Code / Diff / Trace Output Well */}
              {activeTab === "trace" ? (
                <div className="flex-1 min-h-[160px] p-3.5 bg-[var(--bx-well)] font-mono text-xs overflow-auto border-b border-[var(--bx-border)] space-y-3">
                  {!report.execution_trace ? (
                    <div className="text-[var(--bx-muted)] text-[11px]">
                      Execution trace inspection is active for Python modules.
                    </div>
                  ) : (
                    <>
                      {report.execution_trace.first_divergence ? (
                        <div className="rounded-md bg-rose-500/10 border border-rose-500/35 p-2.5 text-[11px] text-rose-200 space-y-1">
                          <div className="flex items-center gap-1.5 font-semibold">
                            <AlertTriangle className="w-3.5 h-3.5 text-[var(--bx-fail)] shrink-0" />
                            <span>
                              First divergence at step #{report.execution_trace.first_divergence.step_index} (
                              {report.execution_trace.first_divergence.function_name})
                            </span>
                          </div>
                          <div>{report.execution_trace.first_divergence.reason}</div>
                          <div className="text-bx-muted">
                            Legacy L{report.execution_trace.first_divergence.baseline_line} vs Modern L
                            {report.execution_trace.first_divergence.modernized_line}
                          </div>
                        </div>
                      ) : report.execution_trace.attempt_1_divergence ? (
                        <div className="rounded-md bg-brand-500/10 border border-brand-500/35 p-2.5 text-[11px] text-brand-200 space-y-1">
                          <div className="flex items-center gap-1.5 font-semibold">
                            <AlertTriangle className="w-3.5 h-3.5 text-brand-400 shrink-0" />
                            <span>
                              Attempt 1 divergence (self-healed in Attempt 2):{" "}
                              {report.execution_trace.attempt_1_divergence.function_name}
                            </span>
                          </div>
                          <div>{report.execution_trace.attempt_1_divergence.reason}</div>
                        </div>
                      ) : (
                        <div className="rounded-md bg-emerald-500/10 border border-emerald-500/30 px-2.5 py-1.5 text-[11px] text-emerald-300 flex items-center justify-between gap-2">
                          <span>0 trace divergences detected across executed frames</span>
                          {report.execution_trace.truncated && (
                            <span className="text-[var(--bx-muted)]">(capped at 200 events)</span>
                          )}
                        </div>
                      )}

                      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px] tabular-nums">
                        {(
                          [
                            {
                              title: `Baseline trace (${report.execution_trace.baseline_events.length})`,
                              events: report.execution_trace.baseline_events,
                              highlightLine:
                                report.execution_trace.first_divergence?.baseline_line ?? null,
                            },
                            {
                              title: `Modernized trace (${report.execution_trace.modernized_events.length})`,
                              events: report.execution_trace.modernized_events,
                              highlightLine:
                                report.execution_trace.first_divergence?.modernized_line ?? null,
                            },
                          ] as const
                        ).map((col) => (
                          <div
                            key={col.title}
                            className="rounded-md bg-[var(--bx-panel)] border border-[var(--bx-border)] overflow-hidden"
                          >
                            <div className="px-2.5 py-1.5 border-b border-[var(--bx-border)] text-[var(--bx-muted)] bg-[var(--bx-canvas)]">
                              {col.title}
                            </div>
                            <div className="max-h-56 overflow-y-auto divide-y divide-[var(--bx-border)]">
                              {col.events.map((ev, idx) => {
                                const isDiv =
                                  col.highlightLine !== null && ev.line_no === col.highlightLine;
                                const snapEntries = Object.entries(ev.locals_snapshot);
                                return (
                                  <div
                                    key={idx}
                                    className={`px-2.5 py-1.5 space-y-0.5 ${
                                      isDiv ? "bg-rose-500/10 text-rose-200" : "text-bx-soft"
                                    }`}
                                  >
                                    <div className="flex items-center justify-between gap-2">
                                      <span>
                                        L{ev.line_no} · {ev.function_name}
                                      </span>
                                      <span className="text-[10px] text-[var(--bx-signal)]">
                                        {ev.event_type}
                                      </span>
                                    </div>
                                    {snapEntries.length > 0 && (
                                      <div className="text-[10px] text-bx-muted truncate">
                                        {snapEntries.map(([k, v]) => `${k}=${v}`).join(", ")}
                                      </div>
                                    )}
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        ))}
                      </div>
                    </>
                  )}
                </div>
              ) : (
                <pre className="flex-1 min-h-[160px] p-3.5 bg-[var(--bx-well)] font-mono text-xs overflow-auto leading-6 border-b border-[var(--bx-border)]">
                  {activeTab === "diff" &&
                    diffLines.map((line, i) => (
                      <div
                        key={i}
                        className={
                          line.startsWith("+") && !line.startsWith("+++")
                            ? "text-emerald-300 bg-emerald-500/5 px-1 rounded"
                            : line.startsWith("-") && !line.startsWith("---")
                            ? "text-rose-300 bg-rose-500/5 px-1 rounded"
                            : "text-bx-muted px-1"
                        }
                      >
                        {line}
                      </div>
                    ))}
                  {activeTab === "modernized" && (
                    <code className="text-[var(--bx-ink)]">{report.modernized_code}</code>
                  )}
                  {activeTab === "tests" && (
                    <code className="text-bx-soft">{report.characterization_tests}</code>
                  )}
                </pre>
              )}

              {/* Side-by-Side Execution Proof & Apply Footer */}
              <div className="p-3.5 space-y-3 text-xs shrink-0 bg-[var(--bx-panel)]">
                <p className="text-bx-soft leading-relaxed max-w-[75ch]">{report.module_summary}</p>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 font-mono text-[11px]">
                  <div className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-2.5">
                    <div className="text-[var(--bx-muted)] mb-1 tabular-nums">
                      Baseline stdout (exit {report.parity.baseline_exit_code})
                    </div>
                    <pre className="text-bx-soft whitespace-pre-wrap break-words">
                      {report.parity.baseline_stdout || "(empty)"}
                    </pre>
                  </div>
                  <div className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-2.5">
                    <div className="text-[var(--bx-muted)] mb-1 tabular-nums">
                      Modernized stdout (exit {report.parity.modernized_exit_code})
                    </div>
                    <pre
                      className={`whitespace-pre-wrap break-words ${
                        report.parity.stdout_exact_match ? "text-emerald-300" : "text-rose-300"
                      }`}
                    >
                      {report.parity.modernized_stdout || "(empty)"}
                    </pre>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-2.5 border-t border-[var(--bx-border)]">
                  <span className="font-mono text-[11px] text-[var(--bx-muted)]">
                    Run {report.run_id} / GCP sync: {report.gcp_sync_status}
                  </span>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={!report}
                      onClick={() => setIsPrModalOpen(true)}
                      className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-bx-well hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] disabled:opacity-40 text-xs font-medium text-bx-ink transition-colors"
                    >
                      <GitPullRequest className="w-3.5 h-3.5 text-brand-400" />
                      <span>Export PR</span>
                    </button>
                    <button
                      type="button"
                      disabled={!canApplyPatch || isApplying}
                      onClick={() => void handleApplyPatch()}
                      title={
                        cloudMode
                          ? "Direct disk patch writes are disabled in cloud mode. Use Export PR instead."
                          : policyFailed
                          ? "Blocked by Policy-as-Code (.baselinex.yml) compliance violations."
                          : undefined
                      }
                      className="h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 text-xs font-semibold text-zinc-950 transition-colors"
                    >
                      {isApplying ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : cloudMode ? (
                        <Lock className="w-3.5 h-3.5" />
                      ) : (
                        <Save className="w-3.5 h-3.5" />
                      )}
                      <span>
                        {cloudMode
                          ? "Cloud mode (use Export PR)"
                          : applyStatus
                          ? "Applied — backup saved"
                          : policyFailed && isVerifiedParity
                          ? "Blocked by Policy Gate"
                          : "Apply verified patch"}
                      </span>
                    </button>
                  </div>
                </div>

                {cloudMode && (
                  <p className="text-[11px] font-mono text-bx-muted">
                    Cloud mode active: direct server disk writes are disabled. Use Export PR to
                    create a GitHub Pull Request or copy the unified diff.
                  </p>
                )}

                {applyStatus && (
                  <div className="rounded-md bg-[var(--bx-pass)]/10 border border-[var(--bx-pass)]/35 p-2.5 text-[11px] text-emerald-200 font-mono break-all">
                    Wrote {applyStatus.bytes_written} bytes to {applyStatus.applied_path}
                    {applyStatus.backup_path ? ` (backup: ${applyStatus.backup_path})` : ""}
                  </div>
                )}
              </div>
            </motion.div>
          )}
        </section>
        </div>
      </div>

      {/* Clickable Source-Line Citations Strip */}
      {report && report.valid_citations.length > 0 && (
        <section
          aria-label="Verified source-line citations"
          className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] p-3.5 space-y-2.5 shrink-0"
        >
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-semibold text-[var(--bx-ink)]">
              Verified line citations ({report.valid_citations.length})
            </h2>
            {report.rejected_citations.length > 0 && (
              <span className="font-mono text-[11px] text-[var(--bx-signal)]">
                {report.rejected_citations.length} out-of-bounds citations blocked
              </span>
            )}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
            {report.valid_citations.map((cite, idx) => {
              const active =
                selectedCitation?.start_line === cite.start_line &&
                selectedCitation?.end_line === cite.end_line;
              return (
                <button
                  key={`${cite.start_line}-${cite.end_line}-${idx}`}
                  type="button"
                  onClick={() => {
                    setSelectedCitation(cite);
                    setSourceMode("inspect");
                  }}
                  className={`text-left rounded-md border p-2.5 transition-colors space-y-1 ${
                    active
                      ? "bg-[var(--bx-signal)]/10 border-[var(--bx-signal)]/50"
                      : "bg-[var(--bx-well)] border-[var(--bx-border)] hover:border-white/20"
                  }`}
                >
                  <div className="font-mono text-[11px] text-[var(--bx-signal)] font-medium tabular-nums">
                    {cite.file_path}:L{cite.start_line}-L{cite.end_line}
                  </div>
                  <p className="text-xs text-bx-soft leading-relaxed">{cite.finding}</p>
                </button>
              );
            })}
          </div>
        </section>
      )}

      {/* Dedicated Below-Stage GitHub PR Gate */}
      <div className="pt-2 border-t border-white/[0.08] shrink-0">
        <PrCheckPanel
          activeFilePath={filePath}
          activeSourceCode={report?.modernized_code ?? ""}
          activeBaselineSource={legacyCode}
          activeTargetRuntime={targetRuntime}
        />
      </div>

      <PrExportModal
        onOpenSettings={onOpenSettings}
        isOpen={isPrModalOpen}
        report={report}
        receipt={serverReceipt}
        githubConnection={githubConnection}
        legacyCode={legacyCode}
        onClose={() => setIsPrModalOpen(false)}
      />
    </div>
  );
};
