import React, { useState } from "react";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  Copy,
  ExternalLink,
  FileDiff,
  GitPullRequest,
  Loader2,
  Package,
  Play,
  ShieldAlert,
  ShieldCheck,
  Wrench,
} from "lucide-react";
import type {
  AdvisoryVulnerability,
  CodePatchResult,
  GitHubAutoPatchPrRequest,
  GitHubAutoPatchPrResponse,
  GitHubAutoPatchPrStatus,
  ManifestPatchResult,
  SecurityAutoPatchResponse,
  SecurityPatchEcosystem,
  SecurityScanResponse,
  SecuritySeverity,
} from "../types/modernize";
import { apiFetch } from "../types/workspace";

interface SecurityPatchPanelProps {
  workspaceScopeKey?: string;
}

const SAMPLE_MANIFEST_BTNS: ReadonlyArray<{
  ecosystem: SecurityPatchEcosystem;
  label: string;
  filename: string;
}> = [
  { ecosystem: "npm", label: "package.json", filename: "package.json" },
  { ecosystem: "PyPI", label: "requirements.txt", filename: "requirements.txt" },
  { ecosystem: "Packagist", label: "composer.json", filename: "composer.json" },
  { ecosystem: "Maven", label: "pom.xml", filename: "pom.xml" },
];

const DEFAULT_PACKAGE_JSON = `{
  "name": "baselinex-web-portal",
  "version": "1.0.0",
  "dependencies": {
    "lodash": "^4.17.19",
    "express": "^4.17.1",
    "axios": "^0.21.1"
  }
}
`;

const DEFAULT_CODE_SNIPPET = `import yaml

def parse_config(raw: str) -> dict:
    return yaml.load(raw)

if __name__ == "__main__":
    print(parse_config("tier: enterprise")["tier"])
`;

function severityBadgeClass(sev: SecuritySeverity): string {
  if (sev === "CRITICAL" || sev === "HIGH") {
    return "bg-rose-500/10 border-rose-500/30 text-rose-400";
  }
  return "bg-indigo-500/10 border-indigo-500/30 text-indigo-300";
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

export const SecurityPatchPanel: React.FC<SecurityPatchPanelProps> = () => {
  const [manifestName, setManifestName] = useState("package.json");
  const [manifestContent, setManifestContent] = useState(DEFAULT_PACKAGE_JSON);
  const [includeCodeFile, setIncludeCodeFile] = useState(false);
  const [codePath, setCodePath] = useState("app.py");
  const [codeContent, setCodeContent] = useState(DEFAULT_CODE_SNIPPET);

  const [isLoadingSample, setIsLoadingSample] = useState<SecurityPatchEcosystem | null>(null);
  const [isScanning, setIsScanning] = useState(false);
  const [isPatching, setIsPatching] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const [scanResult, setScanResult] = useState<SecurityScanResponse | null>(null);
  const [patchResult, setPatchResult] = useState<SecurityAutoPatchResponse | null>(null);

  const [prRepo, setPrRepo] = useState("acme/legacy-web");
  const [prBaseBranch, setPrBaseBranch] = useState("main");
  const [prDryRun, setPrDryRun] = useState(true);
  const [isOpeningPr, setIsOpeningPr] = useState(false);
  const [prErrorMsg, setPrErrorMsg] = useState<string | null>(null);
  const [prResult, setPrResult] = useState<GitHubAutoPatchPrResponse | null>(null);
  const [showPrPreview, setShowPrPreview] = useState(false);

  const activeResult = patchResult ?? scanResult;
  const manifestResults: ManifestPatchResult[] = activeResult?.manifest_results ?? [];
  const codeResults: CodePatchResult[] = activeResult?.code_results ?? [];
  const combinedDiff = activeResult?.combined_diff ?? "";

  const allVulnerabilities: AdvisoryVulnerability[] = manifestResults.flatMap(
    (m) => m.vulnerabilities
  );

  const handleLoadSample = async (ecosystem: SecurityPatchEcosystem) => {
    setErrorMsg(null);
    setIsLoadingSample(ecosystem);
    try {
      const res = await apiFetch(
        `/api/security/sample?ecosystem=${encodeURIComponent(ecosystem)}`
      );
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Sample load failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as {
        ecosystem: SecurityPatchEcosystem;
        filename: string;
        content: string;
      };
      setManifestName(data.filename);
      setManifestContent(data.content);
      setScanResult(null);
      setPatchResult(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load manifest sample.");
    } finally {
      setIsLoadingSample(null);
    }
  };

  const buildRequestFiles = () => {
    const files: Array<{ filename: string; content: string }> = [
      { filename: manifestName.trim(), content: manifestContent },
    ];
    if (includeCodeFile && codePath.trim() && codeContent.trim()) {
      files.push({ filename: codePath.trim(), content: codeContent });
    }
    return files;
  };

  const handleScan = async () => {
    if (isScanning || isPatching) return;
    setErrorMsg(null);
    setIsScanning(true);
    try {
      const res = await apiFetch("/api/security/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ files: buildRequestFiles(), use_cache: true }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Security scan failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as SecurityScanResponse;
      setScanResult(data);
      setPatchResult(null);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to run security scan.");
    } finally {
      setIsScanning(false);
    }
  };

  const handleAutoPatch = async () => {
    if (isScanning || isPatching) return;
    setErrorMsg(null);
    setIsPatching(true);
    try {
      const res = await apiFetch("/api/security/auto-patch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          files: buildRequestFiles(),
          use_cache: true,
          verify_parity: true,
        }),
      });
      if (!res.ok) {
        throw new Error(await parseErrorDetail(res, `Auto-patch failed (HTTP ${res.status}).`));
      }
      const data = (await res.json()) as SecurityAutoPatchResponse;
      setPatchResult(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to generate security patches.");
    } finally {
      setIsPatching(false);
    }
  };

  const handleCopyText = async (text: string, key: string) => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1800);
    } catch {
      setErrorMsg("Clipboard write unavailable.");
    }
  };

  const renderPrStatusPill = (status: GitHubAutoPatchPrStatus) => {
    const cls =
      status === "opened"
        ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
        : status === "no_patches_needed"
        ? "bg-[#070709] border-white/[0.08] text-zinc-400"
        : "bg-indigo-500/10 border-indigo-500/30 text-indigo-300";
    return (
      <span className={`inline-flex items-center px-2 py-0.5 rounded border font-mono text-[11px] ${cls}`}>
        {status}
      </span>
    );
  };

  const handleTriggerGithubPr = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isOpeningPr) return;
    const repoClean = prRepo.trim();
    const branchClean = prBaseBranch.trim() || "main";
    if (!repoClean || !repoClean.includes("/")) {
      setPrErrorMsg("Enter GitHub repository in 'owner/repo' format.");
      return;
    }

    setPrErrorMsg(null);
    setIsOpeningPr(true);
    try {
      const payload: GitHubAutoPatchPrRequest = {
        repo: repoClean,
        base_branch: branchClean,
        dry_run: prDryRun,
        verify_parity: true,
        use_cache: true,
      };
      const res = await apiFetch("/api/security/github-autopatch-pr", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        throw new Error(
          await parseErrorDetail(res, `GitHub Auto-Patch PR failed (HTTP ${res.status}).`)
        );
      }
      const data = (await res.json()) as GitHubAutoPatchPrResponse;
      setPrResult(data);
      setShowPrPreview(Boolean(data.combined_diff || data.pr_markdown));
    } catch (err) {
      setPrErrorMsg(
        err instanceof Error ? err.message : "Failed to run GitHub security auto-patch PR."
      );
    } finally {
      setIsOpeningPr(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Control Strip & Manifest Editor */}
      <section className="rounded-lg bg-[#111114] border border-white/[0.08] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <Package className="w-4 h-4 text-indigo-400 shrink-0" />
            <label htmlFor="bx-sec-manifest-name" className="sr-only">
              Manifest filename
            </label>
            <input
              id="bx-sec-manifest-name"
              type="text"
              value={manifestName}
              onChange={(e) => setManifestName(e.target.value)}
              placeholder="package.json"
              className="h-8 w-44 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
            />

            <div
              role="group"
              aria-label="Sample vulnerable manifests"
              className="inline-flex flex-wrap items-center gap-1 rounded-md bg-[#070709] border border-white/[0.08] p-0.5"
            >
              {SAMPLE_MANIFEST_BTNS.map((sample) => (
                <button
                  key={sample.ecosystem}
                  type="button"
                  disabled={isLoadingSample !== null || isScanning || isPatching}
                  onClick={() => void handleLoadSample(sample.ecosystem)}
                  className={`h-7 inline-flex items-center gap-1 px-2.5 rounded text-xs font-mono transition-colors disabled:opacity-50 ${
                    manifestName.trim().toLowerCase() === sample.filename.toLowerCase()
                      ? "bg-[#111114] text-zinc-100"
                      : "text-zinc-400 hover:text-zinc-100"
                  }`}
                >
                  {isLoadingSample === sample.ecosystem && (
                    <Loader2 className="w-3 h-3 animate-spin text-indigo-400" />
                  )}
                  <span>{sample.label}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setIncludeCodeFile((prev) => !prev)}
              className={`h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md border text-xs font-medium transition-colors ${
                includeCodeFile
                  ? "bg-indigo-500/15 border-indigo-500/40 text-zinc-100"
                  : "bg-[#070709] border-white/[0.08] hover:border-white/[0.15] text-zinc-400 hover:text-zinc-100"
              }`}
            >
              <Code2 className="w-3.5 h-3.5 text-indigo-400" />
              <span>{includeCodeFile ? "Hide code sink input" : "Include source file"}</span>
            </button>

            <button
              type="button"
              disabled={isScanning || isPatching || !manifestContent.trim()}
              onClick={() => void handleScan()}
              className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] disabled:opacity-40 text-xs font-medium text-zinc-200 transition-colors"
            >
              {isScanning ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-400" />
              ) : (
                <Play className="w-3.5 h-3.5 text-indigo-400" />
              )}
              <span>Scan CVEs</span>
            </button>

            <button
              type="button"
              disabled={isScanning || isPatching || !manifestContent.trim()}
              onClick={() => void handleAutoPatch()}
              className="h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-xs font-medium text-white transition-colors"
            >
              {isPatching ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Wrench className="w-3.5 h-3.5" />
              )}
              <span>Auto-Patch &amp; Verify</span>
            </button>
          </div>
        </div>

        <div className={`grid gap-3 ${includeCodeFile ? "grid-cols-1 lg:grid-cols-2" : "grid-cols-1"}`}>
          <div className="space-y-1">
            <label
              htmlFor="bx-sec-manifest-content"
              className="block text-[11px] font-mono text-zinc-400"
            >
              Dependency Manifest ({manifestName || "package.json"})
            </label>
            <textarea
              id="bx-sec-manifest-content"
              value={manifestContent}
              onChange={(e) => setManifestContent(e.target.value)}
              rows={9}
              spellCheck={false}
              className="w-full rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500 p-3 font-mono text-xs leading-5 text-zinc-100 focus:outline-none"
            />
          </div>

          {includeCodeFile && (
            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <label
                  htmlFor="bx-sec-code-path"
                  className="text-[11px] font-mono text-zinc-400"
                >
                  Source File (.py / .js / .ts / .php)
                </label>
                <input
                  id="bx-sec-code-path"
                  type="text"
                  value={codePath}
                  onChange={(e) => setCodePath(e.target.value)}
                  className="h-7 w-40 rounded bg-[#070709] border border-white/[0.08] focus:border-indigo-500 px-2 font-mono text-[11px] text-zinc-100"
                />
              </div>
              <textarea
                aria-label="Web source code for security sink patching"
                value={codeContent}
                onChange={(e) => setCodeContent(e.target.value)}
                rows={9}
                spellCheck={false}
                className="w-full rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500 p-3 font-mono text-xs leading-5 text-zinc-100 focus:outline-none"
              />
            </div>
          )}
        </div>

        {errorMsg && (
          <div
            role="alert"
            className="rounded-md bg-rose-500/10 border border-rose-500/30 px-3 py-2 text-xs text-rose-300 flex items-center gap-2"
          >
            <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{errorMsg}</span>
          </div>
        )}
      </section>

      {activeResult && (
        <>
          {/* Summary KPI Strip */}
          <section className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-3.5 space-y-1">
              <div className="text-[11px] text-zinc-400">Dependencies scanned</div>
              <div className="text-lg font-semibold font-mono text-zinc-100 tabular-nums">
                {activeResult.dependencies_count}
              </div>
              <div className="text-[11px] font-mono text-zinc-500">
                cache hits: {activeResult.cache_hits}
                {activeResult.offline_fallback ? " (offline catalog)" : ""}
              </div>
            </div>

            <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-3.5 space-y-1">
              <div className="text-[11px] text-zinc-400">CVEs detected</div>
              <div
                className={`text-lg font-semibold font-mono tabular-nums ${
                  activeResult.vulnerabilities_count > 0 ? "text-rose-400" : "text-emerald-400"
                }`}
              >
                {activeResult.vulnerabilities_count}
              </div>
              <div className="text-[11px] font-mono text-zinc-500 tabular-nums">
                CRIT={activeResult.severity_counts.CRITICAL ?? 0} HIGH=
                {activeResult.severity_counts.HIGH ?? 0} MOD=
                {activeResult.severity_counts.MODERATE ?? 0}
              </div>
            </div>

            <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-3.5 space-y-1">
              <div className="text-[11px] text-zinc-400">Manifest bumps ready</div>
              <div className="text-lg font-semibold font-mono text-emerald-400 tabular-nums">
                {patchResult
                  ? patchResult.patched_dependencies_count
                  : manifestResults.reduce((acc, m) => acc + m.patched_count, 0)}
              </div>
              <div className="text-[11px] font-mono text-zinc-500">
                minimal safe OSV range
              </div>
            </div>

            <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-3.5 space-y-1">
              <div className="text-[11px] text-zinc-400">Code sinks patched</div>
              <div className="text-lg font-semibold font-mono text-indigo-300 tabular-nums">
                {patchResult ? patchResult.code_fixes_count : (scanResult?.code_sinks_count ?? 0)}
              </div>
              <div className="text-[11px] font-mono text-zinc-500 tabular-nums">
                {patchResult
                  ? `verified=${patchResult.verified_code_files} failed=${patchResult.failed_code_files}`
                  : "tenant=" + activeResult.workspace_id}
              </div>
            </div>
          </section>

          {/* Findings + Unified Diff Split */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
            <section className="rounded-lg bg-[#111114] border border-white/[0.08] flex flex-col overflow-hidden">
              <div className="h-10 px-3.5 border-b border-white/[0.08] flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-medium text-zinc-100">
                  <ShieldCheck className="w-3.5 h-3.5 text-indigo-400" />
                  <span>Advisory &amp; Sink Findings ({allVulnerabilities.length + codeResults.reduce((a, c) => a + c.findings.length, 0)})</span>
                </div>
                <span className="font-mono text-[11px] text-zinc-500">
                  {activeResult.org_id}/{activeResult.workspace_id}
                </span>
              </div>

              <div className="p-3 space-y-2 max-h-[380px] overflow-y-auto bg-[#070709]">
                {allVulnerabilities.length === 0 &&
                  codeResults.every((c) => c.findings.length === 0) && (
                    <div className="rounded-md bg-emerald-500/10 border border-emerald-500/30 p-3 text-xs text-emerald-400 flex items-center gap-2">
                      <CheckCircle2 className="w-4 h-4 shrink-0" />
                      <span>No known CVEs or unsafe web code sinks detected.</span>
                    </div>
                  )}

                {allVulnerabilities.map((vuln, idx) => (
                  <div
                    key={`${vuln.package_name}-${vuln.advisory_id}-${idx}`}
                    className="rounded-md bg-[#111114] border border-white/[0.08] p-2.5 space-y-1.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 font-mono text-xs text-zinc-100">
                        <span>{vuln.package_name}</span>
                        <span className="px-1.5 py-0.5 rounded bg-[#070709] border border-white/[0.08] text-[10px] text-zinc-400">
                          {vuln.advisory_id}
                        </span>
                      </div>
                      <div className="flex items-center gap-1.5 font-mono text-[10px]">
                        <span
                          className={`px-1.5 py-0.5 rounded border ${severityBadgeClass(
                            vuln.severity
                          )}`}
                        >
                          {vuln.severity}
                        </span>
                        <span className="px-1.5 py-0.5 rounded bg-[#070709] border border-white/[0.08] text-zinc-400">
                          {vuln.source}
                        </span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px]">
                      <span className="px-1.5 py-0.5 rounded bg-rose-500/10 border border-rose-500/30 text-rose-400">
                        {vuln.current_version}
                      </span>
                      <ArrowRight className="w-3 h-3 text-zinc-500" />
                      <span className="px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/30 text-emerald-400">
                        {vuln.fixed_version ?? "no fix published"}
                      </span>
                    </div>

                    <p className="text-[11px] text-zinc-400 leading-relaxed">{vuln.summary}</p>
                  </div>
                ))}

                {codeResults.map((cr) =>
                  cr.findings.map((sink, sIdx) => (
                    <div
                      key={`${cr.file_path}-${sink.rule_id}-${sIdx}`}
                      className="rounded-md bg-[#111114] border border-white/[0.08] p-2.5 space-y-1"
                    >
                      <div className="flex items-center justify-between gap-2 font-mono text-xs">
                        <span className="text-zinc-100">
                          {sink.file_path}:L{sink.line} ({sink.rule_id})
                        </span>
                        <span
                          className={`px-1.5 py-0.5 rounded border text-[10px] ${severityBadgeClass(
                            sink.severity
                          )}`}
                        >
                          {sink.severity}
                        </span>
                      </div>
                      <p className="text-[11px] text-zinc-400">{sink.description}</p>
                      {cr.parity_status !== "not_run" && (
                        <div className="font-mono text-[10px] text-emerald-400">
                          parity={cr.parity_status}
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>
            </section>

            <section className="rounded-lg bg-[#111114] border border-white/[0.08] flex flex-col overflow-hidden">
              <div className="h-10 px-3.5 border-b border-white/[0.08] flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-xs font-medium text-zinc-100">
                  <FileDiff className="w-3.5 h-3.5 text-indigo-400" />
                  <span>Generated Security Patch Diff</span>
                </div>
                <button
                  type="button"
                  disabled={!combinedDiff}
                  onClick={() => void handleCopyText(combinedDiff, "main-diff")}
                  className="h-7 inline-flex items-center gap-1 px-2.5 rounded bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] disabled:opacity-40 text-[11px] text-zinc-200 transition-colors"
                >
                  {copiedKey === "main-diff" ? (
                    <Check className="w-3 h-3 text-emerald-400" />
                  ) : (
                    <Copy className="w-3 h-3 text-zinc-400" />
                  )}
                  <span>{copiedKey === "main-diff" ? "Copied" : "Copy Diff"}</span>
                </button>
              </div>

              <pre className="p-3 bg-[#070709] font-mono text-xs leading-5 overflow-auto max-h-[380px] flex-1">
                {combinedDiff ? (
                  combinedDiff.split("\n").map((line, i) => (
                    <div
                      key={i}
                      className={
                        line.startsWith("+") && !line.startsWith("+++")
                          ? "text-emerald-400 bg-emerald-500/5 px-1 rounded"
                          : line.startsWith("-") && !line.startsWith("---")
                          ? "text-rose-400 bg-rose-500/5 px-1 rounded"
                          : "text-zinc-400 px-1"
                      }
                    >
                      {line || " "}
                    </div>
                  ))
                ) : (
                  <span className="text-zinc-500">No file modifications generated.</span>
                )}
              </pre>
            </section>
          </div>
        </>
      )}

      {/* Auto-Patch GitHub PR Card */}
      <section
        aria-label="Automated GitHub Security PR"
        className="rounded-lg bg-[#111114] border border-white/[0.08] p-4 space-y-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <GitPullRequest className="w-4 h-4 text-indigo-400 shrink-0" />
            <div>
              <h2 className="text-xs font-semibold text-zinc-100">Auto-Patch GitHub PR</h2>
              <p className="text-[11px] text-zinc-400">
                Scan repository manifests and web sources on a target branch, verify parity, and open a PR.
              </p>
            </div>
          </div>
          {prResult && renderPrStatusPill(prResult.status)}
        </div>

        <form
          onSubmit={(e) => void handleTriggerGithubPr(e)}
          className="flex flex-wrap items-center gap-2"
        >
          <div className="flex items-center gap-1.5">
            <label htmlFor="bx-sec-pr-repo" className="text-[11px] text-zinc-400">
              Repo
            </label>
            <input
              id="bx-sec-pr-repo"
              type="text"
              value={prRepo}
              onChange={(e) => setPrRepo(e.target.value)}
              placeholder="owner/repo"
              className="h-8 w-52 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
            />
          </div>

          <div className="flex items-center gap-1.5">
            <label htmlFor="bx-sec-pr-branch" className="text-[11px] text-zinc-400">
              Base
            </label>
            <input
              id="bx-sec-pr-branch"
              type="text"
              value={prBaseBranch}
              onChange={(e) => setPrBaseBranch(e.target.value)}
              placeholder="main"
              className="h-8 w-28 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
            />
          </div>

          <label className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-200 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={prDryRun}
              onChange={(e) => setPrDryRun(e.target.checked)}
              className="accent-indigo-500 rounded"
            />
            <span>Dry run</span>
          </label>

          <button
            type="submit"
            disabled={isOpeningPr}
            className="ml-auto h-8 inline-flex items-center gap-1.5 px-3.5 rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-xs font-medium text-white transition-colors"
          >
            {isOpeningPr ? (
              <>
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>Running...</span>
              </>
            ) : (
              <>
                <GitPullRequest className="w-3.5 h-3.5" />
                <span>{prDryRun ? "Preview PR Diff" : "Open Security PR"}</span>
              </>
            )}
          </button>
        </form>

        {prErrorMsg && (
          <div
            role="alert"
            className="rounded-md bg-rose-500/10 border border-rose-500/30 px-3 py-2 text-xs text-rose-300 flex items-center gap-2"
          >
            <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
            <span>{prErrorMsg}</span>
          </div>
        )}

        {prResult && (
          <div className="space-y-2.5 pt-2.5 border-t border-white/[0.08]">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-zinc-400">
                <span className="text-zinc-100">
                  {prResult.repo}@{prResult.base_branch}
                </span>
                {prResult.branch_name && (
                  <span className="px-1.5 py-0.5 rounded bg-[#070709] border border-white/[0.08] text-indigo-300">
                    {prResult.branch_name}
                  </span>
                )}
                <span className="tabular-nums">
                  patched_cves={prResult.patched_cve_count} code_fixes={prResult.code_fixes_count}
                </span>
              </div>

              <div className="flex items-center gap-2">
                {prResult.pr_url && (
                  <a
                    href={prResult.pr_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-xs font-medium text-indigo-400 hover:text-indigo-300 hover:underline"
                  >
                    <span>
                      View PR{prResult.pr_number ? ` #${prResult.pr_number}` : ""}
                    </span>
                    <ExternalLink className="w-3 h-3" />
                  </a>
                )}

                {(prResult.combined_diff || prResult.pr_markdown) && (
                  <button
                    type="button"
                    onClick={() => setShowPrPreview((v) => !v)}
                    className="inline-flex items-center gap-1 text-[11px] font-mono text-zinc-400 hover:text-zinc-100"
                  >
                    {showPrPreview ? (
                      <ChevronDown className="w-3.5 h-3.5" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" />
                    )}
                    <span>Diff &amp; PR Body</span>
                  </button>
                )}
              </div>
            </div>

            {prResult.detail && (
              <p className="text-xs text-zinc-400">{prResult.detail}</p>
            )}

            {showPrPreview && (prResult.combined_diff || prResult.pr_markdown) && (
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                <div className="rounded-md bg-[#070709] border border-white/[0.08] overflow-hidden flex flex-col">
                  <div className="h-8 px-2.5 border-b border-white/[0.08] flex items-center justify-between text-[11px] font-mono text-zinc-400">
                    <span>Unified Diff</span>
                    <button
                      type="button"
                      disabled={!prResult.combined_diff}
                      onClick={() => void handleCopyText(prResult.combined_diff, "pr-diff")}
                      className="inline-flex items-center gap-1 text-zinc-300 hover:text-white disabled:opacity-40"
                    >
                      {copiedKey === "pr-diff" ? (
                        <Check className="w-3 h-3 text-emerald-400" />
                      ) : (
                        <Copy className="w-3 h-3" />
                      )}
                      <span>{copiedKey === "pr-diff" ? "Copied" : "Copy"}</span>
                    </button>
                  </div>
                  <pre className="p-2.5 font-mono text-[11px] leading-5 overflow-auto max-h-56 text-zinc-300">
                    {prResult.combined_diff || "(no diff)"}
                  </pre>
                </div>

                <div className="rounded-md bg-[#070709] border border-white/[0.08] overflow-hidden flex flex-col">
                  <div className="h-8 px-2.5 border-b border-white/[0.08] flex items-center justify-between text-[11px] font-mono text-zinc-400">
                    <span>PR Markdown Summary</span>
                    <button
                      type="button"
                      disabled={!prResult.pr_markdown}
                      onClick={() => void handleCopyText(prResult.pr_markdown, "pr-md")}
                      className="inline-flex items-center gap-1 text-zinc-300 hover:text-white disabled:opacity-40"
                    >
                      {copiedKey === "pr-md" ? (
                        <Check className="w-3 h-3 text-emerald-400" />
                      ) : (
                        <Copy className="w-3 h-3" />
                      )}
                      <span>{copiedKey === "pr-md" ? "Copied" : "Copy"}</span>
                    </button>
                  </div>
                  <pre className="p-2.5 font-mono text-[11px] leading-5 overflow-auto max-h-56 text-zinc-300 whitespace-pre-wrap">
                    {prResult.pr_markdown || "(no summary)"}
                  </pre>
                </div>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
};
