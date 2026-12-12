import React, { useEffect, useState } from "react";
import { apiFetch } from "../types/workspace";

import type { ConnectedGitHubRepository as Repository, GitHubConnectionStatus, GitHubRepositoriesResponse } from "../types/github";
interface Props {
  token: string;
  selectedRepository: string;
  onTokenSaved: () => void;
  onConnectionChange: (login: string | null) => void;
  onRepository: (name: string, branch: string) => void;
}
async function checked<T>(response: Response): Promise<T> {
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "GitHub connection request failed.");
  return body;
}
export function GitHubConnectionPanel({ token, selectedRepository, onTokenSaved, onConnectionChange, onRepository }: Props) {
  const [login, setLogin] = useState<string | null>(null);
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [page, setPage] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function loadRepositories(nextPage: number, signal?: AbortSignal) {
    const data = await checked<GitHubRepositoriesResponse>(await apiFetch(`/api/github/repositories?page=${nextPage}`, { signal }));
    setRepositories(previous => nextPage === 1 ? data.repositories : [...previous, ...data.repositories]);
    setPage(nextPage); setHasMore(data.has_more);
  }
  useEffect(() => {
    const controller = new AbortController(); setBusy(true);
    void (async () => {
      try {
        const data = await checked<GitHubConnectionStatus>(await apiFetch("/api/github/connection", { signal: controller.signal }));
        setLogin(data.login); onConnectionChange(data.connected ? data.login : null);
        if (data.connected) await loadRepositories(1, controller.signal);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Connection unavailable.");
      } finally { if (!controller.signal.aborted) setBusy(false); }
    })();
    return () => controller.abort();
  }, [onConnectionChange]);
  async function connect() {
    setBusy(true); setError(null);
    try {
      const data = await checked<GitHubConnectionStatus>(await apiFetch("/api/github/connection", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: token.trim() }),
      }));
      setLogin(data.login); onConnectionChange(data.login); onTokenSaved();
      await loadRepositories(1);
    } catch (failure) { setError(failure instanceof Error ? failure.message : "Connection failed."); }
    finally { setBusy(false); }
  }
  async function disconnect() {
    setBusy(true); setError(null);
    try {
      await checked<GitHubConnectionStatus>(await apiFetch("/api/github/connection", { method: "DELETE" }));
      setLogin(null); onConnectionChange(null); setRepositories([]); setHasMore(false); onTokenSaved();
    } catch (failure) { setError(failure instanceof Error ? failure.message : "Disconnect failed."); }
    finally { setBusy(false); }
  }
  return <div className="space-y-2 rounded-md border border-[var(--bx-border)] bg-[var(--bx-well)] p-3 text-xs">
    <div className="flex items-center justify-between gap-3">
      <span>{login ? `Connected as ${login}` : "Connect your GitHub account"}</span>
      <button type="button" disabled={busy || (!login && !token.trim())} onClick={() => void (login ? disconnect() : connect())}
        className="rounded bg-brand-500 px-3 py-1.5 text-bx-on-accent disabled:opacity-50">
        {busy ? "Loading…" : login ? "Disconnect" : "Connect GitHub"}
      </button>
    </div>
    <p className="text-[var(--bx-muted)]">Sign in to BaseLineX, enter a token below, then connect to reuse it. Saved tokens are encrypted on the server.</p>
    {login && <>
      <label className="block" htmlFor="connected-github-repository">Choose a writable repository</label>
      <select id="connected-github-repository" value={repositories.some(repo => repo.full_name === selectedRepository) ? selectedRepository : ""}
        disabled={busy} className="w-full rounded bg-[var(--bx-well)] border border-[var(--bx-border)] p-2"
        onChange={event => { const repo = repositories.find(item => item.full_name === event.target.value); if (repo) onRepository(repo.full_name, repo.default_branch); }}>
        <option value="">Select repository</option>
        {repositories.map(repo => <option key={repo.full_name} value={repo.full_name}>{repo.full_name}{repo.private ? " (private)" : ""}</option>)}
      </select>
      {!busy && !repositories.length && <p>No writable repositories were returned. Check token access and organization approval.</p>}
      {hasMore && <button type="button" disabled={busy} onClick={() => {
        setBusy(true); setError(null);
        void loadRepositories(page + 1).catch(failure => setError(failure.message)).finally(() => setBusy(false));
      }}>Load more repositories</button>}
    </>}
    {error && <p role="alert" className="text-rose-300">{error}</p>}
  </div>;
}
