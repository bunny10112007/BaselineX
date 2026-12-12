import React, { useEffect, useRef, useState } from "react";
import { ShieldAlert, Terminal, Trash2 } from "lucide-react";
import type { TerminalEntry } from "../types/workspace";

interface TerminalPaneProps {
  width: number;
  cloudMode?: boolean;
  cwd: string;
  entries: TerminalEntry[];
  draftCommand: string;
  onDraftChange: (cmd: string) => void;
  onRunCommand: (cmd: string) => Promise<void>;
  onClear: () => void;
  isRunning: boolean;
}

export const TerminalPane: React.FC<TerminalPaneProps> = ({
  width,
  cloudMode = false,
  cwd,
  entries,
  draftCommand,
  onDraftChange,
  onRunCommand,
  onClear,
  isRunning,
}) => {
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [historyIdx, setHistoryIdx] = useState<number>(-1);

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [entries]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cmd = draftCommand.trim();
    if (!cmd || isRunning) return;
    setHistoryIdx(-1);
    onDraftChange("");
    await onRunCommand(cmd);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowUp" && entries.length > 0) {
      e.preventDefault();
      const next = historyIdx === -1 ? entries.length - 1 : Math.max(0, historyIdx - 1);
      setHistoryIdx(next);
      onDraftChange(entries[next].command);
    } else if (e.key === "ArrowDown" && historyIdx !== -1) {
      e.preventDefault();
      if (historyIdx >= entries.length - 1) {
        setHistoryIdx(-1);
        onDraftChange("");
      } else {
        const next = historyIdx + 1;
        setHistoryIdx(next);
        onDraftChange(entries[next].command);
      }
    }
  };

  return (
    <aside
      aria-label="Filtered PowerShell terminal"
      style={{ "--bx-term-w": `${width}px` } as React.CSSProperties}
      className="flex w-full h-64 lg:h-auto lg:w-[var(--bx-term-w)] shrink-0 bg-[var(--bx-well)] border-t lg:border-t-0 lg:border-l border-[var(--bx-border)] flex-col font-mono text-xs"
      onClick={() => inputRef.current?.focus()}
    >
      <div className="h-10 px-3 border-b border-[var(--bx-border)] flex items-center justify-between bg-[var(--bx-panel)] shrink-0">
        <div className="flex items-center gap-2 text-[var(--bx-ink)]">
          <Terminal className="w-3.5 h-3.5 text-[var(--bx-signal)]" />
          <span className="font-medium">Terminal</span>
          <span className="text-[10px] text-[var(--bx-muted)]">PowerShell</span>
        </div>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            onClear();
          }}
          title="Clear terminal output"
          aria-label="Clear terminal output"
          className="p-1.5 rounded hover:bg-white/10 text-[var(--bx-muted)] hover:text-[var(--bx-ink)] transition-colors"
        >
          <Trash2 className="w-3.5 h-3.5" />
        </button>
      </div>

      <div ref={scrollRef} className="flex-1 p-3.5 overflow-y-auto space-y-3 text-zinc-300">
        <div className="text-[var(--bx-muted)] leading-relaxed">
          {cloudMode ? "The hosted app has no interactive shell. Use Run parity check with a configured execution runner, or run exported tests on your computer." : "Filtered verification shell. Destructive commands are blocked before execution."}
        </div>

        {entries.map((item) => (
          <div key={item.id} className="space-y-1">
            <div className="text-zinc-400 break-all">
              <span className="text-[var(--bx-signal)]">PS {item.cwd}&gt;</span>{" "}
              <span className="text-[var(--bx-ink)]">{item.command}</span>
            </div>
            {item.stdout && (
              <pre className="whitespace-pre-wrap break-words text-zinc-300 pl-2 border-l border-[var(--bx-border)]">
                {item.stdout}
              </pre>
            )}
            {item.stderr && (
              <div
                className={`whitespace-pre-wrap break-words pl-2 border-l ${
                  item.blocked
                    ? "border-indigo-500/50 text-indigo-300 flex items-start gap-1.5"
                    : "border-rose-500/50 text-rose-400"
                }`}
              >
                {item.blocked && <ShieldAlert className="w-3.5 h-3.5 shrink-0 mt-0.5" />}
                <span>{item.stderr}</span>
              </div>
            )}
          </div>
        ))}

        <form onSubmit={handleSubmit} className="flex items-center gap-1.5 pt-1">
          <span className="text-[var(--bx-signal)] shrink-0 max-w-[180px] truncate" title={cwd}>
            PS {cwd}&gt;
          </span>
          <input
            ref={inputRef}
            type="text"
            value={draftCommand}
            onChange={(e) => onDraftChange(e.target.value)}
            onKeyDown={handleKeyDown}
            disabled={isRunning || cloudMode}
            aria-label="Terminal command input"
            placeholder={cloudMode ? "Available in local development" : isRunning ? "Running command..." : "Run pytest or inspect files"}
            className="flex-1 min-w-0 bg-transparent text-[var(--bx-ink)] placeholder:text-zinc-600 focus:outline-none"
            autoComplete="off"
            spellCheck={false}
          />
        </form>
      </div>
    </aside>
  );
};
