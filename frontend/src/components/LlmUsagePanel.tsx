import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Check,
  Copy,
  Cpu,
  Eye,
  EyeOff,
  Gauge,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
  Server,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import type {
  GitHubConnectionStatus,
  ReadinessStatus,
  UsageSummaryResponse,
} from "../types/modernize";
import {
  WORKSPACE_CHANGE_EVENT,
  apiFetch,
  loadWorkspaceConfig,
  saveWorkspaceConfig,
  type CreateTenantApiKeyResponse,
  type ListTenantApiKeysResponse,
  type LlmProviderType,
  type TenantApiKeyRecord,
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

  const [apiKeys, setApiKeys] = useState<TenantApiKeyRecord[]>([]);
  const [apiKeysLoading, setApiKeysLoading] = useState(true);
  const [apiKeysAuthNotice, setApiKeysAuthNotice] = useState<string | null>(null);
  const [apiKeysError, setApiKeysError] = useState<string | null>(null);
  const [newKeyLabel, setNewKeyLabel] = useState("");
  const [creatingKey, setCreatingKey] = useState(false);
  const [createdRawKey, setCreatedRawKey] = useState<string | null>(null);
  const [copiedNewKey, setCopiedNewKey] = useState(false);
  const [revokingKeyId, setRevokingKeyId] = useState<string | null>(null);
  const keysAbortRef = useRef<AbortController | null>(null);
  const [readiness, setReadiness] = useState<ReadinessStatus | null>(null);
  const [ghConnection, setGhConnection] = useState<GitHubConnectionStatus | null>(null);
  const [ghTokenDraft, setGhTokenDraft] = useState("");
  const [ghBusy, setGhBusy] = useState(false);
  const [ghError, setGhError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const loadStatus = async () => {
      try {
        const [rRes, gRes] = await Promise.allSettled([
          apiFetch("/api/modernize/readiness", { signal: controller.signal }),
          apiFetch("/api/github/connection", { signal: controller.signal, optionalAuth: true }),
        ]);
        if (controller.signal.aborted) return;
        if (rRes.status === "fulfilled" && rRes.value.ok) {
          setReadiness((await rRes.value.json()) as ReadinessStatus);
        }
        if (gRes.status === "fulfilled") {
          if (gRes.value.ok) {
            setGhConnection((await gRes.value.json()) as GitHubConnectionStatus);
          } else {
            setGhConnection({ connected: false, login: null });
          }
        }
      } catch {
        // Ignore abort errors
      }
    };
    void loadStatus();
    return () => controller.abort();
  }, [workspaceScopeKey, config.llm_provider, config.llm_model, config.llm_base_url, config.llm_api_key]);

  const handleConnectGithub = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!ghTokenDraft.trim() || ghBusy) return;
    setGhBusy(true);
    setGhError(null);
    try {
      const res = await apiFetch("/api/github/connection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ github_token: ghTokenDraft.trim() }),
      });
      const body = (await res.json().catch(() => null)) as
        | GitHubConnectionStatus
        | { detail?: string }
        | null;
      if (!res.ok || !body || !("connected" in body)) {
        throw new Error(
          (body && "detail" in body && typeof body.detail === "string" && body.detail) ||
            `Failed to connect GitHub (HTTP ${res.status}).`
        );
      }
      setGhConnection(body);
      window.dispatchEvent(new Event(WORKSPACE_CHANGE_EVENT));
      setGhTokenDraft("");
    } catch (err) {
      setGhError(err instanceof Error ? err.message : "Failed to connect GitHub account.");
    } finally {
      setGhBusy(false);
    }
  };

  const handleDisconnectGithub = async () => {
    if (ghBusy) return;
    setGhBusy(true);
    setGhError(null);
    try {
      const res = await apiFetch("/api/github/connection", { method: "DELETE" });
      if (res.ok) {
        setGhConnection((await res.json()) as GitHubConnectionStatus);
        window.dispatchEvent(new Event(WORKSPACE_CHANGE_EVENT));
      }
    } catch {
      setGhError("Failed to disconnect GitHub account.");
    } finally {
      setGhBusy(false);
    }
  };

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

  const loadApiKeys = useCallback(async () => {
    keysAbortRef.current?.abort();
    const controller = new AbortController();
    keysAbortRef.current = controller;

    setApiKeysLoading(true);
    setApiKeysError(null);
    setApiKeysAuthNotice(null);
    try {
      const res = await apiFetch("/api/auth/api-keys", { signal: controller.signal });
      if (res.status === 401 || res.status === 403) {
        setApiKeys([]);
        setApiKeysAuthNotice(
          "Sign in with a verified workspace account to create and manage tenant-scoped blx_live_ API keys."
        );
        return;
      }
      if (!res.ok) {
        const errBody = (await res.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(errBody?.detail || `Failed to fetch API keys (HTTP ${res.status}).`);
      }
      const data = (await res.json()) as ListTenantApiKeysResponse;
      setApiKeys(data.api_keys);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setApiKeysError(err instanceof Error ? err.message : "Unable to load workspace API keys.");
    } finally {
      if (keysAbortRef.current === controller) {
        setApiKeysLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    setCreatedRawKey(null);
    void loadApiKeys();
    return () => {
      keysAbortRef.current?.abort();
    };
  }, [loadApiKeys, workspaceScopeKey]);

  const handleCreateApiKey = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newKeyLabel.trim();
    if (!trimmed || creatingKey) return;
    setApiKeysError(null);
    setCreatingKey(true);
    setCreatedRawKey(null);
    setCopiedNewKey(false);
    try {
      const res = await apiFetch("/api/auth/api-keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label: trimmed }),
      });
      const body = (await res.json().catch(() => null)) as
        | CreateTenantApiKeyResponse
        | { detail?: string }
        | null;
      if (!res.ok || !body || !("raw_key" in body)) {
        throw new Error(
          (body && "detail" in body && typeof body.detail === "string" && body.detail) ||
            `Failed to create API key (HTTP ${res.status}).`
        );
      }
      setCreatedRawKey(body.raw_key);
      setNewKeyLabel("");
      setApiKeys((prev) => [body.api_key, ...prev]);
    } catch (err) {
      setApiKeysError(err instanceof Error ? err.message : "Failed to create workspace API key.");
    } finally {
      setCreatingKey(false);
    }
  };

  const handleRevokeApiKey = async (keyId: string) => {
    if (revokingKeyId) return;
    setApiKeysError(null);
    setRevokingKeyId(keyId);
    try {
      const res = await apiFetch(`/api/auth/api-keys/${encodeURIComponent(keyId)}`, {
        method: "DELETE",
      });
      if (!res.ok) {
        const errBody = (await res.json().catch(() => null)) as { detail?: string } | null;
        throw new Error(errBody?.detail || `Failed to revoke API key (HTTP ${res.status}).`);
      }
      setApiKeys((prev) =>
        prev.map((item) => (item.id === keyId ? { ...item, revoked: true } : item))
      );
    } catch (err) {
      setApiKeysError(err instanceof Error ? err.message : "Failed to revoke API key.");
    } finally {
      setRevokingKeyId(null);
    }
  };

  const handleCopyRawKey = async () => {
    if (!createdRawKey) return;
    try {
      await navigator.clipboard.writeText(createdRawKey);
      setCopiedNewKey(true);
      window.setTimeout(() => setCopiedNewKey(false), 1800);
    } catch {
      // Ignore clipboard permission errors
    }
  };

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
          {readiness && (
            <span className="text-zinc-300 mr-2">
              Active key mode: <strong className="text-indigo-300">{readiness.key_mode_label}</strong>.
            </span>
          )}
          Stored locally in browser memory only and forwarded ephemerally via X-BaseLineX-Llm-* headers.
        </p>

        {/* Session-Scoped GitHub Connection */}
        <div className="pt-3 border-t border-white/[0.08] space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-semibold text-zinc-100">GitHub Account Connection</span>
            <span
              className={`font-mono text-[11px] px-2 py-0.5 rounded border ${
                ghConnection?.connected
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                  : "bg-[#070709] border-white/[0.08] text-zinc-400"
              }`}
            >
              {ghConnection?.connected && ghConnection.login
                ? `Connected: @${ghConnection.login}`
                : "Not connected"}
            </span>
          </div>
          {ghConnection?.connected ? (
            <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-400">
              <span>Live PR exports recheck repo permissions automatically before creating branches.</span>
              <button
                type="button"
                disabled={ghBusy}
                onClick={() => void handleDisconnectGithub()}
                className="h-7 px-2.5 rounded-md bg-[#070709] hover:bg-rose-500/10 border border-white/[0.08] hover:border-rose-500/30 text-zinc-300 hover:text-rose-200 transition-colors"
              >
                Disconnect
              </button>
            </div>
          ) : (
            <form onSubmit={(e) => void handleConnectGithub(e)} className="flex flex-wrap items-center gap-2">
              <input
                type="password"
                value={ghTokenDraft}
                onChange={(e) => setGhTokenDraft(e.target.value)}
                placeholder="GitHub PAT (encrypted per session user)"
                autoComplete="off"
                aria-label="GitHub connection token"
                className="h-8 flex-1 min-w-[180px] rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500 px-2.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-500"
              />
              <button
                type="submit"
                disabled={ghBusy || !ghTokenDraft.trim()}
                className="h-8 px-3 rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-xs font-medium text-white transition-colors"
              >
                {ghBusy ? "Connecting..." : "Connect GitHub"}
              </button>
            </form>
          )}
          {ghError && (
            <p className="text-[11px] text-rose-300">{ghError}</p>
          )}
        </div>
      </div>

      {/* Full-Width Card: Tenant-Scoped blx_live_ API Keys */}
      <div className="lg:col-span-2 rounded-lg bg-[#111114] border border-white/[0.08] p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <KeyRound className="w-4 h-4 text-indigo-400 shrink-0" />
            <h2 className="text-xs font-semibold text-zinc-100 truncate">
              Workspace API Keys (blx_live_)
            </h2>
            <span className="font-mono text-[10px] px-2 py-0.5 rounded-md bg-[#070709] border border-white/[0.08] text-zinc-400">
              CI / CLI automation
            </span>
          </div>

          <button
            type="button"
            disabled={apiKeysLoading}
            onClick={() => void loadApiKeys()}
            aria-label="Refresh workspace API keys"
            className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-100 transition-colors disabled:opacity-50"
          >
            <RefreshCw
              className={`w-3.5 h-3.5 text-indigo-400 ${apiKeysLoading ? "animate-spin" : ""}`}
            />
            <span>Refresh</span>
          </button>
        </div>

        {apiKeysAuthNotice ? (
          <div className="rounded-md bg-[#070709] border border-white/[0.08] px-3 py-2.5 text-xs text-zinc-400">
            {apiKeysAuthNotice}
          </div>
        ) : (
          <>
            <form
              onSubmit={(e) => void handleCreateApiKey(e)}
              className="flex flex-wrap items-center gap-2"
            >
              <input
                type="text"
                value={newKeyLabel}
                onChange={(e) => setNewKeyLabel(e.target.value)}
                placeholder="Key label (e.g. GitHub Actions CI)"
                maxLength={80}
                aria-label="New API key label"
                className="h-8 flex-1 min-w-[200px] rounded-md bg-[#070709] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 px-2.5 text-xs text-zinc-100 placeholder:text-zinc-500 transition-colors"
              />
              <button
                type="submit"
                disabled={creatingKey || !newKeyLabel.trim()}
                className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-xs font-medium text-white transition-colors"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>{creatingKey ? "Creating..." : "Create API Key"}</span>
              </button>
            </form>

            {createdRawKey && (
              <div
                role="status"
                className="rounded-md bg-emerald-500/10 border border-emerald-500/30 p-3 space-y-2"
              >
                <div className="flex items-center justify-between gap-2 text-xs text-emerald-300 font-medium">
                  <span>
                    Copy your new blx_live_ API key now — it is hashed on the server and will not
                    be shown again.
                  </span>
                  <button
                    type="button"
                    onClick={() => setCreatedRawKey(null)}
                    className="text-[11px] font-mono text-emerald-200 hover:text-white underline"
                  >
                    Dismiss
                  </button>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <code className="flex-1 min-w-0 truncate rounded bg-[#070709] border border-white/[0.08] px-2.5 py-1.5 font-mono text-xs text-zinc-100">
                    {createdRawKey}
                  </code>
                  <button
                    type="button"
                    onClick={() => void handleCopyRawKey()}
                    className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] text-xs font-medium text-zinc-100 transition-colors"
                  >
                    {copiedNewKey ? (
                      <Check className="w-3.5 h-3.5 text-emerald-400" />
                    ) : (
                      <Copy className="w-3.5 h-3.5 text-indigo-400" />
                    )}
                    <span>{copiedNewKey ? "Copied" : "Copy Key"}</span>
                  </button>
                </div>
              </div>
            )}

            {apiKeysError && (
              <div
                role="alert"
                className="rounded-md bg-rose-500/10 border border-rose-500/30 px-3 py-2 text-xs text-rose-200 flex items-center gap-2"
              >
                <ShieldAlert className="w-4 h-4 text-rose-400 shrink-0" />
                <span>{apiKeysError}</span>
              </div>
            )}

            {apiKeys.length === 0 ? (
              <p className="text-xs text-zinc-500 font-mono">
                No workspace API keys issued yet. Keys are scoped to your org and workspace.
              </p>
            ) : (
              <div className="divide-y divide-white/[0.08] rounded-md border border-white/[0.08] bg-[#070709] overflow-hidden">
                {apiKeys.map((item) => (
                  <div
                    key={item.id}
                    className="px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-zinc-100 truncate">{item.label}</span>
                        <span
                          className={`font-mono text-[10px] px-1.5 py-0.5 rounded border ${
                            item.revoked
                              ? "bg-rose-500/10 border-rose-500/30 text-rose-300"
                              : "bg-emerald-500/10 border-emerald-500/30 text-emerald-300"
                          }`}
                        >
                          {item.revoked ? "Revoked" : "Active"}
                        </span>
                      </div>
                      <div className="font-mono text-[11px] text-zinc-400">
                        {item.key_prefix} · {item.org_id}/{item.workspace_id} ·{" "}
                        {item.created_at.slice(0, 10)}
                      </div>
                    </div>

                    {!item.revoked && (
                      <button
                        type="button"
                        disabled={revokingKeyId === item.id}
                        onClick={() => void handleRevokeApiKey(item.id)}
                        className="h-7 inline-flex items-center gap-1 px-2.5 rounded-md bg-[#111114] hover:bg-rose-500/10 border border-white/[0.08] hover:border-rose-500/30 text-[11px] font-medium text-zinc-300 hover:text-rose-200 transition-colors disabled:opacity-50"
                      >
                        <Trash2 className="w-3 h-3" />
                        <span>{revokingKeyId === item.id ? "Revoking..." : "Revoke"}</span>
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </section>
  );
};
