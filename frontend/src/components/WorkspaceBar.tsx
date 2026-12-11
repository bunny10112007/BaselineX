import React, { useState } from "react";
import {
  Building2,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Lock,
  LockOpen,
  RotateCcw,
  ShieldCheck,
} from "lucide-react";
import {
  DEFAULT_ORG_ID,
  DEFAULT_WORKSPACE_ID,
  type AuthUser,
  type WorkspaceConfig,
} from "../types/workspace";

interface WorkspaceBarProps {
  config: WorkspaceConfig;
  authEnabled: boolean | null;
  authenticatedUser?: AuthUser | null;
  onChange: (next: WorkspaceConfig) => void;
  onReset: () => void;
}

export const WorkspaceBar: React.FC<WorkspaceBarProps> = ({
  config,
  authEnabled,
  authenticatedUser = null,
  onChange,
  onReset,
}) => {
  const [showKey, setShowKey] = useState(false);

  const isSessionLocked = Boolean(authenticatedUser);
  const effectiveOrg =
    authenticatedUser?.org_id || config.org_id.trim() || DEFAULT_ORG_ID;
  const effectiveWs =
    authenticatedUser?.workspace_id ||
    config.workspace_id.trim() ||
    DEFAULT_WORKSPACE_ID;
  const hasApiKey = config.api_key.trim().length > 0;
  const isCustom =
    (!isSessionLocked &&
      (effectiveOrg !== DEFAULT_ORG_ID ||
        effectiveWs !== DEFAULT_WORKSPACE_ID)) ||
    hasApiKey;

  const normalizeFieldOnBlur = (field: "org_id" | "workspace_id", fallback: string) => {
    if (isSessionLocked) return;
    const trimmed = config[field].trim() || fallback;
    if (trimmed !== config[field]) {
      onChange({ ...config, [field]: trimmed });
    }
  };

  return (
    <section
      aria-label="Workspace scope and API key bar"
      className="shrink-0 px-4 py-1.5 border-b border-white/[0.08] bg-[#0A0A0C] flex flex-wrap items-center justify-between gap-2 text-xs"
    >
      <div className="flex flex-wrap items-center gap-2 min-w-0">
        <div className="inline-flex items-center gap-1.5">
          <Building2 className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
          <label htmlFor="bx-org-id" className="text-[11px] text-zinc-400 font-medium">
            Org
          </label>
          <input
            id="bx-org-id"
            type="text"
            value={effectiveOrg}
            disabled={isSessionLocked}
            onChange={(e) => onChange({ ...config, org_id: e.target.value })}
            onBlur={() => normalizeFieldOnBlur("org_id", DEFAULT_ORG_ID)}
            placeholder={DEFAULT_ORG_ID}
            spellCheck={false}
            autoComplete="off"
            title={
              isSessionLocked
                ? "Organization scope is locked to your authenticated session"
                : undefined
            }
            className="h-7 w-28 rounded-md bg-[#111114] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 disabled:opacity-65 disabled:cursor-not-allowed px-2 font-mono text-[11px] text-zinc-100 placeholder:text-zinc-500 transition-colors"
          />
        </div>

        <div className="inline-flex items-center gap-1.5">
          <Layers className="w-3.5 h-3.5 text-zinc-500 shrink-0" />
          <label htmlFor="bx-workspace-id" className="text-[11px] text-zinc-400 font-medium">
            Workspace
          </label>
          <input
            id="bx-workspace-id"
            type="text"
            value={effectiveWs}
            disabled={isSessionLocked}
            onChange={(e) => onChange({ ...config, workspace_id: e.target.value })}
            onBlur={() => normalizeFieldOnBlur("workspace_id", DEFAULT_WORKSPACE_ID)}
            placeholder={DEFAULT_WORKSPACE_ID}
            spellCheck={false}
            autoComplete="off"
            title={
              isSessionLocked
                ? "Workspace scope is locked to your authenticated session"
                : undefined
            }
            className="h-7 w-28 rounded-md bg-[#111114] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 disabled:opacity-65 disabled:cursor-not-allowed px-2 font-mono text-[11px] text-zinc-100 placeholder:text-zinc-500 transition-colors"
          />
        </div>

        {!isSessionLocked && (
          <div className="inline-flex items-center gap-1.5">
            <KeyRound className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
            <label htmlFor="bx-api-key" className="text-[11px] text-zinc-400 font-medium">
              API Key
            </label>
            <div className="relative inline-flex items-center">
              <input
                id="bx-api-key"
                type={showKey ? "text" : "password"}
                value={config.api_key}
                onChange={(e) => onChange({ ...config, api_key: e.target.value })}
                placeholder={authEnabled ? "Required (X-API-Key)" : "Optional"}
                spellCheck={false}
                autoComplete="off"
                className="h-7 w-36 rounded-md bg-[#111114] border border-white/[0.08] hover:border-white/[0.15] focus:border-indigo-500 pl-2 pr-7 font-mono text-[11px] text-zinc-100 placeholder:text-zinc-500 transition-colors"
              />
              <button
                type="button"
                onClick={() => setShowKey((prev) => !prev)}
                aria-label={showKey ? "Hide API key" : "Show API key"}
                title={showKey ? "Hide API key" : "Show API key"}
                className="absolute right-1.5 text-zinc-500 hover:text-zinc-200 transition-colors"
              >
                {showKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
              </button>
            </div>
          </div>
        )}

        {!isSessionLocked && isCustom && (
          <button
            type="button"
            onClick={onReset}
            title="Reset workspace scope and clear API key"
            className="h-7 inline-flex items-center gap-1 px-2 rounded-md bg-[#111114] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-[11px] text-zinc-400 hover:text-zinc-100 transition-colors"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Reset</span>
          </button>
        )}
      </div>

      <div className="hidden sm:flex items-center gap-2 text-[11px]">
        <span className="h-6 inline-flex items-center gap-1 font-mono text-zinc-400 px-2 rounded-md bg-[#111114] border border-white/[0.08]">
          {isSessionLocked && <Lock className="w-3 h-3 text-zinc-500" />}
          <span>{effectiveOrg}/{effectiveWs}</span>
        </span>

        {isSessionLocked ? (
          <span className="h-6 inline-flex items-center gap-1 px-2 rounded-md bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 font-medium">
            <ShieldCheck className="w-3 h-3" />
            <span>Session active</span>
          </span>
        ) : authEnabled === true && !hasApiKey ? (
          <span className="h-6 inline-flex items-center gap-1 px-2 rounded-md bg-indigo-500/10 border border-indigo-500/30 text-indigo-300 font-medium">
            <KeyRound className="w-3 h-3" />
            <span>Key required</span>
          </span>
        ) : hasApiKey ? (
          <span className="h-6 inline-flex items-center gap-1 px-2 rounded-md bg-emerald-500/10 border border-emerald-500/30 text-emerald-400 font-medium">
            <ShieldCheck className="w-3 h-3" />
            <span>Key attached</span>
          </span>
        ) : (
          <span className="h-6 inline-flex items-center gap-1 px-2 rounded-md bg-[#111114] border border-white/[0.08] text-zinc-400">
            <LockOpen className="w-3 h-3" />
            <span>Open mode</span>
          </span>
        )}
      </div>
    </section>
  );
};
