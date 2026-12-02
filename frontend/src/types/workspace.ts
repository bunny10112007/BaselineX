export interface TerminalEntry {
  id: string;
  cwd: string;
  command: string;
  stdout: string;
  stderr: string;
  exitCode: number;
  blocked: boolean;
}

export const DEFAULT_ORG_ID = "org_default";
export const DEFAULT_WORKSPACE_ID = "ws_default";
export const WORKSPACE_STORAGE_KEY = "baselinex.workspace.v1";

export interface WorkspaceConfig {
  org_id: string;
  workspace_id: string;
  api_key: string;
}

export function getDefaultWorkspaceConfig(): WorkspaceConfig {
  return {
    org_id: DEFAULT_ORG_ID,
    workspace_id: DEFAULT_WORKSPACE_ID,
    api_key: "",
  };
}

export function loadWorkspaceConfig(): WorkspaceConfig {
  const fallback = getDefaultWorkspaceConfig();
  if (typeof window === "undefined") {
    return fallback;
  }
  try {
    const raw = window.localStorage.getItem(WORKSPACE_STORAGE_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<WorkspaceConfig> | null;
    if (!parsed || typeof parsed !== "object") return fallback;
    return {
      org_id:
        typeof parsed.org_id === "string" && parsed.org_id.trim()
          ? parsed.org_id.trim()
          : DEFAULT_ORG_ID,
      workspace_id:
        typeof parsed.workspace_id === "string" && parsed.workspace_id.trim()
          ? parsed.workspace_id.trim()
          : DEFAULT_WORKSPACE_ID,
      api_key: typeof parsed.api_key === "string" ? parsed.api_key : "",
    };
  } catch {
    return fallback;
  }
}

export function saveWorkspaceConfig(config: WorkspaceConfig): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(WORKSPACE_STORAGE_KEY, JSON.stringify(config));
  } catch {
    // Ignore private browsing or storage quota errors
  }
}

export function buildWorkspaceHeaders(
  extraHeaders?: HeadersInit,
  config?: WorkspaceConfig
): Headers {
  const active = config ?? loadWorkspaceConfig();
  const headers = new Headers(extraHeaders);
  headers.set("X-BaseLineX-Org-Id", active.org_id.trim() || DEFAULT_ORG_ID);
  headers.set("X-BaseLineX-Workspace-Id", active.workspace_id.trim() || DEFAULT_WORKSPACE_ID);
  const trimmedKey = active.api_key.trim();
  if (trimmedKey) {
    headers.set("X-API-Key", trimmedKey);
  }
  return headers;
}

export function apiFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  config?: WorkspaceConfig
): Promise<Response> {
  const headers = buildWorkspaceHeaders(init.headers, config);
  return fetch(input, { ...init, headers });
}
