import React, { useState } from "react";
import {
  ArrowRight,
  Building2,
  ChevronDown,
  ChevronRight,
  KeyRound,
  Layers,
  Loader2,
  Lock,
  Mail,
  ShieldCheck,
  User,
} from "lucide-react";
import type { AuthLoginResponse } from "../types/workspace";

interface AuthPageProps {
  authRequired: boolean;
  allowSignup: boolean;
  initialMode?: "login" | "register";
  defaultOrgId?: string;
  defaultWorkspaceId?: string;
  onAuthSuccess: (auth: AuthLoginResponse) => void;
  onApiKeyAuth: (apiKey: string, orgId: string, workspaceId: string) => void;
  onContinueDemo?: () => void;
}

export const AuthPage: React.FC<AuthPageProps> = ({
  authRequired,
  allowSignup,
  initialMode = "login",
  defaultOrgId = "org_default",
  defaultWorkspaceId = "ws_default",
  onAuthSuccess,
  onApiKeyAuth,
  onContinueDemo,
}) => {
  const [mode, setMode] = useState<"login" | "register">(
    allowSignup && initialMode === "register" ? "register" : "login"
  );
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [apiKeyOpen, setApiKeyOpen] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [apiKeyOrgId, setApiKeyOrgId] = useState(defaultOrgId || "org_default");
  const [apiKeyWorkspaceId, setApiKeyWorkspaceId] = useState(
    defaultWorkspaceId || "ws_default"
  );
  const [apiKeyLoading, setApiKeyLoading] = useState(false);
  const [apiKeyError, setApiKeyError] = useState<string | null>(null);

  const activeMode = allowSignup ? mode : "login";

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const endpoint =
        activeMode === "register" ? "/api/auth/register" : "/api/auth/login";
      const payload =
        activeMode === "register"
          ? {
              email: email.trim(),
              password,
              full_name: fullName.trim(),
              org_name: orgName.trim() || null,
              workspace_name: workspaceName.trim() || null,
            }
          : {
              email: email.trim(),
              password,
            };

      const response = await fetch(endpoint, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        const message =
          (body && typeof body.detail === "string" && body.detail) ||
          (activeMode === "register"
            ? "Unable to create workspace account."
            : "Invalid email or password.");
        setError(message);
        return;
      }
      onAuthSuccess(body as AuthLoginResponse);
    } catch {
      setError("Network error while contacting authentication service.");
    } finally {
      setLoading(false);
    }
  }

  async function handleApiKeySubmit(event: React.FormEvent) {
    event.preventDefault();
    const cleanedKey = apiKeyInput.trim();
    if (!cleanedKey) {
      setApiKeyError("Enter an API key to continue.");
      return;
    }
    setApiKeyError(null);
    setApiKeyLoading(true);
    try {
      const cleanOrg = apiKeyOrgId.trim() || "org_default";
      const cleanWs = apiKeyWorkspaceId.trim() || "ws_default";
      const response = await fetch("/api/usage", {
        method: "GET",
        credentials: "include",
        headers: {
          "X-API-Key": cleanedKey,
          "X-BaseLineX-Org-Id": cleanOrg,
          "X-BaseLineX-Workspace-Id": cleanWs,
        },
      });
      if (response.status === 401 || response.status === 403) {
        setApiKeyError("API key was rejected by the workspace server.");
        return;
      }
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        setApiKeyError(
          (body && typeof body.detail === "string" && body.detail) ||
            "Unable to validate API key."
        );
        return;
      }
      onApiKeyAuth(cleanedKey, cleanOrg, cleanWs);
    } catch {
      setApiKeyError("Network error while verifying API key.");
    } finally {
      setApiKeyLoading(false);
    }
  }

  return (
    <div className="min-h-screen w-full bg-[#0A0A0C] text-zinc-100 flex flex-col items-center justify-center px-4 py-8 overflow-y-auto">
      <div className="w-full max-w-[420px] flex flex-col gap-5">
        {/* Brand Header */}
        <div className="flex flex-col items-center text-center gap-2">
          <div className="h-9 w-9 rounded-lg bg-[#111114] border border-white/[0.08] flex items-center justify-center text-indigo-400">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-base font-semibold tracking-tight text-zinc-100">
              BaseLineX
            </h1>
            <p className="text-xs text-zinc-400 mt-0.5">
              Parity-verified legacy modernization &amp; security remediation
            </p>
          </div>
        </div>

        {/* Auth Card */}
        <div className="bg-[#111114] border border-white/[0.08] rounded-xl p-5 flex flex-col gap-4">
          {allowSignup && (
            <div className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-[#070709] border border-white/[0.08]">
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setError(null);
                }}
                className={`py-1.5 px-3 rounded-md text-xs font-medium transition-colors ${
                  activeMode === "login"
                    ? "bg-[#111114] text-zinc-100 border border-white/[0.08]"
                    : "text-zinc-400 hover:text-zinc-200 border border-transparent"
                }`}
              >
                Sign in
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("register");
                  setError(null);
                }}
                className={`py-1.5 px-3 rounded-md text-xs font-medium transition-colors ${
                  activeMode === "register"
                    ? "bg-[#111114] text-zinc-100 border border-white/[0.08]"
                    : "text-zinc-400 hover:text-zinc-200 border border-transparent"
                }`}
              >
                Create workspace
              </button>
            </div>
          )}

          {!allowSignup && (
            <div className="flex items-center justify-between pb-1 border-b border-white/[0.06]">
              <span className="text-xs font-medium text-zinc-200">
                Sign in to your workspace
              </span>
              <span className="text-[11px] font-mono text-zinc-500">
                Invite-only
              </span>
            </div>
          )}

          <form onSubmit={handleSubmit} className="flex flex-col gap-3">
            {activeMode === "register" && (
              <label className="flex flex-col gap-1">
                <span className="text-[11px] font-medium text-zinc-400">
                  Full name
                </span>
                <div className="relative">
                  <User className="h-3.5 w-3.5 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="Ada Lovelace"
                    autoComplete="name"
                    className="w-full h-9 pl-8 pr-3 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                  />
                </div>
              </label>
            )}

            <label className="flex flex-col gap-1">
              <span className="text-[11px] font-medium text-zinc-400">
                Work email
              </span>
              <div className="relative">
                <Mail className="h-3.5 w-3.5 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="engineer@company.com"
                  autoComplete="email"
                  className="w-full h-9 pl-8 pr-3 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                />
              </div>
            </label>

            <label className="flex flex-col gap-1">
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-medium text-zinc-400">
                  Password
                </span>
                {activeMode === "register" && (
                  <span className="text-[10px] font-mono text-zinc-500">
                    min 8 chars
                  </span>
                )}
              </div>
              <div className="relative">
                <Lock className="h-3.5 w-3.5 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="password"
                  required
                  minLength={activeMode === "register" ? 8 : 1}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••••••"
                  autoComplete={
                    activeMode === "register" ? "new-password" : "current-password"
                  }
                  className="w-full h-9 pl-8 pr-3 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                />
              </div>
            </label>

            {activeMode === "register" && (
              <div className="grid grid-cols-2 gap-2.5 pt-0.5">
                <label className="flex flex-col gap-1">
                  <span className="text-[11px] font-medium text-zinc-400">
                    Organization <span className="text-zinc-600">(opt)</span>
                  </span>
                  <div className="relative">
                    <Building2 className="h-3.5 w-3.5 text-zinc-500 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      value={orgName}
                      onChange={(e) => setOrgName(e.target.value)}
                      placeholder="Acme Corp"
                      className="w-full h-9 pl-8 pr-2.5 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                    />
                  </div>
                </label>

                <label className="flex flex-col gap-1">
                  <span className="text-[11px] font-medium text-zinc-400">
                    Workspace <span className="text-zinc-600">(opt)</span>
                  </span>
                  <div className="relative">
                    <Layers className="h-3.5 w-3.5 text-zinc-500 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      value={workspaceName}
                      onChange={(e) => setWorkspaceName(e.target.value)}
                      placeholder="Core API"
                      className="w-full h-9 pl-8 pr-2.5 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                    />
                  </div>
                </label>
              </div>
            )}

            {error && (
              <div
                role="alert"
                className="rounded-md border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
              >
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={loading}
              className="mt-1 h-9 w-full rounded-md bg-indigo-500 hover:bg-indigo-400 disabled:opacity-50 text-xs font-medium text-white flex items-center justify-center gap-1.5 transition-colors"
            >
              {loading ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  <span>
                    {activeMode === "register"
                      ? "Provisioning workspace..."
                      : "Signing in..."}
                  </span>
                </>
              ) : (
                <>
                  <span>
                    {activeMode === "register"
                      ? "Create workspace"
                      : "Sign in"}
                  </span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </>
              )}
            </button>
          </form>

          {/* Collapsible API Key Sign-In */}
          <div className="pt-3 border-t border-white/[0.08]">
            <button
              type="button"
              onClick={() => {
                setApiKeyOpen((prev) => !prev);
                setApiKeyError(null);
              }}
              className="w-full flex items-center justify-between text-xs text-zinc-400 hover:text-zinc-200 transition-colors"
            >
              <span className="inline-flex items-center gap-1.5">
                <KeyRound className="h-3.5 w-3.5 text-zinc-500" />
                <span>Sign in with API Key</span>
              </span>
              {apiKeyOpen ? (
                <ChevronDown className="h-3.5 w-3.5 text-zinc-500" />
              ) : (
                <ChevronRight className="h-3.5 w-3.5 text-zinc-500" />
              )}
            </button>

            {apiKeyOpen && (
              <form
                onSubmit={handleApiKeySubmit}
                className="mt-3 flex flex-col gap-2.5"
              >
                <label className="flex flex-col gap-1">
                  <span className="text-[11px] font-medium text-zinc-400">
                    Workspace API Key
                  </span>
                  <input
                    type="password"
                    value={apiKeyInput}
                    onChange={(e) => setApiKeyInput(e.target.value)}
                    placeholder="blx_live_..."
                    className="w-full h-8 px-2.5 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                  />
                </label>

                <div className="grid grid-cols-2 gap-2">
                  <label className="flex flex-col gap-1">
                    <span className="text-[10px] font-mono text-zinc-500">
                      org_id
                    </span>
                    <input
                      type="text"
                      value={apiKeyOrgId}
                      onChange={(e) => setApiKeyOrgId(e.target.value)}
                      placeholder="org_default"
                      className="w-full h-8 px-2.5 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                    />
                  </label>
                  <label className="flex flex-col gap-1">
                    <span className="text-[10px] font-mono text-zinc-500">
                      workspace_id
                    </span>
                    <input
                      type="text"
                      value={apiKeyWorkspaceId}
                      onChange={(e) => setApiKeyWorkspaceId(e.target.value)}
                      placeholder="ws_default"
                      className="w-full h-8 px-2.5 rounded-md bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                    />
                  </label>
                </div>

                {apiKeyError && (
                  <div
                    role="alert"
                    className="rounded-md border border-rose-500/25 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-300"
                  >
                    {apiKeyError}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={apiKeyLoading}
                  className="h-8 w-full rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.12] hover:border-white/[0.2] disabled:opacity-50 text-xs font-medium text-zinc-200 flex items-center justify-center gap-1.5 transition-colors"
                >
                  {apiKeyLoading ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>Verifying key...</span>
                    </>
                  ) : (
                    <span>Verify &amp; connect</span>
                  )}
                </button>
              </form>
            )}
          </div>
        </div>

        {/* Open Demo Mode option when auth is optional */}
        {!authRequired && onContinueDemo && (
          <button
            type="button"
            onClick={onContinueDemo}
            className="w-full py-2 px-3 rounded-lg border border-white/[0.08] hover:border-white/[0.15] bg-[#111114]/60 hover:bg-[#111114] text-xs text-zinc-400 hover:text-zinc-200 transition-colors"
          >
            Continue in Open Demo Mode
          </button>
        )}

        <p className="text-center text-[11px] font-mono text-zinc-500">
          {authRequired
            ? "Tenant-isolated session required"
            : "Optional authentication • Local dev mode active"}
        </p>
      </div>
    </div>
  );
};
