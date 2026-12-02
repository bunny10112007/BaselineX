import React, { useCallback, useEffect, useRef, useState } from "react";
import { MotionConfig } from "framer-motion";
import { BarChart3, Code2, PanelRightClose, PanelRightOpen, ShieldCheck } from "lucide-react";
import { AuditDashboard } from "./components/AuditDashboard";
import { ModernizerWorkspace } from "./components/ModernizerWorkspace";
import { TerminalPane } from "./components/TerminalPane";
import { WorkspaceBar } from "./components/WorkspaceBar";
import {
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

  return (
    <MotionConfig reducedMotion="user">
      <div className="h-screen w-screen overflow-hidden flex flex-col bg-[var(--bx-canvas)] text-[var(--bx-ink)]">
        {/* Top Workbench Bar */}
        <header className="h-12 shrink-0 px-4 border-b border-[var(--bx-border)] bg-[var(--bx-panel)] flex items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-7 h-7 rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] flex items-center justify-center shrink-0">
              <ShieldCheck className="w-4 h-4 text-[var(--bx-signal)]" />
            </div>
            <span className="font-semibold tracking-tight text-sm text-[var(--bx-ink)]">
              BaseLineX
            </span>

            <nav
              role="tablist"
              aria-label="Workspace sections"
              className="ml-2 inline-flex items-center rounded-md bg-[var(--bx-well)] border border-[var(--bx-border)] p-0.5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={activeView === "workbench"}
                onClick={() => setActiveView("workbench")}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition-colors ${
                  activeView === "workbench"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <Code2 className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
                <span>Workbench</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeView === "audit"}
                onClick={() => setActiveView("audit")}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-xs font-medium transition-colors ${
                  activeView === "audit"
                    ? "bg-[var(--bx-panel)] text-[var(--bx-ink)]"
                    : "text-[var(--bx-muted)] hover:text-[var(--bx-ink)]"
                }`}
              >
                <BarChart3 className="w-3.5 h-3.5 text-[var(--bx-pass)]" />
                <span>Audit Ledger &amp; Metrics</span>
              </button>
            </nav>
          </div>

          <div className="flex items-center gap-3 shrink-0">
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
              title="Toggle PowerShell drawer (Ctrl+`)"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--bx-well)] hover:bg-white/5 border border-[var(--bx-border)] text-xs font-medium text-[var(--bx-ink)] transition-colors"
            >
              {terminalOpen ? (
                <>
                  <PanelRightClose className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
                  <span>Hide terminal</span>
                </>
              ) : (
                <>
                  <PanelRightOpen className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
                  <span>Open terminal</span>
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
          <main className="flex-1 min-w-0 flex flex-col overflow-hidden">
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
      </div>
    </MotionConfig>
  );
}

export default App;
