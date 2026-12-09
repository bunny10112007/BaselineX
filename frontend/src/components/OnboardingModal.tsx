import React, { useEffect, useState } from "react";
import {
  Check,
  Copy,
  Download,
  FileCode2,
  GitBranch,
  Loader2,
  ShieldCheck,
  X,
} from "lucide-react";
import { apiFetch } from "../types/workspace";

interface OnboardingModalProps {
  isOpen: boolean;
  orgId: string;
  workspaceId: string;
  onClose: () => void;
}

type SetupTab = "policy" | "workflow";

const FALLBACK_POLICY_YAML = `# BaseLineX Policy-as-Code Gate (.baselinex.yml)
max_complexity_increase_pct: 0.0
min_maintainability_score: 65.0
min_type_coverage_pct: 50.0
block_high_severity_sinks: true
require_zero_leaked_secrets: true
`;

function buildGitHubActionsYaml(orgId: string, workspaceId: string): string {
  const safeOrg = orgId.trim() || "org_default";
  const safeWs = workspaceId.trim() || "ws_default";
  return `name: BaseLineX Security Auto-Patch

on:
  schedule:
    - cron: "0 2 * * *"
  workflow_dispatch:
    inputs:
      base_branch:
        description: "Target base branch to scan and open PR against"
        required: false
        default: "main"
        type: string
      dry_run:
        description: "Generate patches without opening a GitHub PR"
        required: false
        default: false
        type: boolean

jobs:
  security-autopatch:
    runs-on: ubuntu-latest
    steps:
      - name: Trigger BaseLineX Security Auto-Patch PR
        env:
          BASELINEX_API_URL: \${{ secrets.BASELINEX_API_URL }}
          BASELINEX_API_KEY: \${{ secrets.BASELINEX_API_KEY }}
          BASELINEX_ORG_ID: \${{ vars.BASELINEX_ORG_ID || '${safeOrg}' }}
          BASELINEX_WORKSPACE_ID: \${{ vars.BASELINEX_WORKSPACE_ID || '${safeWs}' }}
          TARGET_BRANCH: \${{ inputs.base_branch || github.event.repository.default_branch || 'main' }}
          DRY_RUN: \${{ inputs.dry_run || false }}
        run: |
          set -euo pipefail
          curl -fsS -X POST "\${BASELINEX_API_URL%/}/api/security/github-autopatch-pr" \\
            -H "Content-Type: application/json" \\
            -H "X-API-Key: \${BASELINEX_API_KEY}" \\
            -H "X-BaseLineX-Org-Id: \${BASELINEX_ORG_ID}" \\
            -H "X-BaseLineX-Workspace-Id: \${BASELINEX_WORKSPACE_ID}" \\
            -d "\$(printf '{"repo":"%s","base_branch":"%s","dry_run":%s,"verify_parity":true}' \\
              "\${GITHUB_REPOSITORY}" "\${TARGET_BRANCH}" "\${DRY_RUN}")"
`;
}

function downloadTextFile(filename: string, content: string): void {
  const blob = new Blob([content], { type: "text/yaml;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export const OnboardingModal: React.FC<OnboardingModalProps> = ({
  isOpen,
  orgId,
  workspaceId,
  onClose,
}) => {
  const [activeTab, setActiveTab] = useState<SetupTab>("policy");
  const [policyYaml, setPolicyYaml] = useState(FALLBACK_POLICY_YAML);
  const [loadingPolicy, setLoadingPolicy] = useState(false);
  const [copiedPolicy, setCopiedPolicy] = useState(false);
  const [copiedWorkflow, setCopiedWorkflow] = useState(false);

  const workflowYaml = buildGitHubActionsYaml(orgId, workspaceId);

  useEffect(() => {
    if (!isOpen) return;
    const controller = new AbortController();
    setLoadingPolicy(true);
    void (async () => {
      try {
        const res = await apiFetch("/api/modernize/policy-default", {
          signal: controller.signal,
        });
        if (res.ok) {
          const data = (await res.json()) as { policy_yaml?: string };
          if (typeof data.policy_yaml === "string" && data.policy_yaml.trim()) {
            setPolicyYaml(data.policy_yaml);
          }
        }
      } catch {
        // Keep default fallback policy YAML on transient errors
      } finally {
        if (!controller.signal.aborted) {
          setLoadingPolicy(false);
        }
      }
    })();
    return () => controller.abort();
  }, [isOpen]);

  if (!isOpen) return null;

  const handleCopy = async (text: string, which: SetupTab) => {
    try {
      await navigator.clipboard.writeText(text);
      if (which === "policy") {
        setCopiedPolicy(true);
        window.setTimeout(() => setCopiedPolicy(false), 1800);
      } else {
        setCopiedWorkflow(true);
        window.setTimeout(() => setCopiedWorkflow(false), 1800);
      }
    } catch {
      // Ignore clipboard permission errors
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Workspace onboarding and CI setup"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-2xl rounded-xl bg-[#111114] border border-white/[0.08] shadow-2xl overflow-hidden flex flex-col max-h-[88vh]">
        <div className="px-4 py-3 border-b border-white/[0.08] flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <ShieldCheck className="w-4 h-4 text-indigo-400 shrink-0" />
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-zinc-100 truncate">
                Workspace Onboarding &amp; CI Setup
              </h2>
              <p className="text-[11px] font-mono text-zinc-400 truncate">
                Tenant scope: {orgId || "org_default"}/{workspaceId || "ws_default"}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close workspace setup"
            className="h-7 w-7 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] text-zinc-400 hover:text-zinc-100 flex items-center justify-center transition-colors"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        <div className="px-4 pt-3 flex items-center gap-2 border-b border-white/[0.08] pb-3">
          <button
            type="button"
            onClick={() => setActiveTab("policy")}
            className={`h-8 inline-flex items-center gap-1.5 px-3 rounded-md text-xs font-medium border transition-colors ${
              activeTab === "policy"
                ? "bg-indigo-500/15 border-indigo-500/40 text-indigo-200"
                : "bg-[#070709] border-white/[0.08] text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <FileCode2 className="w-3.5 h-3.5" />
            <span>.baselinex.yml Policy</span>
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("workflow")}
            className={`h-8 inline-flex items-center gap-1.5 px-3 rounded-md text-xs font-medium border transition-colors ${
              activeTab === "workflow"
                ? "bg-indigo-500/15 border-indigo-500/40 text-indigo-200"
                : "bg-[#070709] border-white/[0.08] text-zinc-400 hover:text-zinc-200"
            }`}
          >
            <GitBranch className="w-3.5 h-3.5" />
            <span>GitHub Actions Auto-Patch</span>
          </button>
        </div>

        <div className="p-4 overflow-y-auto space-y-3">
          {activeTab === "policy" ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-zinc-400">
                  Place <code className="font-mono text-zinc-200">.baselinex.yml</code> at your
                  repository root to enforce complexity, maintainability, type coverage, and
                  secret-leak gates on PR checks.
                </p>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleCopy(policyYaml, "policy")}
                    className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-200 transition-colors"
                  >
                    {copiedPolicy ? (
                      <Check className="w-3.5 h-3.5 text-emerald-400" />
                    ) : (
                      <Copy className="w-3.5 h-3.5 text-indigo-400" />
                    )}
                    <span>{copiedPolicy ? "Copied" : "Copy .baselinex.yml"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => downloadTextFile(".baselinex.yml", policyYaml)}
                    className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-indigo-500 hover:bg-indigo-400 text-xs font-medium text-white transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" />
                    <span>Download</span>
                  </button>
                </div>
              </div>

              <div className="relative rounded-lg bg-[#070709] border border-white/[0.08] p-3">
                {loadingPolicy && (
                  <div className="flex items-center gap-1.5 text-[11px] font-mono text-zinc-400 mb-2">
                    <Loader2 className="w-3 h-3 animate-spin text-indigo-400" />
                    <span>Loading server default policy...</span>
                  </div>
                )}
                <pre className="font-mono text-xs text-zinc-200 whitespace-pre-wrap overflow-x-auto leading-6">
                  {policyYaml}
                </pre>
              </div>
            </>
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-zinc-400">
                  Save to{" "}
                  <code className="font-mono text-zinc-200">
                    .github/workflows/baselinex-security-autopatch.yml
                  </code>{" "}
                  and configure{" "}
                  <code className="font-mono text-zinc-200">BASELINEX_API_URL</code> +{" "}
                  <code className="font-mono text-zinc-200">BASELINEX_API_KEY</code> (a{" "}
                  <code className="font-mono text-indigo-300">blx_live_...</code> key from Usage
                  &amp; BYO-LLM) in GitHub Repository Secrets.
                </p>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void handleCopy(workflowYaml, "workflow")}
                    className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-200 transition-colors"
                  >
                    {copiedWorkflow ? (
                      <Check className="w-3.5 h-3.5 text-emerald-400" />
                    ) : (
                      <Copy className="w-3.5 h-3.5 text-indigo-400" />
                    )}
                    <span>{copiedWorkflow ? "Copied" : "Copy Workflow"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      downloadTextFile("baselinex-security-autopatch.yml", workflowYaml)
                    }
                    className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-indigo-500 hover:bg-indigo-400 text-xs font-medium text-white transition-colors"
                  >
                    <Download className="w-3.5 h-3.5" />
                    <span>Download</span>
                  </button>
                </div>
              </div>

              <div className="rounded-lg bg-[#070709] border border-white/[0.08] p-3">
                <pre className="font-mono text-xs text-zinc-200 whitespace-pre-wrap overflow-x-auto leading-6">
                  {workflowYaml}
                </pre>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
