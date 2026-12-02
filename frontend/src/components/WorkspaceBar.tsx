import React, { useState } from "react";
import {
  Building2,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  LockOpen,
  RotateCcw,
  ShieldCheck,
} from "lucide-react";
import {
  DEFAULT_ORG_ID,
  DEFAULT_WORKSPACE_ID,
  type WorkspaceConfig,
} from "../types/workspace";

interface WorkspaceBarProps {
  config: WorkspaceConfig;
  authEnabled: boolean | null;
  onChange: (next: WorkspaceConfig) => void;
  onReset: () => void;
}

export const WorkspaceBar: React.FC<WorkspaceBarProps> = ({
  config,
  authEnabled,
  onChange,
  onReset,
}) => {
  const [showKey, setShowKey] = useState(false);

  const effectiveOrg = config.org_id.trim() || DEFAULT_ORG_ID;
  const effectiveWs = config.workspace_id.trim() || DEFAULT_WORKSPACE_ID;
  const hasApiKey = config.api_key.trim().length > 0;
  const isCustom =
    effectiveOrg !== DEFAULT_ORG_ID || effectiveWs !== DEFAULT_WORKSPACE_ID || hasApiKey;

  const normalizeFieldOnBlur = (field: "org_id" | "workspace_id", fallback: string) => {
    const trimmed = config[field].trim() || fallback;
    if (trimmed !== config[field]) {
      onChange({ ...config, [field]: trimmed });
    }
  };

  return (
    <section
      aria-label="Workspace scope and API key bar"
      className="bx-workspace-settings shrink-0 px-4 py-2 border-b border-[var(--bx-border)] bg-[var(--bx-well)] flex flex-wrap items-center justify-between gap-2 text-xs"
    >
      <div className="flex flex-wrap items-center gap-2.5 min-w-0">
        <div className="inline-flex items-center gap-1.5">
          <Building2 className="w-3.5 h-3.5 text-[var(--bx-muted)] shrink-0" />
          <label htmlFor="bx-org-id" className="text-[11px] text-[var(--bx-muted)] font-medium">
            Org
          </label>
          <input
            id="bx-org-id"
            type="text"
            value={config.org_id}
            onChange={(e) => onChange({ ...config, org_id: e.target.value })}
            onBlur={() => normalizeFieldOnBlur("org_id", DEFAULT_ORG_ID)}
            placeholder={DEFAULT_ORG_ID}
            spellCheck={false}
            autoComplete="off"
            className="w-28 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)] px-2 py-0.5 font-mono text-[11px] text-[var(--bx-ink)] placeholder:text-[var(--bx-muted)]"
          />
        </div>

        <div className="inline-flex items-center gap-1.5">
          <Layers className="w-3.5 h-3.5 text-[var(--bx-muted)] shrink-0" />
          <label
            htmlFor="bx-workspace-id"
            className="text-[11px] text-[var(--bx-muted)] font-medium"
          >
            Workspace
          </label>
          <input
            id="bx-workspace-id"
            type="text"
            value={config.workspace_id}
            onChange={(e) => onChange({ ...config, workspace_id: e.target.value })}
            onBlur={() => normalizeFieldOnBlur("workspace_id", DEFAULT_WORKSPACE_ID)}
            placeholder={DEFAULT_WORKSPACE_ID}
            spellCheck={false}
            autoComplete="off"
            className="w-28 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)] px-2 py-0.5 font-mono text-[11px] text-[var(--bx-ink)] placeholder:text-[var(--bx-muted)]"
          />
        </div>

        <div className="inline-flex items-center gap-1.5">
          <KeyRound className="w-3.5 h-3.5 text-[var(--bx-signal)] shrink-0" />
          <label htmlFor="bx-api-key" className="text-[11px] text-[var(--bx-muted)] font-medium">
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
              className="w-40 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)] pl-2 pr-7 py-0.5 font-mono text-[11px] text-[var(--bx-ink)] placeholder:text-[var(--bx-muted)]"
            />
            <button
              type="button"
              onClick={() => setShowKey((prev) => !prev)}
              aria-label={showKey ? "Hide API key" : "Show API key"}
              title={showKey ? "Hide API key" : "Show API key"}
              className="absolute right-1.5 text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
            >
              {showKey ? <EyeOff className="w-3 h-3" /> : <Eye className="w-3 h-3" />}
            </button>
          </div>
        </div>

        {isCustom && (
          <button
            type="button"
            onClick={onReset}
            title="Reset workspace scope and clear API key"
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--bx-panel)] hover:bg-white/5 border border-[var(--bx-border)] text-[11px] text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Reset</span>
          </button>
        )}
      </div>

      <div className="hidden sm:flex items-center gap-2 text-[11px]">
        <span className="font-mono text-[var(--bx-muted)] px-2 py-0.5 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)]">
          {effectiveOrg}/{effectiveWs}
        </span>

        {authEnabled === true && !hasApiKey ? (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--bx-panel)] border border-amber-500/40 text-[var(--bx-warning)]">
            <KeyRound className="w-3 h-3" />
            <span>Key required</span>
          </span>
        ) : hasApiKey ? (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--bx-panel)] border border-[var(--bx-pass)]/40 text-[var(--bx-pass)]">
            <ShieldCheck className="w-3 h-3" />
            <span>Key attached</span>
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--bx-panel)] border border-[var(--bx-border)] text-[var(--bx-muted)]">
            <LockOpen className="w-3 h-3" />
            <span>Open mode</span>
          </span>
        )}
      </div>
    </section>
  );
};
