import { useEffect, useRef, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { ArrowRight, Check, ChevronRight, Code2, FileCode2, FolderArchive, GitBranch, GitFork, Github, ListTree, Loader2, Search, ShieldAlert, Upload } from "lucide-react";
import type { BatchNodeStatus, RepoFileEntry, RepoScanResponse } from "../types/modernize";
import { DependencyGraph } from "./DependencyGraph";
import "./repository.css";

interface RepositoryPageProps {
  scan: RepoScanResponse | null;
  selected: RepoFileEntry | null;
  busy: boolean;
  error: string | null;
  statuses: Record<string, BatchNodeStatus>;
  onUpload: (file: File) => Promise<void>;
  onImport: (url: string, branch?: string) => Promise<void>;
  onSelect: (entry: RepoFileEntry) => void;
  onClear: () => void;
  onContinue: () => void;
}

export function RepositoryPage({ scan, selected, busy, error, statuses, onUpload, onImport, onSelect, onClear, onContinue }: RepositoryPageProps) {
  const reducedMotion = useReducedMotion();
  const [method, setMethod] = useState<"github" | "zip">("github");
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [localError, setLocalError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [view, setView] = useState<"graph" | "files">("graph");
  const [query, setQuery] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  // Measure the actual request; a timer never declares a scan complete.
  useEffect(() => {
    if (!busy) return;
    const start = Date.now();
    setElapsed(0);
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [busy]);

  const upload = (file?: File) => {
    if (!file || busy) return;
    setLocalError(null);
    if (!file.name.toLowerCase().endsWith(".zip")) { setLocalError("Choose a ZIP archive of your repository."); return; }
    if (file.size > 10 * 1024 * 1024) { setLocalError("Your archive exceeds the 10 MB upload limit."); return; }
    void onUpload(file);
  };
  const displayedError = localError || error;
  const files = scan?.files.filter(file => file.relative_path.toLowerCase().includes(query.toLowerCase())) ?? [];
  const dependents = scan?.files.filter(file => selected && file.dependencies.includes(selected.relative_path)) ?? [];
  const currentStep = scan ? 1 : 0;

  return <div className="rs-page">
    <div className="rs-content">
      <nav className="rs-steps" aria-label="Modernization progress"><ol>
        {["Import", "Explore", "Verify", "Review"].map((step, index) => <li key={step} aria-current={index === currentStep ? "step" : undefined} className={index < currentStep ? "rs-complete" : ""}>
          <span className="rs-step-number">{index < currentStep ? <Check size={13} aria-hidden="true" /> : `0${index + 1}`}</span><span>{step}</span>{index < 3 && <ChevronRight size={13} aria-hidden="true" />}
        </li>)}
      </ol></nav>
      <motion.header className="rs-heading" initial={reducedMotion ? false : { opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.25 }}>
        <div><p className="rs-eyebrow"><GitBranch size={14} aria-hidden="true" /> Repository / {scan ? "Explore" : "Import"}</p>
          <h1>{scan ? "See how your code connects." : "Start with your repository."}</h1>
          <p className="rs-lead">{scan ? "Explore the map, choose a module, then take it into verification." : "Bring your code. Map the dependencies. Choose what to modernize."}</p>
        </div>
        {scan ? <button type="button" className="rs-button rs-secondary" disabled={busy} onClick={() => { onClear(); setQuery(""); setLocalError(null); }}>Import another repository</button> : <button type="button" className="rs-text-button" disabled={busy} onClick={onContinue}><Code2 size={15} />Use single-file workbench<ArrowRight size={15} /></button>}
      </motion.header>

      {displayedError && <div className="rs-error" role="alert"><ShieldAlert size={18} aria-hidden="true" /><div><strong>We couldn’t import this repository.</strong><p>{displayedError}</p></div></div>}

      {!scan ? <div className="rs-import-layout">
        <section className="rs-card rs-import" aria-labelledby="rs-import-title">
          <div className="rs-card-icon"><FolderArchive size={23} aria-hidden="true" /></div>
          <h2 id="rs-import-title">Your code starts here.</h2><p className="rs-muted">Import from GitHub or upload a repository archive.</p>
          <div className="rs-methods" role="group" aria-label="Import source">
            <button type="button" aria-pressed={method === "github"} disabled={busy} onClick={() => { setMethod("github"); setLocalError(null); }}><Github size={16} />GitHub</button>
            <button type="button" aria-pressed={method === "zip"} disabled={busy} onClick={() => { setMethod("zip"); setLocalError(null); }}><Upload size={16} />ZIP archive</button>
          </div>
          {method === "github" ? <form className="rs-import-form" onSubmit={event => { event.preventDefault(); if (busy || !url.trim()) return; setLocalError(null); void onImport(url.trim(), branch.trim() || undefined); }}>
            <label htmlFor="rs-repo-url">Repository URL</label><input id="rs-repo-url" type="url" placeholder="https://github.com/owner/repository" required value={url} disabled={busy} onChange={event => setUrl(event.target.value)} />
            <details><summary>Branch options</summary><label htmlFor="rs-branch">Branch <span className="rs-muted">(optional)</span></label><input id="rs-branch" placeholder="Repository default" value={branch} disabled={busy} onChange={event => setBranch(event.target.value)} /></details>
            <button type="submit" className="rs-button rs-primary" disabled={busy || !url.trim()}>{busy ? <Loader2 size={16} className="animate-spin" /> : <GitFork size={16} />}{busy ? "Importing repository…" : "Import and explore"}{!busy && <ArrowRight size={16} />}</button>
          </form> : <div className="rs-upload-area">
            <input ref={input} type="file" accept=".zip,application/zip" aria-label="Repository ZIP archive" className="sr-only" disabled={busy} onChange={event => { upload(event.target.files?.[0]); event.target.value = ""; }} />
            <button type="button" className={`rs-dropzone ${dragging ? "rs-dragging" : ""}`} disabled={busy} onClick={() => input.current?.click()} onDragOver={event => { event.preventDefault(); if (!busy) setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={event => { event.preventDefault(); setDragging(false); upload(event.dataTransfer.files[0]); }}>
              {busy ? <Loader2 size={26} className="animate-spin" /> : <Upload size={26} />}<strong>{busy ? "Scanning your archive…" : "Drop a ZIP here or browse"}</strong><span>Up to 10 MB</span>
            </button>
          </div>}
          <p className="rs-import-note">Python, JavaScript, Java, and C# source files. Importing scans code; verification runs in the next step.</p>
        </section>
        <section className={`rs-map-preview ${busy ? "rs-scanning" : ""}`} aria-label="Repository map introduction">
          <div className="rs-preview-lines" aria-hidden="true"><span /><span /><span /></div><div className="rs-map-icon"><GitFork size={32} aria-hidden="true" /></div>
          <p className="rs-eyebrow">{busy ? "Discovering connections" : "From repository to clarity"}</p><h2>{busy ? "Reading your repository." : "The bigger picture starts here."}</h2>
          <p className="rs-muted">{busy ? "Waiting for the scanner to return files, imports, and findings. Your real graph appears when the scan finishes." : "Your dependency map will appear here after import. Select a module to see its imports, risk findings, and place in the verification queue."}</p>
          <p className="rs-scan-status" role="status" aria-live="polite">{busy ? <><Loader2 size={14} className="animate-spin" />Scan in progress<span aria-hidden="true"> · {elapsed}s</span></> : <><Check size={14} />Import first. Explore at your own pace.</>}</p>
        </section>
      </div> : <>
        <div className="rs-repo-toolbar"><div className="rs-repo-summary"><GitFork size={17} /><strong>Repository map</strong><span>{scan.total_files} files</span><span>{scan.dependency_edges.length} connections</span></div>
          <div className="rs-methods" role="group" aria-label="Repository view"><button type="button" aria-pressed={view === "graph"} onClick={() => setView("graph")}><GitFork size={15} />Graph</button><button type="button" aria-pressed={view === "files"} onClick={() => setView("files")}><ListTree size={15} />Files</button></div>
        </div>
        {scan.truncated && <p className="rs-scope-note" role="status"><ShieldAlert size={16} />This scan reached a scanner limit. {scan.skipped_files ?? 0} files were skipped; the map covers the returned files only.</p>}
        <div className="rs-explore-layout">
          <section className="rs-card rs-graph-canvas" aria-label={view === "graph" ? "Repository dependency canvas" : "Repository files"}>
            {scan.files.length === 0 ? <div className="rs-empty"><FolderArchive size={28} /><h2>No supported source files found.</h2><p>Try a repository containing Python, JavaScript, Java, or C# files.</p></div> : view === "graph" ? <DependencyGraph files={scan.files} edges={scan.dependency_edges} selectedPath={selected?.relative_path ?? null} statuses={statuses} onSelectFile={onSelect} /> : <div className="rs-file-browser"><label className="rs-search"><Search size={16} /><span className="sr-only">Find a module</span><input type="search" placeholder="Find a module…" value={query} onChange={event => setQuery(event.target.value)} /></label><div className="rs-file-list">{files.map(file => <button type="button" key={file.relative_path} aria-pressed={selected?.relative_path === file.relative_path} onClick={() => onSelect(file)}><FileCode2 size={17} /><span><strong>{file.relative_path}</strong><small>{file.language} · {file.line_count} lines · {file.dependencies.length} dependencies</small></span><span className="rs-risk">Risk {file.risk_score}</span></button>)}{files.length === 0 && <p className="rs-muted">No modules match “{query}”.</p>}</div></div>}
          </section>
          <aside className="rs-card rs-module" aria-label="Selected module details">
            {selected ? <><p className="rs-eyebrow">Selected module</p><h2>{selected.relative_path}</h2><p className="rs-muted">{selected.language} · {selected.line_count} lines · Queue #{selected.modernization_order}</p>
              <dl><div><dt>Risk score</dt><dd>{selected.risk_score} patterns</dd></div><div><dt>Dependencies</dt><dd>{selected.dependencies.length}</dd></div><div><dt>Used by</dt><dd>{dependents.length} modules</dd></div></dl>
              <details><summary>Dependencies &amp; dependents</summary><h3>Imports</h3>{selected.dependencies.length ? <ul>{selected.dependencies.map(path => <li key={path}>{path}</li>)}</ul> : <p>No internal dependencies.</p>}<h3>Used by</h3>{dependents.length ? <ul>{dependents.map(file => <li key={file.relative_path}><button type="button" className="rs-module-link" onClick={() => onSelect(file)}>{file.relative_path}</button></li>)}</ul> : <p>No internal dependents.</p>}</details>
              <details><summary>Static findings ({selected.risk_findings.length})</summary>{selected.risk_findings.length ? <ul>{selected.risk_findings.map((finding, index) => <li key={index}>{finding}</li>)}</ul> : <p>No deprecated patterns detected by this scan.</p>}</details>
              <button type="button" className="rs-button rs-primary rs-continue" onClick={onContinue}>Continue to verification<ArrowRight size={16} /></button><p className="rs-caption">Review source and execution settings before running.</p>
            </> : <div className="rs-empty"><FileCode2 size={26} /><h2>Choose a module.</h2><p>Select a graph node or a file to inspect its connections.</p></div>}
          </aside>
        </div>
        <p className="rs-bottom-note">Connections show internal imports detected by static analysis. Policies, batch runs, and migration estimates are available in verification.</p>
      </>}
    </div>
  </div>;
}
