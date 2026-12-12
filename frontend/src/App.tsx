import React, { useCallback, useEffect, useRef, useState } from "react";
import { MotionConfig } from "framer-motion";
import { BarChart3, Code2, Command, FileCode2, LogIn, LogOut, PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Search, Settings, ShieldCheck, Terminal, User, X } from "lucide-react";
const AuditDashboard = React.lazy(() => import("./components/AuditDashboard").then(module => ({ default: module.AuditDashboard })));
import { AuthPage } from "./components/AuthPage";
import { LandingPage } from "./components/LandingPage";
import { ModernizerWorkspace } from "./components/ModernizerWorkspace";
import { OnboardingModal } from "./components/OnboardingModal";
import { TerminalPane } from "./components/TerminalPane";
import { WorkspaceBar } from "./components/WorkspaceBar";
import {
  AUTH_REQUIRED_EVENT,
  WORKSPACE_CHANGE_EVENT,
  apiFetch,
  buildWorkspaceHeaders,
  getDefaultWorkspaceConfig,
  loadWorkspaceConfig,
  saveWorkspaceConfig,
  type AuthLoginResponse,
  type AuthStatusResponse,
  type AuthUser,
  type OAuthProvidersStatus,
  type TerminalEntry,
  type WorkspaceConfig,
} from "./types/workspace";

type AppView = "workbench" | "audit" | "settings";
type EntryView = "landing" | "auth" | "workspace";

export function App() {
  const [sessionId] = useState(() => `bx_${Math.random().toString(36).slice(2, 10)}`);
  const [activeView, setActiveView] = useState<AppView>("workbench");
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [commandQuery, setCommandQuery] = useState("");
  const commandDialogRef = useRef<HTMLDialogElement>(null);
  const commandInputRef = useRef<HTMLInputElement>(null);
  const [terminalWidth, setTerminalWidth] = useState(440);
  const [terminalCwd, setTerminalCwd] = useState("workspace");
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null);
  const [cloudMode, setCloudMode] = useState(false);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [authEnabled, setAuthEnabled] = useState<boolean | null>(null);
  const [authRequired, setAuthRequired] = useState(false);
  const [loginGateEnabled, setLoginGateEnabled] = useState(false);
  const [loginVerified, setLoginVerified] = useState(false);
  const [allowSignup, setAllowSignup] = useState(true);
  const [oauthProviders, setOauthProviders] = useState<OAuthProvidersStatus>({
    google: false,
    github: false,
  });
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [initialAuthError, setInitialAuthError] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    return new URLSearchParams(window.location.search).get("auth_error");
  });
  const [entryView, setEntryView] = useState<EntryView>("landing");
  const [authInitialMode, setAuthInitialMode] = useState<"signin" | "register">("signin");
  const [workspaceConfig, setWorkspaceConfig] = useState<WorkspaceConfig>(() =>
    loadWorkspaceConfig()
  );
  const [scopeRevision, setScopeRevision] = useState(0);
  const workspaceScopeKey = String(scopeRevision);
  const [terminalEntries, setTerminalEntries] = useState<TerminalEntry[]>([]);
  const [terminalDraft, setTerminalDraft] = useState("");
  const [isRunningCmd, setIsRunningCmd] = useState(false);

  const isResizingRef = useRef(false);

  useEffect(() => {
    const syncWorkspace = () => {
      setWorkspaceConfig(loadWorkspaceConfig());
    };
    window.addEventListener(WORKSPACE_CHANGE_EVENT, syncWorkspace);
    return () => window.removeEventListener(WORKSPACE_CHANGE_EVENT, syncWorkspace);
  }, []);

  useEffect(() => {
    const onAuthRequired = () => {
      setAuthUser(null);
      setLoginVerified(false);
      setAuthInitialMode("signin");
      setEntryView("auth");
    };
    window.addEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onAuthRequired);
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setScopeRevision(value => value + 1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [workspaceConfig]);

  const handleWorkspaceChange = useCallback(
    (next: WorkspaceConfig) => {
      const normalized = authUser
        ? {
            ...next,
            org_id: authUser.org_id,
            workspace_id: authUser.workspace_id,
          }
        : next;
      setWorkspaceConfig(normalized);
      saveWorkspaceConfig(normalized);
    },
    [authUser]
  );

  const handleWorkspaceReset = useCallback(() => {
    const defaults = getDefaultWorkspaceConfig();
    const next = authUser
      ? {
          ...defaults,
          org_id: authUser.org_id,
          workspace_id: authUser.workspace_id,
        }
      : defaults;
    setWorkspaceConfig(next);
    saveWorkspaceConfig(next);
  }, [authUser]);

  const handleAuthSuccess = useCallback((auth: AuthLoginResponse) => {
    setAuthUser(auth.user);
    const gateActive =
      typeof auth.login_gate_enabled === "boolean"
        ? auth.login_gate_enabled
        : loginGateEnabled;
    if (typeof auth.login_gate_enabled === "boolean") {
      setLoginGateEnabled(auth.login_gate_enabled);
    }
    const verified = auth.login_verified === true;
    setLoginVerified(verified);
    setInitialAuthError(null);
    setWorkspaceConfig((prev) => {
      const next: WorkspaceConfig = {
        ...prev,
        api_key: "",
        org_id: auth.user.org_id,
        workspace_id: auth.user.workspace_id,
      };
      saveWorkspaceConfig(next);
      return next;
    });
    if (!gateActive || verified) {
      setEntryView("workspace");
    } else {
      setEntryView("auth");
    }
  }, [loginGateEnabled]);

  const handleVerifyLoginSuccess = useCallback((user: AuthUser) => {
    setAuthUser(user);
    setLoginVerified(true);
    setInitialAuthError(null);
    setWorkspaceConfig((prev) => {
      const next: WorkspaceConfig = {
        ...prev,
        api_key: "",
        org_id: user.org_id,
        workspace_id: user.workspace_id,
      };
      saveWorkspaceConfig(next);
      return next;
    });
    setEntryView("workspace");
  }, []);

  const handleApiKeyAuth = useCallback(
    (apiKey: string, orgId: string, workspaceId: string) => {
      if (authRequired || loginGateEnabled) {
        return;
      }
      setAuthUser(null);
      setLoginVerified(false);
      setInitialAuthError(null);
      setEntryView("workspace");
      setWorkspaceConfig((prev) => {
        const next: WorkspaceConfig = {
          ...prev,
          api_key: apiKey,
          org_id: orgId,
          workspace_id: workspaceId,
        };
        saveWorkspaceConfig(next);
        return next;
      });
    },
    [authRequired, loginGateEnabled]
  );

  const handleSignOut = useCallback(async () => {
    try {
      await fetch("/api/auth/logout", {
        method: "POST",
        credentials: "include",
        headers: buildWorkspaceHeaders(),
      });
    } catch {
      // Clear local credentials even if network request fails
    }
    setAuthUser(null);
    setLoginVerified(false);
    setInitialAuthError(null);
    setWorkspaceConfig((prev) => {
      const next: WorkspaceConfig = {
        ...prev,
        api_key: "",
        llm_api_key: "",
      };
      saveWorkspaceConfig(next);
      return next;
    });
    setEntryView("landing");
  }, []);

  // Sync real backend CWD, health status, and session/OAuth state on initial load
  useEffect(() => {
    const controller = new AbortController();
    Promise.allSettled([
      apiFetch("/api/health", { signal: controller.signal }),
      apiFetch("/api/auth/me", { signal: controller.signal }),
    ])
      .then(async ([healthOutcome, meOutcome]) => {
        if (controller.signal.aborted) return;

        let gateEnabled = false;
        let requiredFlag = false;
        let loginGateFlag = false;

        if (healthOutcome.status === "fulfilled" && healthOutcome.value.ok) {
          const healthData = (await healthOutcome.value.json()) as {
            cwd?: string;
            cloud_mode?: boolean;
            auth_enabled?: boolean;
            auth_required?: boolean;
            login_gate_enabled?: boolean;
            allow_signup?: boolean;
          };
          setBackendOnline(true);
          if (healthData.cwd) setTerminalCwd(healthData.cwd);
          if (typeof healthData.cloud_mode === "boolean") {
            setCloudMode(healthData.cloud_mode);
          }
          if (typeof healthData.auth_enabled === "boolean") {
            setAuthEnabled(healthData.auth_enabled);
            gateEnabled = healthData.auth_enabled;
          }
          if (typeof healthData.auth_required === "boolean") {
            setAuthRequired(healthData.auth_required);
            requiredFlag = healthData.auth_required;
          }
          if (typeof healthData.login_gate_enabled === "boolean") {
            setLoginGateEnabled(healthData.login_gate_enabled);
            loginGateFlag = healthData.login_gate_enabled;
          }
          if (typeof healthData.allow_signup === "boolean") {
            setAllowSignup(healthData.allow_signup);
          }
        } else {
          setBackendOnline(false);
        }

        if (meOutcome.status === "fulfilled" && meOutcome.value.ok) {
          const meData = (await meOutcome.value.json()) as AuthStatusResponse;
          setAuthRequired(meData.auth_required);
          setAllowSignup(meData.allow_signup);
          requiredFlag = meData.auth_required;
          if (typeof meData.login_gate_enabled === "boolean") {
            setLoginGateEnabled(meData.login_gate_enabled);
            loginGateFlag = meData.login_gate_enabled;
          }
          const isVerified = meData.login_verified === true;
          setLoginVerified(isVerified);
          if (meData.oauth_providers) {
            setOauthProviders(meData.oauth_providers);
          }

          if (meData.authenticated === true && meData.user) {
            setAuthUser(meData.user);
            setWorkspaceConfig((prev) => {
              if (
                !prev.api_key && prev.org_id === meData.user!.org_id &&
                prev.workspace_id === meData.user!.workspace_id
              ) {
                return prev;
              }
              const next: WorkspaceConfig = {
                ...prev,
                api_key: "",
                org_id: meData.user!.org_id,
                workspace_id: meData.user!.workspace_id,
                llm_api_key: "",
              };
              saveWorkspaceConfig(next);
              return next;
            });
            if (!loginGateFlag || isVerified) {
              setEntryView("workspace");
            } else {
              setAuthInitialMode("signin");
              setEntryView("auth");
            }
            return;
          }
        }

        setAuthUser(null);
        setLoginVerified(false);
        const currentCfg = loadWorkspaceConfig();
        const hasUrlAuthError =
          Boolean(initialAuthError) ||
          (typeof window !== "undefined" &&
            Boolean(new URLSearchParams(window.location.search).get("auth_error")));

        if (hasUrlAuthError) {
          setAuthInitialMode("signin");
          setEntryView("auth");
          return;
        }

        if (!loginGateFlag && !requiredFlag && gateEnabled && currentCfg.api_key.trim()) {
          try {
            const probe = await fetch("/api/usage", {
              signal: controller.signal,
              credentials: "include",
              headers: buildWorkspaceHeaders(undefined, currentCfg),
            });
            if (probe.ok) {
              setEntryView("workspace");
              return;
            }
          } catch {
            // Ignore probe error and fall through to landing page
          }
        }

        setEntryView("landing");
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setAuthChecking(false);
        }
      });

    return () => {
      controller.abort();
    };
  }, [initialAuthError]);

  const openCommands = useCallback(() => {
    const dialog = commandDialogRef.current;
    if (!dialog || dialog.open) return;
    setCommandQuery("");
    dialog.showModal();
    commandInputRef.current?.focus();
  }, []);

  const closeCommands = () => commandDialogRef.current?.close();

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        openCommands();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [openCommands]);

  // Keyboard shortcut: Ctrl+` toggles the PowerShell drawer
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.key === "`") {
        e.preventDefault();
        setTerminalOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Resizable terminal drawer mouse handling
  useEffect(() => {
    const onMouseMove = (e: MouseEvent) => {
      if (!isResizingRef.current) return;
      const nextWidth = Math.min(680, Math.max(320, window.innerWidth - e.clientX));
      setTerminalWidth(nextWidth);
    };
    const onMouseUp = () => {
      isResizingRef.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
    window.addEventListener("mousemove", onMouseMove);
    window.addEventListener("mouseup", onMouseUp);
    return () => {
      window.removeEventListener("mousemove", onMouseMove);
      window.removeEventListener("mouseup", onMouseUp);
      isResizingRef.current = false;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, []);

  const startResize = () => {
    isResizingRef.current = true;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
  };

  const handleRunTerminalCommand = useCallback(
    async (cmd: string) => {
      const trimmed = cmd.trim();
      if (!trimmed) return;
      setTerminalOpen(true);
      setIsRunningCmd(true);
      try {
        const res = await apiFetch(
          "/api/terminal/exec",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              session_id: sessionId,
              command: trimmed,
              cwd: terminalCwd === "workspace" ? null : terminalCwd,
            }),
          },
          workspaceConfig
        );

        if (!res.ok) {
          const errBody = (await res.json().catch(() => null)) as { detail?: string } | null;
          const detail = errBody?.detail || `Terminal request failed (HTTP ${res.status}).`;
          setBackendOnline(true);
          setTerminalEntries((prev) => [
            ...prev,
            {
              id: `t_${Date.now()}_http_${res.status}`,
              cwd: terminalCwd,
              command: trimmed,
              stdout: "",
              stderr: detail,
              exitCode: res.status,
              blocked: res.status === 403,
            },
          ]);
          return;
        }

        const data = (await res.json()) as {
          command: string;
          cwd: string;
          stdout: string;
          stderr: string;
          exit_code: number;
          blocked: boolean;
        };

        setBackendOnline(true);
        setTerminalCwd(data.cwd);
        setTerminalEntries((prev) => [
          ...prev,
          {
            id: `t_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
            cwd: data.cwd,
            command: data.command,
            stdout: data.stdout,
            stderr: data.stderr,
            exitCode: data.exit_code,
            blocked: data.blocked,
          },
        ]);
      } catch (err) {
        const msg =
          err instanceof Error
            ? err.message
            : "Cannot reach backend on port 8000. Run scripts/dev.ps1.";
        if (err instanceof TypeError) {
          setBackendOnline(false);
        }
        setTerminalEntries((prev) => [
          ...prev,
          {
            id: `t_${Date.now()}_err`,
            cwd: terminalCwd,
            command: trimmed,
            stdout: "",
            stderr: msg,
            exitCode: 500,
            blocked: false,
          },
        ]);
      } finally {
        setIsRunningCmd(false);
      }
    },
    [sessionId, terminalCwd, workspaceConfig]
  );

  const commands = [
    { id: "settings", icon: Settings, label: "AI and GitHub settings", hint: "Settings", run: () => setActiveView("settings") },
    { label: "Open modernization workbench", detail: "Workspace", icon: Code2, run: () => setActiveView("workbench") },
    { label: "Open audit ledger & metrics", detail: "Workspace", icon: BarChart3, run: () => setActiveView("audit") },
    { label: "Open CI & policy onboarding", detail: ".baselinex.yml", icon: FileCode2, run: () => setOnboardingOpen(true) },
    { label: terminalOpen ? "Hide terminal" : "Open terminal", detail: "Ctrl + `", icon: Terminal, run: () => setTerminalOpen(v => !v) },
    { label: sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar", detail: "Layout", icon: sidebarCollapsed ? PanelLeftOpen : PanelLeftClose, run: () => setSidebarCollapsed(v => !v) },
  ].filter(item => (item.label + " " + item.detail).toLowerCase().includes(commandQuery.trim().toLowerCase()));

  const runCommand = (run: () => void) => {
    closeCommands();
    run();
  };

  if (authChecking) {
    return (
      <div className="h-screen w-screen bg-[#0A0A0C] text-zinc-400 flex items-center justify-center">
        <div className="flex items-center gap-2.5 text-xs font-mono">
          <span className="h-2 w-2 rounded-full bg-indigo-500 animate-pulse" />
          <span>Initializing workspace session...</span>
        </div>
      </div>
    );
  }

  if (entryView === "landing") {
    return (
      <MotionConfig reducedMotion="user">
        <LandingPage
          allowSignup={allowSignup}
          authRequired={authRequired || Boolean(authEnabled) || loginGateEnabled}
          onSignIn={() => {
            setAuthInitialMode("signin");
            setInitialAuthError(null);
            setEntryView("auth");
          }}
          onCreateAccount={() => {
            setAuthInitialMode(allowSignup ? "register" : "signin");
            setInitialAuthError(null);
            setEntryView("auth");
          }}
          onExploreDemo={
            authEnabled === false && !authRequired && !loginGateEnabled
              ? () => setEntryView("workspace")
              : undefined
          }
        />
      </MotionConfig>
    );
  }

  const gateBlocksWorkspace = Boolean(
    (loginGateEnabled && (!authUser || !loginVerified)) ||
      (authRequired && !authUser) ||
      (authEnabled && !authUser && !workspaceConfig.api_key.trim())
  );

  if (entryView === "auth" || gateBlocksWorkspace) {
    return (
      <MotionConfig reducedMotion="user">
        <AuthPage
          authRequired={authRequired || Boolean(authEnabled) || loginGateEnabled}
          allowSignup={allowSignup}
          loginGateEnabled={loginGateEnabled}
          loginVerified={loginVerified}
          pendingUser={authUser}
          oauthProviders={oauthProviders}
          initialMode={authInitialMode}
          initialAuthError={initialAuthError}
          defaultOrgId={workspaceConfig.org_id}
          defaultWorkspaceId={workspaceConfig.workspace_id}
          onBackToLanding={() => {
            setInitialAuthError(null);
            setEntryView("landing");
          }}
          onAuthSuccess={handleAuthSuccess}
          onVerifyLoginSuccess={handleVerifyLoginSuccess}
          onSignOut={handleSignOut}
          onApiKeyAuth={authRequired || loginGateEnabled ? undefined : handleApiKeyAuth}
          onContinueDemo={
            authEnabled === false && !authRequired && !loginGateEnabled
              ? () => setEntryView("workspace")
              : undefined
          }
        />
      </MotionConfig>
    );
  }

  return (
    <MotionConfig reducedMotion="user">
      <div className="h-screen w-screen overflow-hidden flex flex-col bg-[#0A0A0C] text-zinc-100">
        <header className="bx-topbar shrink-0 border-b border-white/[0.08] flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="bx-brand-mark shrink-0">
              <ShieldCheck className="w-4 h-4" />
            </div>
            <span className="font-semibold tracking-tight text-sm text-zinc-100">BaseLineX</span>
            <span className="hidden sm:inline text-zinc-600">/</span>
            <span className="hidden sm:inline text-xs text-zinc-400 truncate">
              {activeView === "workbench" ? "Modernization" : activeView === "settings" ? "Workspace settings" : "Audit ledger"}
            </span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={openCommands}
              className="bx-command-trigger"
              aria-label="Open command palette (Ctrl or Command K)"
              title="Command palette (Ctrl / Cmd + K)"
            >
              <Search className="w-3.5 h-3.5" />
              <span className="hidden md:inline">Search commands</span>
              <kbd className="hidden md:inline">Ctrl K</kbd>
            </button>
            <div
              className="hidden md:flex h-8 items-center gap-2 text-xs text-zinc-400 px-2.5 rounded-md bg-[#070709] border border-white/[0.08]"
              title="FastAPI backend status"
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  backendOnline === true
                    ? "bg-emerald-500"
                    : backendOnline === false
                    ? "bg-rose-500"
                    : "bg-indigo-500"
                }`}
              />
              <span>
                {backendOnline === true
                  ? "API ready"
                  : backendOnline === false
                  ? "API offline"
                  : "Connecting"}
              </span>
            </div>

            {authUser ? (
              <div className="flex items-center gap-1.5">
                <div
                  className="hidden sm:flex h-8 items-center gap-1.5 px-2.5 rounded-md bg-[#070709] border border-white/[0.08] text-xs"
                  title={`${authUser.full_name} (${authUser.email})`}
                >
                  <User className="w-3.5 h-3.5 text-indigo-400 shrink-0" />
                  <span className="text-zinc-200 max-w-[140px] truncate font-mono text-[11px]">
                    {authUser.email}
                  </span>
                  <span className="text-[10px] font-mono text-zinc-500 px-1.5 py-0.5 rounded bg-[#111114] border border-white/[0.08]">
                    {authUser.org_id}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={handleSignOut}
                  className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-300 hover:text-zinc-100 transition-colors"
                >
                  <LogOut className="w-3.5 h-3.5 text-zinc-400" />
                  <span className="hidden sm:inline">Sign out</span>
                </button>
              </div>
            ) : authEnabled && workspaceConfig.api_key.trim() ? (
              <button
                type="button"
                onClick={handleSignOut}
                className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs text-zinc-300 hover:text-zinc-100 transition-colors"
              >
                <LogOut className="w-3.5 h-3.5 text-zinc-400" />
                <span className="hidden sm:inline">Sign out</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setAuthInitialMode("signin");
                  setInitialAuthError(null);
                  setEntryView("auth");
                }}
                className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-indigo-500/15 hover:bg-indigo-500/25 border border-indigo-500/30 text-xs font-medium text-indigo-200 transition-colors"
              >
                <LogIn className="w-3.5 h-3.5 text-indigo-400" />
                <span>Sign in</span>
              </button>
            )}

            <button
              type="button"
              onClick={() => setOnboardingOpen(true)}
              aria-label="Workspace onboarding and CI setup"
              title="Download .baselinex.yml & GitHub Actions workflow"
              className="h-8 inline-flex items-center gap-1.5 px-2.5 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-200 transition-colors"
            >
              <FileCode2 className="w-3.5 h-3.5 text-indigo-400" />
              <span className="hidden sm:inline">CI Setup</span>
            </button>

            <button
              type="button"
              onClick={() => setTerminalOpen((v) => !v)}
              aria-expanded={terminalOpen}
              aria-label={terminalOpen ? "Hide terminal" : "Open terminal"}
              title="Toggle PowerShell drawer (Ctrl+`)"
              className="h-8 inline-flex items-center gap-1.5 px-3 rounded-md bg-[#070709] hover:bg-white/[0.04] border border-white/[0.08] hover:border-white/[0.15] text-xs font-medium text-zinc-100 transition-colors"
            >
              {terminalOpen ? (
                <>
                  <PanelRightClose className="w-3.5 h-3.5 text-indigo-400" />
                  <span className="hidden sm:inline">Hide terminal</span>
                </>
              ) : (
                <>
                  <PanelRightOpen className="w-3.5 h-3.5 text-indigo-400" />
                  <span className="hidden sm:inline">Open terminal</span>
                </>
              )}
            </button>
          </div>
        </header>

        {/* Minimalist Workspace & API Key Bar */}
        <WorkspaceBar
          config={workspaceConfig}
          authEnabled={authEnabled}
          authenticatedUser={authUser}
          onChange={handleWorkspaceChange}
          onReset={handleWorkspaceReset}
        />

        {/* Main Split Workbench + Resizable Terminal Drawer */}
        <div className="flex-1 flex flex-col lg:flex-row min-h-0 overflow-hidden">
          <aside className={`bx-sidebar ${sidebarCollapsed ? "bx-sidebar-collapsed" : ""}`}>
            <div className="bx-sidebar-heading">
              <span className="bx-sidebar-copy">Workspace</span>
              <button type="button" className="bx-sidebar-toggle" aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!sidebarCollapsed} onClick={() => setSidebarCollapsed(v => !v)}>
                {sidebarCollapsed ? <PanelLeftOpen className="w-4 h-4" /> : <PanelLeftClose className="w-4 h-4" />}
              </button>
            </div>
            <nav aria-label="Workspace sections" className="bx-nav">
              <button type="button" className="bx-nav-item" aria-current={activeView === "workbench" ? "page" : undefined} aria-label="Workbench" title="Workbench" onClick={() => setActiveView("workbench")}>
                <Code2 className="w-4 h-4 shrink-0" />
                <span className="bx-sidebar-copy">Workbench</span>
              </button>
              <button type="button" className="bx-nav-item" aria-current={activeView === "audit" ? "page" : undefined} aria-label="Audit Ledger & Metrics" title="Audit Ledger & Metrics" onClick={() => setActiveView("audit")}>
                <BarChart3 className="w-4 h-4 shrink-0" />
                <span className="bx-sidebar-copy">Audit &amp; metrics</span>
              </button>
            </nav>
              <button type="button" className="bx-nav-item" aria-current={activeView === "settings" ? "page" : undefined} aria-label="AI and GitHub settings" onClick={() => setActiveView("settings")}>
                <Settings className="w-4 h-4 shrink-0" />
                <span className="bx-sidebar-copy">AI &amp; GitHub</span>
              </button>
            <div className="bx-sidebar-footer">
              <button type="button" onClick={openCommands} className="bx-nav-item" aria-label="Command palette" title="Command palette">
                <Command className="w-4 h-4 shrink-0" /><span className="bx-sidebar-copy">Commands</span>
              </button>
              <div className="bx-sidebar-copy bx-sidebar-meta">MODERNIZE AND VERIFY</div>
            </div>
          </aside>
          <main className="bx-main flex-1 min-w-0 flex flex-col overflow-hidden">
            <div className="flex-1 min-h-0 flex-col" style={{ display: activeView === "workbench" ? "flex" : "none" }}>
              <ModernizerWorkspace
                key={`${authUser?.id ?? "automation"}|${workspaceConfig.org_id}|${workspaceConfig.workspace_id}`}
                cloudMode={cloudMode}
                onOpenSettings={() => setActiveView("settings")}
                onRunInTerminal={(cmd) => void handleRunTerminalCommand(cmd)}
              />
            </div>
            {activeView !== "workbench" && (
              <React.Suspense fallback={<p role="status" className="p-6 text-sm text-zinc-400">Loading workspace…</p>}>
                <AuditDashboard key={activeView} initialTab={activeView === "settings" ? "usage" : "ledger"} workspaceScopeKey={workspaceScopeKey} />
              </React.Suspense>
            )}
          </main>

          {terminalOpen && (
            <>
              <div
                role="separator"
                aria-orientation="vertical"
                aria-label="Resize terminal drawer"
                onMouseDown={startResize}
                className="hidden lg:block w-1 shrink-0 cursor-col-resize bg-transparent hover:bg-[var(--bx-signal)]/40 transition-colors"
              />
              <TerminalPane
                width={terminalWidth}
                cloudMode={cloudMode}
                cwd={terminalCwd}
                entries={terminalEntries}
                draftCommand={terminalDraft}
                onDraftChange={setTerminalDraft}
                onRunCommand={handleRunTerminalCommand}
                onClear={() => setTerminalEntries([])}
                isRunning={isRunningCmd}
              />
            </>
          )}
        </div>
        <dialog ref={commandDialogRef} className="bx-command-dialog" aria-label="Command palette" onClose={() => setCommandQuery("")} onClick={event => { if (event.target === event.currentTarget) closeCommands(); }}>
          <div className="bx-command-search">
            <Search className="w-4 h-4 shrink-0 text-[var(--bx-muted)]" />
            <input ref={commandInputRef} value={commandQuery} onChange={event => setCommandQuery(event.target.value)} placeholder="Type a command..." aria-label="Search commands" onKeyDown={event => { if (event.key === "Enter" && commands[0]) { event.preventDefault(); runCommand(commands[0].run); } }} />
            <button type="button" onClick={closeCommands} aria-label="Close command palette"><X className="w-4 h-4" /></button>
          </div>
          <div className="bx-command-results">
            <p className="bx-eyebrow">Quick actions</p>
            {commands.map(item => (
              <button type="button" key={item.label} className="bx-command-option" onClick={() => runCommand(item.run)}>
                <item.icon className="w-4 h-4 shrink-0" />
                <span>{item.label}</span><span className="bx-command-detail">{item.detail}</span>
              </button>
            ))}
            {!commands.length && <p className="p-3 text-xs text-[var(--bx-muted)]">No matching commands.</p>}
          </div>
          <div className="bx-command-hint"><span>Enter to run, Tab to navigate</span><span>Esc to close</span></div>
        </dialog>
        <OnboardingModal
          isOpen={onboardingOpen}
          orgId={authUser?.org_id || workspaceConfig.org_id}
          workspaceId={authUser?.workspace_id || workspaceConfig.workspace_id}
          onClose={() => setOnboardingOpen(false)}
        />
      </div>
    </MotionConfig>
  );
}

export default App;
