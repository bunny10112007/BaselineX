import React, { useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  FileCheck2,
  FileCode2,
  GitPullRequest,
  Loader2,
  Play,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import type {
  GitHubPrCheckRequest,
  GitHubPrCheckSummary,
} from "../types/modernize";
import { apiFetch } from "../types/workspace";

interface PrCheckPanelProps {
  activeFilePath?: string;
  activeSourceCode?: string;
  activeTargetRuntime?: string;
}

const DEFAULT_INLINE_POLICY = `# Optional .baselinex.yml policy override
max_complexity_increase_pct: 50.0
min_maintainability_score: 50.0
min_type_coverage_pct: 0.0
block_high_severity_sinks: true
require_zero_leaked_secrets: true
`;

async function parsePrCheckError(res: Response, fallback: string): Promise<string> {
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

export const PrCheckPanel: React.FC<PrCheckPanelProps> = ({
  activeFilePath = "legacy_payroll_calc.py",
  activeSourceCode = "",
  activeTargetRuntime = "Python 3.12",
}) => {
  const [expanded, setExpanded] = useState(true);
  const [repoFullName, setRepoFullName] = useState("acme/legacy-core");
  const [prNumberRaw, setPrNumberRaw] = useState("1");
  const [showPolicy, setShowPolicy] = useState(false);
  const [policyYaml, setPolicyYaml] = useState(DEFAULT_INLINE_POLICY);
  const [useActiveBuffer, setUseActiveBuffer] = useState(false);

  const [isRunning, setIsRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [summary, setSummary] = useState<GitHubPrCheckSummary | null>(null);

  const canUseActiveBuffer = activeSourceCode.trim().length > 0;

  const handleRunPrCheck = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isRunning) return;

    const repoClean = repoFullName.trim();
    const prNumber = Number.parseInt(prNumberRaw, 10);
    if (!repoClean || !repoClean.includes("/")) {
      setErrorMsg("Enter target repository in 'owner/repo' format.");
      return;
    }
    if (!Number.isFinite(prNumber) || prNumber < 1) {
      setErrorMsg("Pull Request number must be a positive integer.");
      return;
    }

    setErrorMsg(null);
    setIsRunning(true);
    try {
      const payload: GitHubPrCheckRequest = {
        repo_full_name: repoClean,
        pr_number: prNumber,
        policy_yaml: showPolicy && policyYaml.trim() ? policyYaml : undefined,
        files:
          useActiveBuffer && canUseActiveBuffer
            ? [
                {
                  filename: activeFilePath.trim() || "module.py",
                  source_code: activeSourceCode,
                  target_runtime: activeTargetRuntime,
                },
              ]
            : undefined,
      };

      const res = await apiFetch("/api/github/pr-check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        throw new Error(await parsePrCheckError(res, `PR check failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as GitHubPrCheckSummary;
      setSummary(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to run PR parity check.");
    } finally {
      setIsRunning(false);
    }
  };

  const renderCheckRunLabel = (data: GitHubPrCheckSummary) => {
    if (data.check_run_status === "published") {
      return "Check Run published";
    }
    if (data.check_run_status === "skipped_missing_sha") {
      return "Check Run skipped (missing SHA)";
    }
    if (data.check_run_status === "failed") {
      return "Check Run publish failed";
    }
    return "Check Run skipped (no token)";
  };

  return (
    <section
      aria-label="GitHub Pull Request Gate"
      className="rounded-lg bg-[var(--bx-panel)] border border-[var(--bx-border)] shrink-0 overflow-hidden"
    >
      <div className="px-3.5 py-2 border-b border-[var(--bx-border)] flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          aria-expanded={expanded}
          className="inline-flex items-center gap-2 text-xs font-semibold text-[var(--bx-ink)] hover:text-white transition-colors"
        >
          {expanded ? (
            <ChevronDown className="w-3.5 h-3.5 text-[var(--bx-muted)]" />
          ) : (
            <ChevronRight className="w-3.5 h-3.5 text-[var(--bx-muted)]" />
          )}
          <GitPullRequest className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
          <span>PR Parity &amp; Policy Gate</span>
        </button>

        {summary && (
          <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
            <span
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
                summary.status === "PASSED"
                  ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/40 text-[var(--bx-pass)]"
                  : summary.status === "FAILED"
                  ? "bg-[var(--bx-fail)]/10 border-[var(--bx-fail)]/40 text-[var(--bx-fail)]"
                  : "bg-[var(--bx-well)] border-[var(--bx-border)] text-[var(--bx-muted)]"
              }`}
            >
              {summary.status === "PASSED" ? (
                <CheckCircle2 className="w-3 h-3" />
              ) : summary.status === "FAILED" ? (
                <XCircle className="w-3 h-3" />
              ) : (
                <FileCheck2 className="w-3 h-3" />
              )}
              <span>{summary.status}</span>
            </span>
            <span className="text-[var(--bx-muted)] tabular-nums">
              {summary.passed_count}/{summary.checked_files} passed
            </span>
          </div>
        )}
      </div>

      {expanded && (
        <div className="p-3.5 space-y-3">
          <form
            onSubmit={(e) => void handleRunPrCheck(e)}
            className="flex flex-wrap items-center gap-2.5"
          >
            <div className="flex items-center gap-1.5">
              <label htmlFor="bx-pr-repo" className="text-[11px] text-[var(--bx-muted)]">
                Repo
              </label>
              <input
                id="bx-pr-repo"
                type="text"
                value={repoFullName}
                onChange={(e) => setRepoFullName(e.target.value)}
                placeholder="owner/repo"
                aria-label="GitHub repository"
                className="w-48 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-2.5 py-1 font-mono text-xs text-[var(--bx-ink)] placeholder:text-[var(--bx-muted)]"
              />
            </div>

            <div className="flex items-center gap-1.5">
              <label htmlFor="bx-pr-number" className="text-[11px] text-[var(--bx-muted)]">
                PR #
              </label>
              <input
                id="bx-pr-number"
                type="number"
                min={1}
                value={prNumberRaw}
                onChange={(e) => setPrNumberRaw(e.target.value)}
                aria-label="Pull request number"
                className="w-20 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-2.5 py-1 font-mono text-xs text-[var(--bx-ink)] tabular-nums"
              />
            </div>

            <label
              className={`inline-flex items-center gap-1.5 text-xs select-none ${
                canUseActiveBuffer ? "text-[var(--bx-ink)] cursor-pointer" : "text-[var(--bx-muted)] opacity-50"
              }`}
              title="Evaluate current editor source locally without calling GitHub PR files API"
            >
              <input
                type="checkbox"
                checked={useActiveBuffer && canUseActiveBuffer}
                disabled={!canUseActiveBuffer}
                onChange={(e) => setUseActiveBuffer(e.target.checked)}
                className="accent-[var(--bx-signal)] rounded"
              />
              <span>Use active editor file</span>
            </label>

            <button
              type="button"
              onClick={() => setShowPolicy((prev) => !prev)}
              className={`px-2.5 py-1 rounded-md border text-xs font-medium transition-colors ${
                showPolicy
                  ? "bg-[var(--bx-well)] border-[var(--bx-signal)]/40 text-[var(--bx-ink)]"
                  : "bg-[var(--bx-well)] border-[var(--bx-border)] text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
              }`}
            >
              {showPolicy ? "Hide .baselinex.yml" : "Inline .baselinex.yml"}
            </button>

            <button
              type="submit"
              disabled={isRunning}
              className="ml-auto inline-flex items-center gap-1.5 px-3 py-1 rounded-md bg-[var(--bx-signal)] hover:brightness-110 disabled:opacity-40 text-xs font-semibold text-[#0B0D10] transition"
            >
              {isRunning ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  <span>Checking PR...</span>
                </>
              ) : (
                <>
                  <Play className="w-3.5 h-3.5 fill-current" />
                  <span>Run PR Check</span>
                </>
              )}
            </button>
          </form>

          {showPolicy && (
            <div className="space-y-1">
              <label htmlFor="bx-pr-policy" className="block text-[11px] font-mono text-[var(--bx-muted)]">
                Inline Policy-as-Code (.baselinex.yml)
              </label>
              <textarea
                id="bx-pr-policy"
                value={policyYaml}
                onChange={(e) => setPolicyYaml(e.target.value)}
                rows={4}
                spellCheck={false}
                className="w-full rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-2.5 font-mono text-xs text-[var(--bx-ink)] focus:outline-none"
              />
            </div>
          )}

          {errorMsg && (
            <div
              role="alert"
              className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/35 px-3 py-2 text-xs text-rose-200 flex items-center gap-2"
            >
              <ShieldAlert className="w-4 h-4 text-[var(--bx-fail)] shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {summary && (
            <div className="space-y-2.5 pt-1 border-t border-[var(--bx-border)]">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-[var(--bx-muted)]">
                  <span className="text-[var(--bx-ink)] font-semibold">
                    {summary.repo} #{summary.pr_number}
                  </span>
                  {summary.head_sha && (
                    <span className="px-1.5 py-0.5 rounded bg-[var(--bx-well)] border border-[var(--bx-border)]">
                      {summary.head_sha.slice(0, 7)}
                    </span>
                  )}
                  <span className="px-1.5 py-0.5 rounded bg-[var(--bx-well)] border border-[var(--bx-border)]">
                    {summary.org_id}/{summary.workspace_id}
                  </span>
                  <span className="tabular-nums">
                    checked={summary.checked_files} passed={summary.passed_count} failed=
                    {summary.failed_count}
                  </span>
                </div>

                <div className="flex items-center gap-2 text-[11px] font-mono">
                  <span
                    className={`px-2 py-0.5 rounded border ${
                      summary.check_run_status === "published"
                        ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/40 text-[var(--bx-pass)]"
                        : summary.check_run_status === "failed"
                        ? "bg-[var(--bx-fail)]/10 border-[var(--bx-fail)]/40 text-[var(--bx-fail)]"
                        : "bg-[var(--bx-well)] border-[var(--bx-border)] text-[var(--bx-muted)]"
                    }`}
                  >
                    {renderCheckRunLabel(summary)}
                  </span>
                  {summary.check_run_url && (
                    <a
                      href={summary.check_run_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-[var(--bx-signal)] hover:underline"
                    >
                      <span>View Check Run</span>
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                </div>
              </div>

              {summary.check_run_status === "failed" && summary.check_run_detail && (
                <div className="rounded bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/30 px-2.5 py-1.5 text-[11px] font-mono text-rose-200">
                  {summary.check_run_detail}
                </div>
              )}

              {summary.policy_violations.length > 0 && (
                <div className="rounded-md bg-[var(--bx-fail)]/10 border border-[var(--bx-fail)]/30 p-2.5 space-y-1">
                  <div className="text-[11px] font-semibold text-rose-200 flex items-center gap-1.5">
                    <ShieldAlert className="w-3.5 h-3.5 text-[var(--bx-fail)]" />
                    <span>Policy Violations ({summary.policy_violations.length})</span>
                  </div>
                  <ul className="space-y-1 text-xs font-mono text-zinc-300">
                    {summary.policy_violations.map((v, idx) => (
                      <li key={`${v.file_path}-${v.rule}-${idx}`}>
                        <span className="text-[var(--bx-signal)]">{v.file_path}</span> [{v.rule}]:{" "}
                        {v.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {summary.results.length > 0 ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                  {summary.results.map((item) => (
                    <div
                      key={`${item.file_path}-${item.run_id}`}
                      className="rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] px-3 py-2 flex items-start justify-between gap-2"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="flex items-center gap-1.5 font-mono text-xs text-[var(--bx-ink)] truncate">
                          <FileCode2 className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
                          <span className="truncate">{item.file_path}</span>
                        </div>
                        <div className="font-mono text-[11px] text-[var(--bx-muted)]">
                          {item.target_runtime} | run={item.run_id}
                        </div>
                        {item.detail && (
                          <div className="text-[11px] text-rose-300 truncate">{item.detail}</div>
                        )}
                      </div>

                      <div className="flex flex-col items-end gap-1 shrink-0 font-mono text-[10px]">
                        <span
                          className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border ${
                            item.passed
                              ? "bg-[var(--bx-pass)]/10 border-[var(--bx-pass)]/40 text-[var(--bx-pass)]"
                              : "bg-[var(--bx-fail)]/10 border-[var(--bx-fail)]/40 text-[var(--bx-fail)]"
                          }`}
                        >
                          {item.passed ? (
                            <CheckCircle2 className="w-2.5 h-2.5" />
                          ) : (
                            <XCircle className="w-2.5 h-2.5" />
                          )}
                          <span>{item.status}</span>
                        </span>
                        <span className="text-[var(--bx-muted)]">
                          policy={item.policy_passed ? "PASS" : `FAIL(${item.violations.length})`}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-xs font-mono text-[var(--bx-muted)]">
                  No supported .py, .js, .ts, or .sql files were found on this PR.
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
};
