import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Cpu,
  Eye,
  EyeOff,
  Gauge,
  KeyRound,
  RefreshCw,
  RotateCcw,
  Server,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import type { UsageSummaryResponse } from "../types/modernize";
import {
  WORKSPACE_CHANGE_EVENT,
  apiFetch,
  loadWorkspaceConfig,
  saveWorkspaceConfig,
  type LlmProviderType,
  type WorkspaceConfig,
} from "../types/workspace";

interface LlmUsagePanelProps {
  workspaceScopeKey?: string;
}

export const LlmUsagePanel: React.FC<LlmUsagePanelProps> = ({ workspaceScopeKey }) => {
  const [usage, setUsage] = useState<UsageSummaryResponse | null>(null);
  const [isLoadingUsage, setIsLoadingUsage] = useState(true);
  const [usageError, setUsageError] = useState<string | null>(null);

  const [config, setConfig] = useState<WorkspaceConfig>(() => loadWorkspaceConfig());
  const [showLlmKey, setShowLlmKey] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const syncConfig = () => {
      setConfig(loadWorkspaceConfig());
    };
    window.addEventListener(WORKSPACE_CHANGE_EVENT, syncConfig);
    return () => window.removeEventListener(WORKSPACE_CHANGE_EVENT, syncConfig);
  }, []);

  const loadUsage = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setIsLoadingUsage(true);
    setUsageError(null);
    try {
      const res = await apiFetch("/api/usage", { signal: controller.signal });
      if (!res.ok) {
        const errBody = (await res.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(errBody?.detail || `Failed to fetch /api/usage (HTTP ${res.status}).`);
      }
      const data = (await res.json()) as UsageSummaryResponse;
      setUsage(data);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setUsageError(
        err instanceof Error ? err.message : "Cannot fetch tenant usage from /api/usage."
      );
    } finally {
      if (abortRef.current === controller) {
        setIsLoadingUsage(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadUsage();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadUsage, workspaceScopeKey]);

  const updateLlmField = (patch: Partial<WorkspaceConfig>) => {
    const latest = loadWorkspaceConfig();
    const next: WorkspaceConfig = { ...latest, ...patch };
    setConfig(next);
    saveWorkspaceConfig(next);
  };

  const resetLlmSettings = () => {
    updateLlmField({
      llm_provider: "gemini",
      llm_model: "",
      llm_base_url: "",
      llm_api_key: "",
    });
  };

  const provider: LlmProviderType = config.llm_provider ?? "gemini";
  const llmModel = config.llm_model ?? "";
  const llmBaseUrl = config.llm_base_url ?? "";
  const llmApiKey = config.llm_api_key ?? "";
  const hasLlmCustom =
    provider !== "gemini" ||
    llmModel.trim().length > 0 ||
    llmBaseUrl.trim().length > 0 ||
    llmApiKey.trim().length > 0;

  const baseUrlInvalid =
    llmBaseUrl.trim().length > 0 &&
    !/^https?:\/\/[^/\s]+/i.test(llmBaseUrl.trim());

  const quotaPct =
    usage && usage.monthly_module_quota && usage.monthly_module_quota > 0
      ? Math.min(100, Math.round((usage.verified_modules / usage.monthly_module_quota) * 100))
      : 0;

  return (
    <section
      aria-label="Tenant usage metering and BYO-LLM configuration"
      className="grid grid-cols-1 lg:grid-cols-2 gap-3"
    >
      {/* Left Card: Usage Metering & Monthly Quota */}
      <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <Activity className="w-4 h-4 text-indigo-400 shrink-0" />
            <h2 className="text-xs font-semibold text-zinc-100 truncate">
              Usage Metering &amp; Quota
            </h2>
            {usage && (
              <span className="font-mono text-[10px] px-2 py-0.5 rounded-md bg-[#070709] border border-white/[0.08] text-zinc-400">
                {usage.org_id}/{usage.workspace_id || "all"} ({usage.period})
              </span>
            )}
          </div>

          <button
            type="button"
            disabled={isLoadingUsage}
            onClick={() => void loadUsage()}
            aria-label="Refresh usage counters"
            className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-100 transition-colors disabled:opacity-50"
          >
            <RefreshCw
              className={`w-3.5 h-3.5 text-indigo-400 ${isLoadingUsage ? "animate-spin" : ""}`}
            />
            <span>Refresh</span>
          </button>
        </div>

        {usageError ? (
          <div
            role="alert"
            className="rounded-md bg-rose-500/10 border border-rose-500/30 px-3 py-2 text-xs text-rose-200 flex items-center gap-2"
          >
            <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
            <span className="truncate">{usageError}</span>
          </div>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-2.5">
              <div className="rounded-md bg-[#070709] border border-white/[0.08] px-3 py-2.5">
                <div className="text-[11px] text-zinc-400">Verified Modules</div>
                <div className="text-xl font-semibold text-zinc-100 tabular-nums mt-0.5">
                  {usage?.verified_modules ?? 0}
                </div>
              </div>
              <div className="rounded-md bg-[#070709] border border-white/[0.08] px-3 py-2.5">
                <div className="text-[11px] text-zinc-400">Parity Runs</div>
                <div className="text-xl font-semibold text-zinc-100 tabular-nums mt-0.5">
                  {usage?.parity_runs ?? 0}
                </div>
              </div>
              <div className="rounded-md bg-[#070709] border border-white/[0.08] px-3 py-2.5">
                <div className="text-[11px] text-zinc-400">PR Checks</div>
                <div className="text-xl font-semibold text-zinc-100 tabular-nums mt-0.5">
                  {usage?.pr_checks ?? 0}
                </div>
              </div>
            </div>

            <div className="space-y-1.5 pt-1">
              <div className="flex items-center justify-between text-[11px] font-mono">
                <span className="inline-flex items-center gap-1.5 text-zinc-400">
                  <Gauge className="w-3.5 h-3.5 text-indigo-400" />
                  <span>
                    {usage && !usage.unlimited && usage.monthly_module_quota !== null
                      ? `Quota: ${usage.verified_modules} / ${usage.monthly_module_quota} modules`
                      : "Quota: Unlimited (dev/test mode)"}
                  </span>
                </span>
                {usage && !usage.unlimited && usage.monthly_module_quota !== null && (
                  <span
                    className={
                      usage.quota_exceeded
                        ? "text-rose-400 font-semibold"
                        : "text-emerald-400"
                    }
                  >
                    {usage.quota_exceeded
                      ? "Quota reached"
                      : `${usage.remaining_modules ?? 0} remaining`}
                  </span>
                )}
              </div>

              {usage && !usage.unlimited && usage.monthly_module_quota !== null && (
                <div className="h-1.5 w-full rounded-full bg-[#070709] border border-white/[0.08] overflow-hidden">
                  <div
                    className={`h-full transition-all ${
                      usage.quota_exceeded
                        ? "bg-rose-500"
                        : quotaPct >= 80
                        ? "bg-indigo-500"
                        : "bg-emerald-500"
                    }`}
                    style={{ width: `${quotaPct}%` }}
                  />
                </div>
              )}
            </div>
          </>
        )}
      </div>

      {/* Right Card: BYO-LLM Provider Configuration */}
      <div className="rounded-lg bg-[#111114] border border-white/[0.08] p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <Cpu className="w-4 h-4 text-indigo-400 shrink-0" />
            <h2 className="text-xs font-semibold text-zinc-100 truncate">
              BYO-LLM Provider Override
            </h2>
            <span
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-mono text-[10px] border ${
                hasLlmCustom
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
                  : "bg-[#070709] border-white/[0.08] text-zinc-400"
              }`}
            >
              <ShieldCheck className="w-2.5 h-2.5" />
              <span>{hasLlmCustom ? provider : "server default"}</span>
            </span>
          </div>

          {hasLlmCustom && (
            <button
              type="button"
              onClick={resetLlmSettings}
              className="h-8 inline-flex items-center gap-1 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-400 hover:text-zinc-100 transition-colors"
            >
              <RotateCcw className="w-3 h-3" />
              <span>Reset LLM</span>
            </button>
          )}
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
          <div className="space-y-1">
            <label htmlFor="bx-llm-provider" className="block text-[11px] text-zinc-400">
              Provider
            </label>
            <select
              id="bx-llm-provider"
              value={provider}
              onChange={(e) =>
                updateLlmField({ llm_provider: e.target.value as LlmProviderType })
              }
              className="h-8 w-full rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 text-xs text-zinc-100 transition-colors"
            >
              <option value="gemini">Gemini (Default)</option>
              <option value="openai_compatible">OpenAI-Compatible (vLLM / Ollama / LiteLLM)</option>
            </select>
          </div>

          <div className="space-y-1">
            <label htmlFor="bx-llm-model" className="block text-[11px] text-zinc-400">
              Model ID (optional)
            </label>
            <input
              id="bx-llm-model"
              type="text"
              value={llmModel}
              onChange={(e) => updateLlmField({ llm_model: e.target.value })}
              placeholder={provider === "gemini" ? "gemini-4-hydrogen" : "gpt-4o-mini"}
              spellCheck={false}
              autoComplete="off"
              className="h-8 w-full rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
            />
          </div>

          <div className="space-y-1">
            <label
              htmlFor="bx-llm-base-url"
              className="inline-flex items-center gap-1 text-[11px] text-zinc-400"
            >
              <Server className="w-3 h-3 text-zinc-500" />
              <span>Base URL {provider === "openai_compatible" ? "(required)" : "(optional)"}</span>
            </label>
            <input
              id="bx-llm-base-url"
              type="text"
              value={llmBaseUrl}
              onChange={(e) => updateLlmField({ llm_base_url: e.target.value })}
              placeholder="http://localhost:11434/v1"
              spellCheck={false}
              autoComplete="off"
              className={`h-8 w-full rounded-md bg-[#070709] border px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors ${
                baseUrlInvalid
                  ? "border-rose-500/60"
                  : "border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500"
              }`}
            />
          </div>

          <div className="space-y-1">
            <label
              htmlFor="bx-llm-api-key"
              className="inline-flex items-center gap-1 text-[11px] text-zinc-400"
            >
              <KeyRound className="w-3 h-3 text-indigo-400" />
              <span>Provider API Key</span>
            </label>
            <div className="relative flex items-center">
              <input
                id="bx-llm-api-key"
                type={showLlmKey ? "text" : "password"}
                value={llmApiKey}
                onChange={(e) => updateLlmField({ llm_api_key: e.target.value })}
                placeholder="Optional BYO token"
                spellCheck={false}
                autoComplete="off"
                className="h-8 w-full rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 pl-2.5 pr-7 font-mono text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
              />
              <button
                type="button"
                onClick={() => setShowLlmKey((prev) => !prev)}
                aria-label={showLlmKey ? "Hide provider API key" : "Show provider API key"}
                className="absolute right-2 text-zinc-500 hover:text-zinc-200 transition-colors"
              >
                {showLlmKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
              </button>
            </div>
          </div>
        </div>

        <p className="text-[11px] font-mono text-zinc-500">
          Stored locally in browser storage and forwarded ephemerally via X-BaseLineX-Llm-* headers.
        </p>
      </div>
    </section>
  );
};
