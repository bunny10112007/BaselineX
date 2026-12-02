import React, { useCallback, useEffect, useRef, useState } from "react";
import { MotionConfig } from "framer-motion";
import { BarChart3, Code2, Command, PanelLeftClose, PanelLeftOpen, PanelRightClose, PanelRightOpen, Search, ShieldCheck, Terminal, X } from "lucide-react";
import { AuditDashboard } from "./components/AuditDashboard";
import { ModernizerWorkspace } from "./components/ModernizerWorkspace";
import { TerminalPane } from "./components/TerminalPane";
import { WorkspaceBar } from "./components/WorkspaceBar";
import {
  WORKSPACE_CHANGE_EVENT,
  apiFetch,
  getDefaultWorkspaceConfig,
  loadWorkspaceConfig,
  saveWorkspaceConfig,
  type TerminalEntry,
  type WorkspaceConfig,
} from "./types/workspace";

type AppView = "workbench" | "audit";

export function App() {
  const [sessionId] = useState(() => `bx_${Math.random().toString(36).slice(2, 10)}`);
  const [activeView, setActiveView] = useState<AppView>("workbench");
  const [terminalOpen, setTerminalOpen] = useState(true);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [commandQuery, setCommandQuery] = useState("");
  const commandDialogRef = useRef<HTMLDialogElement>(null);
  const commandInputRef = useRef<HTMLInputElement>(null);
  const [terminalWidth, setTerminalWidth] = useState(440);
  const [terminalCwd, setTerminalCwd] = useState("workspace");
  const [backendOnline, setBackendOnline] = useState<boolean | null>(null);
  const [authEnabled, setAuthEnabled] = useState<boolean | null>(null);
  const [workspaceConfig, setWorkspaceConfig] = useState<WorkspaceConfig>(() =>
    loadWorkspaceConfig()
  );
  const [workspaceScopeKey, setWorkspaceScopeKey] = useState(() => {
    const initial = loadWorkspaceConfig();
    return `${initial.org_id}|${initial.workspace_id}|${initial.api_key}`;
  });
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
    const timer = window.setTimeout(() => {
      setWorkspaceScopeKey(
        `${workspaceConfig.org_id.trim() || "org_default"}|${workspaceConfig.workspace_id.trim() || "ws_default"}|${workspaceConfig.api_key.trim()}`
      );
    }, 300);
    return () => window.clearTimeout(timer);
  }, [workspaceConfig]);

  const handleWorkspaceChange = useCallback((next: WorkspaceConfig) => {
    setWorkspaceConfig(next);
    saveWorkspaceConfig(next);
  }, []);

  const handleWorkspaceReset = useCallback(() => {
    const defaults = getDefaultWorkspaceConfig();
    setWorkspaceConfig(defaults);
    saveWorkspaceConfig(defaults);
  }, []);

  // Sync real backend CWD and health status on initial load
  useEffect(() => {
    const controller = new AbortController();
    apiFetch("/api/health", { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return (await res.json()) as {
          status?: string;
          cwd?: string;
          auth_enabled?: boolean;
        };
      })
      .then((data) => {
        setBackendOnline(true);
        if (data.cwd) setTerminalCwd(data.cwd);
        if (typeof data.auth_enabled === "boolean") setAuthEnabled(data.auth_enabled);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setBackendOnline(false);
      });
    return () => {
      controller.abort();
    };
  }, []);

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
    { label: "Open modernization workbench", detail: "Workspace", icon: Code2, run: () => setActiveView("workbench") },
    { label: "Open audit ledger & metrics", detail: "Workspace", icon: BarChart3, run: () => setActiveView("audit") },
    { label: terminalOpen ? "Hide terminal" : "Open terminal", detail: "Ctrl + `", icon: Terminal, run: () => setTerminalOpen(v => !v) },
    { label: sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar", detail: "Layout", icon: sidebarCollapsed ? PanelLeftOpen : PanelLeftClose, run: () => setSidebarCollapsed(v => !v) },
  ].filter(item => (item.label + " " + item.detail).toLowerCase().includes(commandQuery.trim().toLowerCase()));

  const runCommand = (run: () => void) => {
    closeCommands();
    run();
  };

  return (
    <MotionConfig reducedMotion="user">
      <div className="h-screen w-screen overflow-hidden flex flex-col bg-[var(--bx-canvas)] text-[var(--bx-ink)]">
        <header className="bx-topbar shrink-0 border-b border-[var(--bx-border)] flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <div className="bx-brand-mark shrink-0">
              <ShieldCheck className="w-4 h-4" />
            </div>
            <span className="font-semibold tracking-tight text-sm text-[var(--bx-ink)]">BaseLineX</span>
            <span className="hidden sm:inline text-[var(--bx-muted)]">/</span>
            <span className="hidden sm:inline text-xs text-[var(--bx-muted)] truncate">
              {activeView === "workbench" ? "Modernization" : "Audit ledger"}
            </span>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button type="button" onClick={openCommands} className="bx-command-trigger" aria-label="Open command palette (Ctrl or Command K)" title="Command palette (Ctrl / Cmd + K)">
              <Search className="w-3.5 h-3.5" />
              <span className="hidden md:inline">Search commands</span>
              <kbd className="hidden md:inline">⌘ / Ctrl K</kbd>
            </button>
            <div
              className="hidden md:flex items-center gap-2 text-xs text-[var(--bx-muted)] px-2.5 py-1 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)]"
              title="FastAPI backend status"
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  backendOnline === true
                    ? "bg-[var(--bx-pass)]"
                    : backendOnline === false
                    ? "bg-[var(--bx-fail)]"
                    : "bg-[var(--bx-signal)]"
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

            <button
              type="button"
              onClick={() => setTerminalOpen((v) => !v)}
              aria-expanded={terminalOpen}
              aria-label={terminalOpen ? "Hide terminal" : "Open terminal"}
              title="Toggle PowerShell drawer (Ctrl+`)"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs font-medium text-[var(--bx-ink)] transition-colors"
            >
              {terminalOpen ? (
                <>
                  <PanelRightClose className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
                  <span className="hidden sm:inline">Hide terminal</span>
                </>
              ) : (
                <>
                  <PanelRightOpen className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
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
            <div className="bx-sidebar-footer">
              <button type="button" onClick={openCommands} className="bx-nav-item" aria-label="Command palette" title="Command palette">
                <Command className="w-4 h-4 shrink-0" /><span className="bx-sidebar-copy">Commands</span>
              </button>
              <div className="bx-sidebar-copy bx-sidebar-meta">MODERNIZE · VERIFY</div>
            </div>
          </aside>
          <main className="bx-main flex-1 min-w-0 flex flex-col overflow-hidden">
            {activeView === "workbench" ? (
              <ModernizerWorkspace
                onRunInTerminal={(cmd) => void handleRunTerminalCommand(cmd)}
              />
            ) : (
              <AuditDashboard workspaceScopeKey={workspaceScopeKey} />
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
          <div className="bx-command-hint"><span>Enter to run · Tab to navigate</span><span>Esc to close</span></div>
        </dialog>
      </div>
    </MotionConfig>
  );
}

export default App;
