import React from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  GitBranch,
  GitPullRequest,
  Hash,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import type {
  GitHubConnectionStatus,
  ModernizationReport,
  ReceiptOutcome,
  VerificationReceipt,
  VerificationScope,
} from "../types/modernize";

export interface DerivedEvidence {
  receiptId: string | null;
  outcome: ReceiptOutcome;
  verificationScope: VerificationScope;
  casesRun: number;
  casesPassed: number;
  policyPassed: boolean;
  runtime: string;
  runnerRevision: string | null;
  sourceSha256: string | null;
  candidateSha256: string | null;
  trustedPass: boolean;
}

export function deriveEvidenceState(
  report: ModernizationReport | null,
  receipt: VerificationReceipt | null
): DerivedEvidence | null {
  if (!report) return null;

  const policyPassed =
    receipt !== null
      ? receipt.policy_passed
      : report.policy_evaluation
      ? report.policy_evaluation.passed
      : true;

  const casesRun =
    receipt !== null
      ? receipt.cases_run
      : typeof report.cases_run === "number"
      ? report.cases_run
      : report.parity.fuzz_summary && report.parity.fuzz_summary.fuzz_cases_run > 0
      ? report.parity.fuzz_summary.fuzz_cases_run + (report.characterization_tests.trim() ? 1 : 0)
      : report.parity.runner_backend === "local_sandbox" &&
        (report.parity.test_output || "").includes("structural_offline_fallback")
      ? 0
      : report.parity.parity_verified
      ? 1
      : 0;

  const casesPassed =
    receipt !== null
      ? receipt.cases_passed
      : typeof report.cases_passed === "number"
      ? report.cases_passed
      : report.parity.fuzz_summary && report.parity.fuzz_summary.fuzz_cases_run > 0
      ? report.parity.fuzz_summary.fuzz_cases_passed +
        (report.characterization_tests.trim() && report.parity.tests_passed ? 1 : 0)
      : casesRun >= 1 && report.parity.parity_verified && report.parity.tests_passed
      ? 1
      : 0;

  const verificationScope: VerificationScope =
    receipt !== null
      ? receipt.verification_scope
      : report.verification_scope ??
        (report.runtime_scope === "sqlite_projection" ||
        report.file_path.toLowerCase().endsWith(".sql") ||
        report.target_runtime.toLowerCase().includes("postgres")
          ? "sqlite_projection"
          : (report.parity.test_output || "").includes("structural_offline_fallback") ||
            casesRun === 0
          ? "structural_only"
          : "independent_callable_cases");

  const outcome: ReceiptOutcome =
    receipt !== null
      ? receipt.outcome
      : report.outcome ??
        (report.status === "VERIFIED_PARITY" &&
        report.parity.parity_verified &&
        casesRun >= 1 &&
        casesPassed === casesRun &&
        policyPassed
          ? "pass"
          : casesRun === 0
          ? "insufficient"
          : "fail");

  const receiptId = receipt?.receipt_id ?? report.receipt_id ?? null;
  const trustedPass =
    Boolean(receiptId) &&
    outcome === "pass" &&
    policyPassed === true &&
    casesRun >= 1 &&
    casesPassed === casesRun;

  return {
    receiptId,
    outcome,
    verificationScope,
    casesRun,
    casesPassed,
    policyPassed,
    runtime: receipt?.runtime ?? report.runtime ?? report.target_runtime,
    runnerRevision: receipt?.runner_revision ?? report.runner_revision ?? null,
    sourceSha256: receipt?.source_sha256 ?? report.source_sha256 ?? null,
    candidateSha256: receipt?.candidate_sha256 ?? report.candidate_sha256 ?? null,
    trustedPass,
  };
}

function shortSha(sha: string | null): string {
  if (!sha) return "unavailable";
  return sha.slice(0, 12);
}

interface EvidencePanelProps {
  isRunning: boolean;
  report: ModernizationReport | null;
  receipt: VerificationReceipt | null;
  receiptLoading: boolean;
  receiptError: string | null;
  githubConnection: GitHubConnectionStatus | null;
  onOpenPrModal: () => void;
}

export const EvidencePanel: React.FC<EvidencePanelProps> = ({
  isRunning,
  report,
  receipt,
  receiptLoading,
  receiptError,
  githubConnection,
  onOpenPrModal,
}) => {
  const evidence = deriveEvidenceState(report, receipt);

  const stageState = {
    proposed: Boolean(isRunning || report),
    executing: isRunning ? "active" : report ? "done" : "pending",
    evidence: evidence
      ? evidence.trustedPass
        ? "pass"
        : evidence.outcome === "insufficient" || evidence.outcome === "unavailable"
        ? "warn"
        : "fail"
      : "pending",
    policy: evidence ? (evidence.policyPassed ? "pass" : "fail") : "pending",
    draft: evidence ? (evidence.trustedPass ? "trusted" : "draft") : "pending",
  };

  return (
    <section
      aria-label="Verification evidence panel"
      className="px-3.5 py-2.5 border-b border-[var(--bx-border)] bg-[#0A0A0C] space-y-2 shrink-0 text-[11px]"
    >
      {/* Run Progression Stepper */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5 font-mono">
          <span
            className={`px-2 py-0.5 rounded border ${
              stageState.proposed
                ? "bg-indigo-500/10 border-indigo-500/30 text-indigo-300"
                : "bg-[#111114] border-white/[0.08] text-zinc-500"
            }`}
          >
            Proposed
          </span>
          <ArrowRight className="w-3 h-3 text-zinc-600" />
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
              stageState.executing === "active"
                ? "bg-indigo-500/15 border-indigo-500/40 text-indigo-200"
                : stageState.executing === "done"
                ? "bg-white/[0.04] border-white/[0.12] text-zinc-200"
                : "bg-[#111114] border-white/[0.08] text-zinc-500"
            }`}
          >
            {stageState.executing === "active" && <Loader2 className="w-3 h-3 animate-spin" />}
            <span>Executing</span>
          </span>
          <ArrowRight className="w-3 h-3 text-zinc-600" />
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
              stageState.evidence === "pass"
                ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                : stageState.evidence === "warn"
                ? "bg-amber-500/10 border-amber-500/35 text-amber-300"
                : stageState.evidence === "fail"
                ? "bg-rose-500/10 border-rose-500/35 text-rose-300"
                : "bg-[#111114] border-white/[0.08] text-zinc-500"
            }`}
          >
            {stageState.evidence === "pass" ? (
              <CheckCircle2 className="w-3 h-3" />
            ) : stageState.evidence === "warn" ? (
              <AlertTriangle className="w-3 h-3" />
            ) : stageState.evidence === "fail" ? (
              <XCircle className="w-3 h-3" />
            ) : null}
            <span>
              Evidence{evidence ? `: ${evidence.outcome}` : ""}
            </span>
          </span>
          <ArrowRight className="w-3 h-3 text-zinc-600" />
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
              stageState.policy === "pass"
                ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                : stageState.policy === "fail"
                ? "bg-rose-500/10 border-rose-500/35 text-rose-300"
                : "bg-[#111114] border-white/[0.08] text-zinc-500"
            }`}
          >
            {stageState.policy === "pass" ? (
              <ShieldCheck className="w-3 h-3" />
            ) : stageState.policy === "fail" ? (
              <ShieldAlert className="w-3 h-3" />
            ) : null}
            <span>
              Policy{evidence ? (evidence.policyPassed ? ": pass" : ": fail") : ""}
            </span>
          </span>
          <ArrowRight className="w-3 h-3 text-zinc-600" />
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border font-semibold ${
              stageState.draft === "trusted"
                ? "bg-emerald-500/15 border-emerald-500/40 text-emerald-200"
                : stageState.draft === "draft"
                ? "bg-amber-500/10 border-amber-500/35 text-amber-200"
                : "bg-[#111114] border-white/[0.08] text-zinc-500"
            }`}
          >
            <GitPullRequest className="w-3 h-3" />
            <span>
              {stageState.draft === "trusted"
                ? "Verified PR Ready"
                : stageState.draft === "draft"
                ? "UNVERIFIED REVIEW DRAFT"
                : "Review Draft / PR"}
            </span>
          </span>
        </div>

        {/* GitHub Connection Badge + PR Trigger */}
        <div className="flex items-center gap-2 font-mono">
          <span
            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border ${
              githubConnection?.connected
                ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                : "bg-[#111114] border-white/[0.08] text-zinc-400"
            }`}
          >
            <GitBranch className="w-3 h-3" />
            <span>
              {githubConnection?.connected && githubConnection.login
                ? `GitHub @${githubConnection.login}`
                : "GitHub not connected"}
            </span>
          </span>
          {report && (
            <button
              type="button"
              onClick={onOpenPrModal}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[#111114] hover:bg-white/[0.05] border border-white/[0.1] text-zinc-200 transition-colors"
            >
              <GitPullRequest className="w-3 h-3 text-indigo-400" />
              <span>{evidence?.trustedPass ? "Open Verified PR" : "Open Draft PR"}</span>
            </button>
          )}
        </div>
      </div>

      {/* Concrete Evidence Metadata Strip */}
      {evidence && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md bg-[#111114] border border-white/[0.08] px-2.5 py-1.5 font-mono text-[11px] tabular-nums text-zinc-300">
          <span
            className={`px-1.5 py-0.5 rounded border text-[10px] uppercase ${
              evidence.verificationScope === "independent_callable_cases" && evidence.casesRun >= 1
                ? "bg-indigo-500/10 border-indigo-500/30 text-indigo-300"
                : "bg-amber-500/10 border-amber-500/35 text-amber-300"
            }`}
          >
            {evidence.verificationScope}
          </span>
          <span>
            <span className="text-zinc-500">cases:</span>{" "}
            <span className={evidence.casesRun === 0 ? "text-amber-300" : "text-zinc-100"}>
              {evidence.casesPassed}/{evidence.casesRun}
            </span>
          </span>
          <span>
            <span className="text-zinc-500">runtime:</span> {evidence.runtime}
          </span>
          <span>
            <span className="text-zinc-500">runner:</span>{" "}
            {evidence.runnerRevision ?? "local/offline"}
          </span>
          <span>
            <span className="text-zinc-500">receipt:</span>{" "}
            {receiptLoading ? "loading..." : evidence.receiptId ?? "none (draft)"}
          </span>
          <span
            title={evidence.sourceSha256 ?? undefined}
            className="inline-flex items-center gap-1 text-zinc-400"
          >
            <Hash className="w-3 h-3 text-zinc-500" />
            <span>src:{shortSha(evidence.sourceSha256)}</span>
          </span>
          <span
            title={evidence.candidateSha256 ?? undefined}
            className="inline-flex items-center gap-1 text-zinc-400"
          >
            <Hash className="w-3 h-3 text-zinc-500" />
            <span>cand:{shortSha(evidence.candidateSha256)}</span>
          </span>
          {receiptError && (
            <span className="text-amber-300">({receiptError})</span>
          )}
        </div>
      )}
    </section>
  );
};
