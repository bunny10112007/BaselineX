import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  FileText,
  FlaskConical,
  GitPullRequest,
  Layers,
  Loader2,
  Lock,
  ShieldAlert,
  X,
} from "lucide-react";
import type {
  GitHubConnectionStatus,
  GitHubPrResult,
  ModernizationReport,
  PrMarkdownExport,
  ShadowWrapperBundle,
  VerificationReceipt,
} from "../types/modernize";
import { apiFetch } from "../types/workspace";
import { deriveEvidenceState } from "./EvidencePanel";

interface PrExportModalProps {
  isOpen: boolean;
  report: ModernizationReport | null;
  receipt?: VerificationReceipt | null;
  githubConnection?: GitHubConnectionStatus | null;
  legacyCode?: string;
  onClose: () => void;
  onOpenSettings?: () => void;
}

type ExportTab = "offline" | "github" | "shadow";

async function parseErrorDetail(res: Response, fallback: string): Promise<string> {
  const raw = await res.text().catch(() => "");
  if (!raw) return fallback;
  try {
    const parsed = JSON.parse(raw) as { detail?: string | Array<{ msg?: string }> };
    if (typeof parsed.detail === "string") return parsed.detail;
    if (Array.isArray(parsed.detail) && parsed.detail.length > 0) {
      return parsed.detail.map((d) => d.msg || "Validation error").join("; ");
    }
  } catch {
    return raw.slice(0, 200);
  }
  return fallback;
}

export const PrExportModal: React.FC<PrExportModalProps> = ({
  isOpen,
  report,
  receipt = null,
  githubConnection = null,
  legacyCode = "",
  onClose,
  onOpenSettings,
}) => {
  const [activeTab, setActiveTab] = useState<ExportTab>("offline");
  const [exportData, setExportData] = useState<PrMarkdownExport | null>(null);
  const [isLoadingMarkdown, setIsLoadingMarkdown] = useState(false);
  const [markdownError, setMarkdownError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const [shadowBundle, setShadowBundle] = useState<ShadowWrapperBundle | null>(null);
  const [isLoadingShadow, setIsLoadingShadow] = useState(false);
  const [shadowError, setShadowError] = useState<string | null>(null);
  const [copiedShadow, setCopiedShadow] = useState(false);

  const [repoFullName, setRepoFullName] = useState("");
  const [baseBranch, setBaseBranch] = useState("main");
  const [githubToken, setGithubToken] = useState("");
  const [includeGoldenTest, setIncludeGoldenTest] = useState(true);
  const [isCreatingPr, setIsCreatingPr] = useState(false);
  const [prError, setPrError] = useState<string | null>(null);
  const [prResult, setPrResult] = useState<GitHubPrResult | null>(null);

  const copyTimerRef = useRef<number | null>(null);
  const shadowCopyTimerRef = useRef<number | null>(null);

  const handleClose = useCallback(() => {
    if (isCreatingPr) return;
    setGithubToken("");
    setPrError(null);
    onClose();
  }, [isCreatingPr, onClose]);

  useEffect(() => {
    if (!isOpen || !report) return;
    const controller = new AbortController();
    setExportData(null);
    setMarkdownError(null);
    setPrError(null);
    setPrResult(null);
    setShadowBundle(null);
    setShadowError(null);
    setCopiedShadow(false);
    setIsLoadingMarkdown(true);

    void (async () => {
      try {
        const res = await apiFetch("/api/modernize/export-pr-markdown", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            report,
            receipt_id: report.receipt_id ?? null,
          }),
        });
        if (!res.ok) {
          throw new Error(
            await parseErrorDetail(res, `Failed to build PR export (HTTP ${res.status}).`)
          );
        }
        const data = (await res.json()) as PrMarkdownExport;
        setExportData(data);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setMarkdownError(
          err instanceof Error ? err.message : "Failed to generate PR markdown."
        );
      } finally {
        if (!controller.signal.aborted) {
          setIsLoadingMarkdown(false);
        }
      }
    })();

    return () => controller.abort();
  }, [isOpen, report]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        handleClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen, handleClose]);

  useEffect(() => {
    if (!isOpen || !report || activeTab !== "shadow") return;
    const isSqlTarget =
      report.file_path.toLowerCase().endsWith(".sql") ||
      report.target_runtime.toLowerCase().includes("postgres");
    if (isSqlTarget) {
      setShadowBundle(null);
      setShadowError(
        "Strangler-Fig shadow wrappers target Python and JS/TS runtime functions. SQL migrations are verified via canonical result-set parity."
      );
      setIsLoadingShadow(false);
      return;
    }

    const controller = new AbortController();
    setShadowBundle(null);
    setShadowError(null);
    setIsLoadingShadow(true);

    void (async () => {
      try {
        const res = await apiFetch("/api/modernize/shadow-wrapper", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: controller.signal,
          body: JSON.stringify({
            file_path: report.file_path,
            legacy_code: legacyCode,
            modernized_code: report.modernized_code,
            target_runtime: report.target_runtime,
          }),
        });
        if (!res.ok) {
          throw new Error(
            await parseErrorDetail(res, `Failed to build shadow wrapper (HTTP ${res.status}).`)
          );
        }
        const data = (await res.json()) as ShadowWrapperBundle;
        setShadowBundle(data);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setShadowError(
          err instanceof Error ? err.message : "Failed to generate Strangler-Fig shadow wrapper."
        );
      } finally {
        if (!controller.signal.aborted) {
          setIsLoadingShadow(false);
        }
      }
    })();

    return () => controller.abort();
  }, [isOpen, activeTab, report, legacyCode]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      if (shadowCopyTimerRef.current !== null) {
        window.clearTimeout(shadowCopyTimerRef.current);
      }
    };
  }, []);

  if (!isOpen || !report) return null;

  const handleCopyMarkdown = async () => {
    if (!exportData) return;
    const fullText = `# ${exportData.title}\n\n${exportData.markdown}`;
    try {
      await navigator.clipboard.writeText(fullText);
      setCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        copyTimerRef.current = null;
      }, 1800);
    } catch {
      setMarkdownError("Clipboard write blocked by browser permissions. Copy manually from preview.");
    }
  };

  const downloadTextFile = (filename: string, content: string, mimeType: string) => {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const handleDownloadPatch = () => {
    const filename = report.file_path.split("/").pop() || "module";
    const patchContent =
      exportData?.patch ||
      report.unified_diff ||
      `# BaseLineX: No diff lines changed for ${report.file_path}\n`;
    downloadTextFile(`${filename}.baselinex.patch`, patchContent, "text/x-diff;charset=utf-8");
  };

  const handleDownloadGoldenTest = () => {
    const goldenPath =
      exportData?.golden_test_filename ||
      report.golden_test_filename ||
      `test_${report.file_path.split("/").pop() || "module"}_parity.py`;
    const downloadName = goldenPath.split("/").pop() || "test_parity.py";
    const goldenCode =
      exportData?.golden_test_code ||
      report.golden_test_code ||
      report.characterization_tests;
    downloadTextFile(downloadName, goldenCode, "text/plain;charset=utf-8");
  };

  const handleCopyShadowWrapper = async () => {
    if (!shadowBundle) return;
    try {
      await navigator.clipboard.writeText(shadowBundle.wrapper_code);
      setCopiedShadow(true);
      if (shadowCopyTimerRef.current !== null) {
        window.clearTimeout(shadowCopyTimerRef.current);
      }
      shadowCopyTimerRef.current = window.setTimeout(() => {
        setCopiedShadow(false);
        shadowCopyTimerRef.current = null;
      }, 1800);
    } catch {
      setShadowError("Clipboard write blocked by browser permissions. Copy manually from preview.");
    }
  };

  const handleDownloadShadowWrapper = () => {
    if (!shadowBundle) return;
    downloadTextFile(shadowBundle.filename, shadowBundle.wrapper_code, "text/plain;charset=utf-8");
  };

  const evidence = deriveEvidenceState(report, receipt);
  const trustedPass = evidence?.trustedPass ?? false;
  const canSubmitGithubPr =
    Boolean(repoFullName.trim()) &&
    (Boolean(githubConnection?.connected) || Boolean(githubToken.trim()));

  const handleCreateGithubPr = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isCreatingPr || !canSubmitGithubPr) return;
    setPrError(null);
    setPrResult(null);
    setIsCreatingPr(true);

    try {
      const trimmedToken = githubToken.trim();
      const res = await apiFetch("/api/modernize/create-github-pr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report,
          receipt_id: report.receipt_id ?? null,
          repo_full_name: repoFullName.trim(),
          base_branch: baseBranch.trim() || "main",
          github_token: trimmedToken || null,
          pr_title: exportData?.title ?? null,
          include_golden_test: includeGoldenTest,
        }),
      });
      if (!res.ok) {
        const detail = await parseErrorDetail(
          res,
          `GitHub PR creation failed (HTTP ${res.status}).`
        );
        if (res.status === 403) {
          throw new Error(
            `Repository access unauthorized (HTTP 403): ${detail} Verify your GitHub account permissions for ${repoFullName.trim()}.`
          );
        }
        if (res.status === 409) {
          throw new Error(
            `Verification conflict / stale state (HTTP 409): ${detail}`
          );
        }
        throw new Error(detail);
      }
      const result = (await res.json()) as GitHubPrResult;
      setPrResult(result);
      setGithubToken("");
    } catch (err) {
      setPrError(
        err instanceof Error ? err.message : "Failed to create GitHub Pull Request."
      );
    } finally {
      setIsCreatingPr(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Export Pull Request bundle"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose();
      }}
    >
      <div className="w-full max-w-2xl rounded-lg bg-bx-panel border border-white/[0.08] flex flex-col overflow-hidden max-h-[90vh]">
        {/* Modal Header */}
        <div className="px-4 py-3 border-b border-[var(--bx-border)] flex items-center justify-between gap-3 bg-[var(--bx-canvas)] shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <GitPullRequest className="w-4 h-4 text-[var(--bx-signal)] shrink-0" />
            <h2 className="text-sm font-semibold text-[var(--bx-ink)] truncate">
              Export Pull Request — {report.file_path}
            </h2>
          </div>
          <button
            type="button"
            onClick={handleClose}
            aria-label="Close export modal"
            className="p-1 rounded hover:bg-white/10 text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Mode Switcher Tabs */}
        <div className="px-4 pt-3 border-b border-[var(--bx-border)] flex items-center gap-2 bg-[var(--bx-panel)] shrink-0">
          <button
            type="button"
            onClick={() => setActiveTab("offline")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
              activeTab === "offline"
                ? "border-[var(--bx-signal)] text-[var(--bx-ink)]"
                : "border-transparent text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
            }`}
          >
            <FileText className="w-3.5 h-3.5" />
            <span>Copy PR &amp; Download .patch</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("github")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
              activeTab === "github"
                ? "border-[var(--bx-signal)] text-[var(--bx-ink)]"
                : "border-transparent text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
            }`}
          >
            <GitPullRequest className="w-3.5 h-3.5" />
            <span>Open Live GitHub PR</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("shadow")}
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors ${
              activeTab === "shadow"
                ? "border-[var(--bx-signal)] text-[var(--bx-ink)]"
                : "border-transparent text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
            }`}
          >
            <Layers className="w-3.5 h-3.5" />
            <span>Shadow Wrapper</span>
          </button>
        </div>

        {/* Body */}
        <div className="p-4 overflow-y-auto flex-1 space-y-3">
          {!trustedPass && (
            <div
              role="status"
              className="rounded-md bg-amber-500/10 border border-amber-500/35 px-3 py-2 text-xs text-amber-200 flex items-start gap-2"
            >
              <ShieldAlert className="w-4 h-4 text-amber-400 shrink-0 mt-0.5" />
              <div>
                <span className="font-semibold">UNVERIFIED REVIEW DRAFT:</span>{" "}
                {evidence
                  ? `outcome=${evidence.outcome}, scope=${evidence.verificationScope}, cases=${evidence.casesPassed}/${evidence.casesRun}, policy=${evidence.policyPassed ? "pass" : "fail"}. `
                  : ""}
                Verified badges are stripped until a passing server receipt is attached.
              </div>
            </div>
          )}

          {activeTab === "offline" ? (
            <>
              {isLoadingMarkdown ? (
                <div className="py-10 flex items-center justify-center gap-2 text-xs text-[var(--bx-muted)]">
                  <Loader2 className="w-4 h-4 animate-spin text-[var(--bx-signal)]" />
                  <span>Generating verification summary...</span>
                </div>
              ) : markdownError ? (
                <div
                  role="alert"
                  className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 p-3 text-xs text-rose-200 flex items-start gap-2"
                >
                  <ShieldAlert className="w-4 h-4 text-[var(--bx-fail)] shrink-0 mt-0.5" />
                  <span>{markdownError}</span>
                </div>
              ) : exportData ? (
                <>
                  <div className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 font-mono text-xs text-[var(--bx-ink)]">
                    <span className="text-[var(--bx-muted)] mr-2">Title:</span>
                    <span>{exportData.title}</span>
                  </div>

                  <pre className="max-h-72 overflow-auto rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-3 font-mono text-[11px] leading-relaxed text-bx-soft whitespace-pre-wrap break-words">
                    {exportData.markdown}
                  </pre>

                  <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => void handleCopyMarkdown()}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs font-medium text-[var(--bx-ink)] transition-colors"
                    >
                      {copied ? (
                        <Check className="w-3.5 h-3.5 text-[var(--bx-pass)]" />
                      ) : (
                        <Copy className="w-3.5 h-3.5 text-[var(--bx-muted)]" />
                      )}
                      <span>{copied ? "Copied PR summary" : "Copy PR Markdown"}</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleDownloadGoldenTest}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs font-medium text-[var(--bx-ink)] transition-colors"
                    >
                      <FlaskConical className="w-3.5 h-3.5 text-emerald-400" />
                      <span>Download Golden Test</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleDownloadPatch}
                      className="h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-brand-500 hover:bg-brand-400 text-xs font-medium text-bx-on-accent transition-colors"
                    >
                      <Download className="w-3.5 h-3.5" />
                      <span>Download .patch</span>
                    </button>
                  </div>
                </>
              ) : null}
            </>
          ) : activeTab === "github" ? (
            <form onSubmit={(e) => void handleCreateGithubPr(e)} className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="sm:col-span-2 space-y-1">
                  <label
                    htmlFor="bx-gh-repo"
                    className="block text-[11px] font-medium text-[var(--bx-muted)]"
                  >
                    Repository (owner/repo)
                  </label>
                  <input
                    id="bx-gh-repo"
                    type="text"
                    required
                    value={repoFullName}
                    onChange={(e) => setRepoFullName(e.target.value)}
                    placeholder="acme/legacy-billing"
                    className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-1.5 font-mono text-xs text-[var(--bx-ink)] placeholder:text-bx-subtle"
                  />
                </div>
                <div className="space-y-1">
                  <label
                    htmlFor="bx-gh-branch"
                    className="block text-[11px] font-medium text-[var(--bx-muted)]"
                  >
                    Base branch
                  </label>
                  <input
                    id="bx-gh-branch"
                    type="text"
                    required
                    value={baseBranch}
                    onChange={(e) => setBaseBranch(e.target.value)}
                    placeholder="main"
                    className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-1.5 font-mono text-xs text-[var(--bx-ink)] placeholder:text-bx-subtle"
                  />
                </div>
              </div>

              <div className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
                <span className="text-[var(--bx-muted)]">
                  GitHub connection:{" "}
                  <span className={githubConnection?.connected ? "text-emerald-300" : "text-bx-soft"}>
                    {githubConnection?.connected && githubConnection.login
                      ? `connected as @${githubConnection.login}`
                      : "not connected (PAT required below)"}
                  </span>
                </span>
                <span className="text-bx-muted">
                  receipt: {report.receipt_id ?? "none (draft)"}
                </span>
              </div>

              {!githubConnection?.connected && onOpenSettings && <button type="button" className="text-xs text-brand-300 underline" onClick={() => { handleClose(); onOpenSettings(); }}>Connect GitHub in workspace settings</button>}
              <div className="space-y-1">
                <label
                  htmlFor="bx-gh-token"
                  className="block text-[11px] font-medium text-[var(--bx-muted)]"
                >
                  {githubConnection?.connected
                    ? "GitHub Personal Access Token (optional override)"
                    : "GitHub Personal Access Token (PAT)"}
                </label>
                <input
                  id="bx-gh-token"
                  type="password"
                  required={!githubConnection?.connected}
                  autoComplete="off"
                  value={githubToken}
                  onChange={(e) => setGithubToken(e.target.value)}
                  placeholder={
                    githubConnection?.connected
                      ? "Leave blank to use connected GitHub session"
                      : "ghp_... or github_pat_..."
                  }
                  className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-1.5 font-mono text-xs text-[var(--bx-ink)] placeholder:text-bx-subtle"
                />
                <p className="inline-flex items-center gap-1.5 text-[11px] text-emerald-300/90 pt-0.5">
                  <Lock className="w-3 h-3 shrink-0" />
                  <span>
                    Tokens are never stored, logged, or persisted in PR bodies or evidence records.
                  </span>
                </p>
              </div>

              <label
                htmlFor="bx-gh-include-golden"
                className="flex items-start gap-2.5 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 cursor-pointer select-none"
              >
                <input
                  id="bx-gh-include-golden"
                  type="checkbox"
                  checked={includeGoldenTest}
                  onChange={(e) => setIncludeGoldenTest(e.target.checked)}
                  className="mt-0.5 accent-[var(--bx-signal)]"
                />
                <span className="text-xs text-[var(--bx-ink)] leading-snug">
                  <span className="font-medium block">Include Golden Test Suite in PR</span>
                  <span className="font-mono text-[11px] text-[var(--bx-muted)]">
                    {exportData?.golden_test_filename ||
                      report.golden_test_filename ||
                      "tests/test_parity.py"}
                  </span>
                </span>
              </label>

              {prError && (
                <div
                  role="alert"
                  className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 p-2.5 text-xs text-rose-200 flex items-start gap-2"
                >
                  <ShieldAlert className="w-4 h-4 text-[var(--bx-fail)] shrink-0 mt-0.5" />
                  <span>{prError}</span>
                </div>
              )}

              {prResult && (
                <div className="rounded-md bg-[var(--bx-pass)]/10 border border-[var(--bx-pass)]/35 p-3 text-xs text-emerald-200 space-y-1.5">
                  <div className="flex items-center gap-1.5 font-semibold">
                    <CheckCircle2 className="w-4 h-4 text-[var(--bx-pass)] shrink-0" />
                    <span>Pull Request #{prResult.pr_number} opened</span>
                  </div>
                  <div className="font-mono text-[11px] text-emerald-300/90">
                    Branch: {prResult.branch_name}
                  </div>
                  <a
                    href={prResult.pr_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 font-mono text-[11px] underline text-[var(--bx-ink)] hover:text-[var(--bx-signal)] break-all"
                  >
                    <span>{prResult.pr_url}</span>
                    <ExternalLink className="w-3 h-3 shrink-0" />
                  </a>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-[var(--bx-border)]">
                <button
                  type="button"
                  onClick={handleClose}
                  disabled={isCreatingPr}
                  className="px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs text-[var(--bx-ink)] disabled:opacity-40"
                >
                  Close
                </button>
                <button
                  type="submit"
                  disabled={isCreatingPr || !canSubmitGithubPr}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-[var(--bx-signal)] hover:brightness-110 disabled:opacity-40 text-xs font-semibold text-[var(--bx-primary-ink)] transition"
                >
                  {isCreatingPr ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>Opening Pull Request...</span>
                    </>
                  ) : (
                    <>
                      <GitPullRequest className="w-3.5 h-3.5" />
                      <span>
                        {trustedPass ? "Open Verified Pull Request" : "Open Draft Pull Request"}
                      </span>
                    </>
                  )}
                </button>
              </div>
            </form>
          ) : (
            <div className="space-y-3">
              <div className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 text-[11px] text-[var(--bx-muted)] leading-relaxed">
                Strangler-Fig traffic shadowing returns legacy output authoritatively in production while executing modernized code in a non-blocking shadow block and logging divergences to{" "}
                <span className="font-mono text-[var(--bx-ink)]">/api/audit/shadow-mismatch</span>.
              </div>

              {isLoadingShadow ? (
                <div className="py-10 flex items-center justify-center gap-2 text-xs text-[var(--bx-muted)]">
                  <Loader2 className="w-4 h-4 animate-spin text-[var(--bx-signal)]" />
                  <span>Synthesizing Strangler-Fig shadow proxy...</span>
                </div>
              ) : shadowError ? (
                <div
                  role="alert"
                  className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 p-3 text-xs text-rose-200 flex items-start gap-2"
                >
                  <ShieldAlert className="w-4 h-4 text-[var(--bx-fail)] shrink-0 mt-0.5" />
                  <span>{shadowError}</span>
                </div>
              ) : shadowBundle ? (
                <>
                  <div className="flex items-center justify-between gap-2 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 font-mono text-xs text-[var(--bx-ink)]">
                    <span className="truncate">{shadowBundle.filename}</span>
                    <span className="px-2 py-0.5 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)] text-[10px] uppercase tracking-wide text-[var(--bx-signal)]">
                      {shadowBundle.language}
                    </span>
                  </div>

                  <pre className="max-h-72 overflow-auto rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-3 font-mono text-[11px] leading-relaxed text-bx-soft whitespace-pre">
                    {shadowBundle.wrapper_code}
                  </pre>

                  <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => void handleCopyShadowWrapper()}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs font-medium text-[var(--bx-ink)] transition-colors"
                    >
                      {copiedShadow ? (
                        <Check className="w-3.5 h-3.5 text-[var(--bx-pass)]" />
                      ) : (
                        <Copy className="w-3.5 h-3.5 text-[var(--bx-muted)]" />
                      )}
                      <span>{copiedShadow ? "Copied Wrapper" : "Copy Wrapper"}</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleDownloadShadowWrapper}
                      className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md bg-[var(--bx-signal)] hover:brightness-110 text-xs font-semibold text-[var(--bx-primary-ink)] transition"
                    >
                      <Download className="w-3.5 h-3.5" />
                      <span>Download {shadowBundle.filename}</span>
                    </button>
                  </div>
                </>
              ) : null}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
