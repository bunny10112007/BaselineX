import React, { useEffect, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Loader2,
  Lock,
  LogOut,
  Mail,
  ShieldAlert,
  ShieldCheck,
  User,
} from "lucide-react";
import {
  buildWorkspaceHeaders,
  type AuthLoginResponse,
  type AuthUser,
  type OAuthProvidersStatus,
} from "../types/workspace";

const OAUTH_ERROR_MESSAGES: Record<string, string> = {
  oauth_denied: "Sign-in was canceled at the identity provider.",
  invalid_state:
    "Your sign-in verification state expired or did not match. Please try again.",
  missing_code: "The identity provider did not return an authorization code.",
  provider_not_configured:
    "This OAuth provider is not configured on the workspace server yet.",
  token_exchange_failed:
    "Could not complete authorization token exchange with the provider.",
  profile_fetch_failed:
    "Could not retrieve verified profile details from the identity provider.",
  unverified_email:
    "Your identity provider account requires a verified email address.",
  signup_disabled: "New account registration is disabled on this workspace.",
  not_authorized:
    "Access denied. Your email, domain, or GitHub username is not authorized for this workspace.",
};

interface AuthPageProps {
  authRequired: boolean;
  allowSignup: boolean;
  loginGateEnabled?: boolean;
  loginVerified?: boolean;
  pendingUser?: AuthUser | null;
  oauthProviders?: OAuthProvidersStatus;
  initialMode?: "signin" | "register";
  initialAuthError?: string | null;
  defaultOrgId?: string;
  defaultWorkspaceId?: string;
  onBackToLanding: () => void;
  onAuthSuccess: (auth: AuthLoginResponse) => void;
  onVerifyLoginSuccess?: (user: AuthUser) => void;
  onSignOut?: () => void;
  onApiKeyAuth?: (apiKey: string, orgId: string, workspaceId: string) => void;
  onContinueDemo?: () => void;
}

const GoogleGlyph: React.FC = () => (
  <svg
    aria-hidden="true"
    viewBox="0 0 24 24"
    className="h-4 w-4 shrink-0"
    fill="none"
  >
    <path
      d="M21.8 12.23c0-.7-.06-1.4-.19-2.07H12v3.92h5.5a4.7 4.7 0 0 1-2.04 3.09v2.56h3.3c1.93-1.78 3.04-4.4 3.04-7.5Z"
      fill="#818CF8"
    />
    <path
      d="M12 22c2.76 0 5.08-.91 6.77-2.47l-3.3-2.56c-.92.62-2.09.98-3.47.98-2.66 0-4.92-1.8-5.72-4.22H2.87v2.64A10 10 0 0 0 12 22Z"
      fill="#34D399"
    />
    <path
      d="M6.28 13.73A6.01 6.01 0 0 1 5.96 12c0-.6.11-1.18.32-1.73V7.63H2.87A10 10 0 0 0 2 12c0 1.61.39 3.13 1.08 4.37l3.2-2.64Z"
      fill="#A1A1AA"
    />
    <path
      d="M12 6.05c1.5 0 2.85.52 3.91 1.53l2.93-2.93C17.07 2.99 14.76 2 12 2a10 10 0 0 0-9.13 5.63l3.41 2.64C7.08 7.85 9.34 6.05 12 6.05Z"
      fill="#E4E4E7"
    />
  </svg>
);

const GitHubGlyph: React.FC = () => (
  <svg
    aria-hidden="true"
    viewBox="0 0 24 24"
    className="h-4 w-4 shrink-0 fill-current"
  >
    <path
      fillRule="evenodd"
      clipRule="evenodd"
      d="M12 2C6.48 2 2 6.58 2 12.23c0 4.52 2.87 8.35 6.84 9.7.5.1.68-.22.68-.49 0-.24-.01-1.05-.01-1.9-2.78.62-3.37-1.2-3.37-1.2-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.62.07-.62 1 .07 1.53 1.05 1.53 1.05.9 1.56 2.35 1.11 2.92.85.09-.66.35-1.11.63-1.36-2.22-.26-4.55-1.14-4.55-5.07 0-1.12.39-2.03 1.03-2.75-.1-.26-.45-1.31.1-2.72 0 0 .84-.28 2.75 1.05a9.3 9.3 0 0 1 5 0c1.91-1.33 2.75-1.05 2.75-1.05.55 1.41.2 2.46.1 2.72.64.72 1.03 1.63 1.03 2.75 0 3.94-2.34 4.81-4.57 5.06.36.32.68.94.68 1.9 0 1.37-.01 2.48-.01 2.82 0 .27.18.59.69.49A10.22 10.22 0 0 0 22 12.23C22 6.58 17.52 2 12 2Z"
    />
  </svg>
);

export const AuthPage: React.FC<AuthPageProps> = ({
  authRequired,
  allowSignup,
  loginGateEnabled = false,
  loginVerified = true,
  pendingUser = null,
  oauthProviders = { google: false, github: false },
  initialMode = "signin",
  initialAuthError = null,
  defaultOrgId = "org_default",
  defaultWorkspaceId = "ws_default",
  onBackToLanding,
  onAuthSuccess,
  onVerifyLoginSuccess,
  onSignOut,
  onApiKeyAuth,
  onContinueDemo,
}) => {
  const [mode, setMode] = useState<"signin" | "register">(
    allowSignup && initialMode === "register" ? "register" : "signin"
  );
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [fullName, setFullName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(() => {
    if (initialAuthError) {
      return (
        OAUTH_ERROR_MESSAGES[initialAuthError] ||
        "Authentication failed. Please try signing in again."
      );
    }
    return null;
  });
  const [oauthNotice, setOauthNotice] = useState<string | null>(null);

  const [verifyPassword, setVerifyPassword] = useState("");
  const [verifyLoading, setVerifyLoading] = useState(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);

  const [apiKeyOpen, setApiKeyOpen] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [apiKeyOrgId, setApiKeyOrgId] = useState(defaultOrgId || "org_default");
  const [apiKeyWorkspaceId, setApiKeyWorkspaceId] = useState(
    defaultWorkspaceId || "ws_default"
  );
  const [apiKeyLoading, setApiKeyLoading] = useState(false);
  const [apiKeyError, setApiKeyError] = useState<string | null>(null);

  useEffect(() => {
    setMode(allowSignup && initialMode === "register" ? "register" : "signin");
  }, [allowSignup, initialMode]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const url = new URL(window.location.href);
    const paramError = url.searchParams.get("auth_error");
    if (paramError) {
      setError(
        OAUTH_ERROR_MESSAGES[paramError] ||
          "Authentication failed. Please try signing in again."
      );
      url.searchParams.delete("auth_error");
      const cleaned = url.pathname + (url.search ? url.search : "") + url.hash;
      window.history.replaceState({}, document.title, cleaned);
    }
  }, []);

  const activeMode = allowSignup ? mode : "signin";
  const showStepUpRequired = Boolean(
    loginGateEnabled && !loginVerified && pendingUser
  );

  async function handleVerifyLogin(event: React.FormEvent) {
    event.preventDefault();
    if (!pendingUser) return;
    setVerifyError(null);
    setVerifyLoading(true);
    try {
      const response = await fetch("/api/auth/verify-login", {
        method: "POST",
        credentials: "include",
        headers: buildWorkspaceHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          confirm: true,
          email: pendingUser.email,
          ...(verifyPassword ? { password: verifyPassword } : {}),
        }),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        setVerifyError(
          (body && typeof body.detail === "string" && body.detail) ||
            "Login verification failed."
        );
        return;
      }
      if (onVerifyLoginSuccess && body?.authenticated === true && body.login_verified === true && body.user) {
        setVerifyPassword("");
        onVerifyLoginSuccess(body.user as AuthUser);
      } else {
        setVerifyError("Login verification was not confirmed.");
      }
    } catch {
      setVerifyError("Network error while confirming login verification.");
    } finally {
      setVerifyLoading(false);
    }
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setOauthNotice(null);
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

  function handleOAuthClick(provider: "google" | "github") {
    setError(null);
    if (provider === "google") {
      if (oauthProviders.google) {
        window.location.assign("/api/auth/oauth/google/start");
        return;
      }
      setOauthNotice(
        "Google OAuth is not configured on this server. Set BASELINEX_GOOGLE_CLIENT_ID and BASELINEX_GOOGLE_CLIENT_SECRET in .env to enable it."
      );
      return;
    }

    if (oauthProviders.github) {
      window.location.assign("/api/auth/oauth/github/start");
      return;
    }
    setOauthNotice(
      "GitHub OAuth is not configured on this server. Set BASELINEX_GITHUB_OAUTH_CLIENT_ID and BASELINEX_GITHUB_OAUTH_CLIENT_SECRET in .env to enable it."
    );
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
      onApiKeyAuth?.(cleanedKey, cleanOrg, cleanWs);
    } catch {
      setApiKeyError("Network error while verifying API key.");
    } finally {
      setApiKeyLoading(false);
    }
  }

  if (showStepUpRequired && pendingUser) {
    return (
      <div className="min-h-screen w-full bg-[#0A0A0C] text-zinc-100 flex flex-col px-6 sm:px-10 py-7 overflow-y-auto">
        <header className="w-full flex items-center justify-between">
          <button
            type="button"
            onClick={onBackToLanding}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-zinc-400 hover:text-zinc-100 transition-colors"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Back to home</span>
          </button>

          <div className="inline-flex items-center gap-2 text-xs text-zinc-400">
            <ShieldCheck className="h-3.5 w-3.5 text-indigo-400" />
            <span className="font-medium text-zinc-200">BaseLineX</span>
          </div>
        </header>

        <main className="flex-1 flex flex-col items-center justify-center py-8">
          <div className="w-full max-w-[420px] flex flex-col gap-6">
            <div className="flex flex-col gap-2">
              <div className="inline-flex w-fit items-center gap-1.5 rounded-full bg-indigo-500/10 border border-indigo-500/25 px-3 py-1 text-[11px] font-mono uppercase tracking-[0.12em] text-indigo-300">
                <ShieldAlert className="h-3.5 w-3.5" />
                <span>Step-Up Verification</span>
              </div>
              <h1 className="text-3xl font-bold tracking-tight text-zinc-50">
                Login Required
              </h1>
              <p className="text-sm text-zinc-400">
                Confirm your identity for{" "}
                <span className="font-mono text-zinc-200">{pendingUser.email}</span>{" "}
                before entering the workspace.
              </p>
            </div>

            <div className="bg-[#111114] border border-white/[0.08] rounded-2xl p-6 flex flex-col gap-4">
              <div className="rounded-lg bg-[#070709] border border-white/[0.08] px-3.5 py-2.5 flex items-center justify-between text-xs">
                <span className="text-zinc-400">Tenant Scope</span>
                <span className="font-mono text-zinc-200">
                  {pendingUser.org_id}/{pendingUser.workspace_id}
                </span>
              </div>

              <form onSubmit={handleVerifyLogin} className="flex flex-col gap-3.5">
                <label className="flex flex-col gap-1.5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium text-zinc-300">
                      Workspace password
                    </span>
                    <span className="text-[11px] font-mono text-zinc-500">
                      optional for OAuth
                    </span>
                  </div>
                  <div className="relative">
                    <Lock className="h-3.5 w-3.5 text-zinc-500 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="password"
                      value={verifyPassword}
                      onChange={(e) => setVerifyPassword(e.target.value)}
                      placeholder="Confirm password or continue OAuth"
                      autoComplete="current-password"
                      className="w-full h-10 pl-9 pr-3.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                    />
                  </div>
                </label>

                {verifyError && (
                  <div
                    role="alert"
                    className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
                  >
                    {verifyError}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={verifyLoading}
                  className="h-10 w-full rounded-full bg-indigo-500 hover:bg-indigo-400 disabled:opacity-50 text-xs font-medium text-white flex items-center justify-center gap-1.5 transition-colors"
                >
                  {verifyLoading ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>Verifying login...</span>
                    </>
                  ) : (
                    <>
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      <span>Confirm &amp; enter workspace</span>
                    </>
                  )}
                </button>
              </form>

              {onSignOut && (
                <button
                  type="button"
                  onClick={onSignOut}
                  className="h-9 w-full rounded-full bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-300 flex items-center justify-center gap-1.5 transition-colors"
                >
                  <LogOut className="h-3.5 w-3.5 text-zinc-400" />
                  <span>Sign out &amp; switch account</span>
                </button>
              )}
            </div>
          </div>
        </main>
      </div>
    );
  }

  return (
    <div className="min-h-screen w-full bg-[#0A0A0C] text-zinc-100 flex flex-col px-6 sm:px-10 py-7 overflow-y-auto">
      {/* Top-left Back Navigation */}
      <header className="w-full flex items-center justify-between">
        <button
          type="button"
          onClick={onBackToLanding}
          className="inline-flex items-center gap-1.5 text-xs font-medium text-zinc-400 hover:text-zinc-100 transition-colors"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to home</span>
        </button>

        <div className="inline-flex items-center gap-2 text-xs text-zinc-400">
          <ShieldCheck className="h-3.5 w-3.5 text-indigo-400" />
          <span className="font-medium text-zinc-200">BaseLineX</span>
        </div>
      </header>

      {/* Spacious Editorial Single-Column Container */}
      <main className="flex-1 flex flex-col items-center justify-center py-8">
        <div className="w-full max-w-[420px] flex flex-col gap-6">
          <div className="flex flex-col gap-1.5">
            {loginGateEnabled && (
              <div className="inline-flex w-fit items-center gap-1.5 rounded-full bg-indigo-500/10 border border-indigo-500/25 px-3 py-1 mb-1 text-[11px] font-mono uppercase tracking-[0.12em] text-indigo-300">
                <ShieldAlert className="h-3.5 w-3.5" />
                <span>Login Required</span>
              </div>
            )}
            <h1 className="text-3xl font-bold tracking-tight text-zinc-50">
              {activeMode === "register"
                ? "Create your account"
                : "Welcome back"}
            </h1>
            <p className="text-sm text-zinc-400">
              {activeMode === "register"
                ? "Provision a tenant-isolated workspace for parity verification."
                : "Sign in to access your modernization workspace and audit ledger."}
            </p>
          </div>

          <div className="bg-[#111114] border border-white/[0.08] rounded-2xl p-6 flex flex-col gap-4">
            <form onSubmit={handleSubmit} className="flex flex-col gap-3.5">
              {activeMode === "register" && (
                <label className="flex flex-col gap-1.5">
                  <span className="text-xs font-medium text-zinc-300">
                    Full name
                  </span>
                  <div className="relative">
                    <User className="h-3.5 w-3.5 text-zinc-500 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      required
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                      placeholder="Ada Lovelace"
                      autoComplete="name"
                      className="w-full h-10 pl-9 pr-3.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                    />
                  </div>
                </label>
              )}

              <label className="flex flex-col gap-1.5">
                <span className="text-xs font-medium text-zinc-300">Email</span>
                <div className="relative">
                  <Mail className="h-3.5 w-3.5 text-zinc-500 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="engineer@company.com"
                    autoComplete="email"
                    className="w-full h-10 pl-9 pr-3.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                  />
                </div>
              </label>

              <label className="flex flex-col gap-1.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-medium text-zinc-300">
                    Password
                  </span>
                  {activeMode === "register" && (
                    <span className="text-[11px] font-mono text-zinc-500">
                      min 8 chars
                    </span>
                  )}
                </div>
                <div className="relative">
                  <Lock className="h-3.5 w-3.5 text-zinc-500 absolute left-3.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type={showPassword ? "text" : "password"}
                    required
                    minLength={activeMode === "register" ? 8 : 1}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="••••••••••••"
                    autoComplete={
                      activeMode === "register"
                        ? "new-password"
                        : "current-password"
                    }
                    className="w-full h-10 pl-9 pr-10 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((prev) => !prev)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    className="absolute right-3 top-1/2 -translate-y-1/2 text-zinc-500 hover:text-zinc-200 transition-colors"
                  >
                    {showPassword ? (
                      <EyeOff className="h-3.5 w-3.5" />
                    ) : (
                      <Eye className="h-3.5 w-3.5" />
                    )}
                  </button>
                </div>
              </label>

              {activeMode === "register" && (
                <div className="grid grid-cols-2 gap-2.5 pt-0.5">
                  <label className="flex flex-col gap-1">
                    <span className="text-[11px] font-medium text-zinc-400">
                      Organization <span className="text-zinc-600">(opt)</span>
                    </span>
                    <div className="relative">
                      <Building2 className="h-3.5 w-3.5 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                      <input
                        type="text"
                        value={orgName}
                        onChange={(e) => setOrgName(e.target.value)}
                        placeholder="Acme Corp"
                        className="w-full h-9 pl-8 pr-2.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                      />
                    </div>
                  </label>

                  <label className="flex flex-col gap-1">
                    <span className="text-[11px] font-medium text-zinc-400">
                      Workspace <span className="text-zinc-600">(opt)</span>
                    </span>
                    <div className="relative">
                      <Layers className="h-3.5 w-3.5 text-zinc-500 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                      <input
                        type="text"
                        value={workspaceName}
                        onChange={(e) => setWorkspaceName(e.target.value)}
                        placeholder="Core API"
                        className="w-full h-9 pl-8 pr-2.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs text-zinc-100 placeholder:text-zinc-600"
                      />
                    </div>
                  </label>
                </div>
              )}

              {error && (
                <div
                  role="alert"
                  className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
                >
                  {error}
                </div>
              )}

              <button
                type="submit"
                disabled={loading}
                className="mt-1 h-10 w-full rounded-full bg-indigo-500 hover:bg-indigo-400 disabled:opacity-50 text-xs font-medium text-white flex items-center justify-center gap-1.5 transition-colors"
              >
                {loading ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    <span>
                      {activeMode === "register"
                        ? "Creating account..."
                        : "Signing in..."}
                    </span>
                  </>
                ) : (
                  <>
                    <span>
                      {activeMode === "register" ? "Create account" : "Sign in"}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5" />
                  </>
                )}
              </button>
            </form>

            {/* Hairline OR Divider */}
            <div className="relative flex items-center py-0.5">
              <div className="flex-grow border-t border-white/[0.08]" />
              <span className="mx-3 shrink text-[11px] font-mono uppercase tracking-wider text-zinc-500">
                or
              </span>
              <div className="flex-grow border-t border-white/[0.08]" />
            </div>

            {/* Stacked Social & Demo Pill Buttons */}
            <div className="flex flex-col gap-2.5">
              <button
                type="button"
                disabled={!oauthProviders.google}
                title={oauthProviders.google ? undefined : "Google sign-in is unavailable. Use email or GitHub."}
                onClick={() => handleOAuthClick("google")}
                className="h-10 w-full rounded-full disabled:opacity-50 disabled:cursor-not-allowed bg-[#070709] hover:bg-white/[0.04] border border-white/[0.1] hover:border-white/[0.2] text-xs font-medium text-zinc-100 flex items-center justify-center gap-2 transition-colors"
              >
                <GoogleGlyph />
                <span>{oauthProviders.google ? "Continue with Google" : "Google sign-in unavailable"}</span>
              </button>

              <button
                type="button"
                disabled={!oauthProviders.github}
                title={oauthProviders.github ? undefined : "GitHub sign-in is unavailable. Use email."}
                onClick={() => handleOAuthClick("github")}
                className="h-10 w-full rounded-full disabled:opacity-50 disabled:cursor-not-allowed bg-[#070709] hover:bg-white/[0.04] border border-white/[0.1] hover:border-white/[0.2] text-xs font-medium text-zinc-100 flex items-center justify-center gap-2 transition-colors"
              >
                <GitHubGlyph />
                <span>{oauthProviders.github ? "Continue with GitHub" : "GitHub sign-in unavailable"}</span>
              </button>

              {!authRequired && onContinueDemo && (
                <button
                  type="button"
                  onClick={onContinueDemo}
                  className="h-10 w-full rounded-full bg-emerald-500/10 hover:bg-emerald-500/15 border border-emerald-500/25 hover:border-emerald-500/40 text-xs font-medium text-emerald-300 flex items-center justify-center gap-1.5 transition-colors"
                >
                  <span>Explore Live Demo</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            {oauthNotice && (
              <div
                role="status"
                className="rounded-lg border border-indigo-500/25 bg-indigo-500/10 px-3 py-2 text-[11px] text-indigo-200 leading-relaxed"
              >
                {oauthNotice}
              </div>
            )}

            {/* Collapsible API Key Sign-In (disabled when strict Login Gate requires user verification) */}
            {onApiKeyAuth && !loginGateEnabled && (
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
                      className="w-full h-9 px-3 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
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
                        className="w-full h-8 px-2.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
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
                        className="w-full h-8 px-2.5 rounded-lg bg-[#070709] border border-white/[0.08] focus:border-indigo-500/60 focus:outline-none text-xs font-mono text-zinc-100 placeholder:text-zinc-600"
                      />
                    </label>
                  </div>

                  {apiKeyError && (
                    <div
                      role="alert"
                      className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-300"
                    >
                      {apiKeyError}
                    </div>
                  )}

                  <button
                    type="submit"
                    disabled={apiKeyLoading}
                    className="h-9 w-full rounded-full bg-[#070709] hover:bg-white/[0.04] border border-white/[0.12] hover:border-white/[0.2] disabled:opacity-50 text-xs font-medium text-zinc-200 flex items-center justify-center gap-1.5 transition-colors"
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
            )}
          </div>

          {/* Mode Switcher Footer */}
          {allowSignup && (
            <p className="text-center text-xs text-zinc-400">
              {activeMode === "signin" ? (
                <>
                  New to BaseLineX?{" "}
                  <button
                    type="button"
                    onClick={() => {
                      setMode("register");
                      setError(null);
                      setOauthNotice(null);
                    }}
                    className="text-indigo-400 hover:text-indigo-300 font-medium transition-colors"
                  >
                    Create an account
                  </button>
                </>
              ) : (
                <>
                  Already have an account?{" "}
                  <button
                    type="button"
                    onClick={() => {
                      setMode("signin");
                      setError(null);
                      setOauthNotice(null);
                    }}
                    className="text-indigo-400 hover:text-indigo-300 font-medium transition-colors"
                  >
                    Sign in
                  </button>
                </>
              )}
            </p>
          )}
        </div>
      </main>
    </div>
  );
};
