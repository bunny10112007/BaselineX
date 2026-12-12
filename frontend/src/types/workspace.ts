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
export const WORKSPACE_CHANGE_EVENT = "baselinex:workspace-changed";
export const AUTH_REQUIRED_EVENT = "baselinex:auth-required";

export type LlmProviderType = "gemini" | "openai_compatible";

export interface AuthUser {
  id: string;
  email: string;
  full_name: string;
  org_id: string;
  workspace_id: string;
  role: string;
  created_at: string;
}

export interface OAuthProvidersStatus {
  google: boolean;
  github: boolean;
}

export interface AuthStatusResponse {
  authenticated: boolean;
  auth_required: boolean;
  login_gate_enabled: boolean;
  login_verified: boolean;
  allow_signup: boolean;
  oauth_providers?: OAuthProvidersStatus;
  user: AuthUser | null;
}

export interface AuthLoginResponse {
  user: AuthUser;
  expires_at: string;
  login_verified: boolean;
  login_gate_enabled: boolean;
}

export interface TenantApiKeyRecord {
  id: string;
  key_prefix: string;
  label: string;
  org_id: string;
  workspace_id: string;
  created_by: string;
  revoked: boolean;
  created_at: string;
}

export interface ListTenantApiKeysResponse {
  org_id: string;
  workspace_id: string;
  api_keys: TenantApiKeyRecord[];
}

export interface CreateTenantApiKeyResponse {
  api_key: TenantApiKeyRecord;
  raw_key: string;
}

export interface WorkspaceConfig {
  org_id: string;
  workspace_id: string;
  api_key: string;
  llm_provider?: LlmProviderType;
  llm_model?: string;
  llm_base_url?: string;
  llm_api_key?: string;
}

export function getDefaultWorkspaceConfig(): WorkspaceConfig {
  return {
    org_id: DEFAULT_ORG_ID,
    workspace_id: DEFAULT_WORKSPACE_ID,
    api_key: "",
    llm_provider: "gemini",
    llm_model: "",
    llm_base_url: "",
    llm_api_key: "",
  };
}

let volatileKeys = { api_key: "", llm_api_key: "" };

export function loadWorkspaceConfig(): WorkspaceConfig {
  const fallback = { ...getDefaultWorkspaceConfig(), ...volatileSecrets };
  if (typeof window === "undefined") {
    return fallback;
  }
  try {
    const raw = window.localStorage.getItem(WORKSPACE_STORAGE_KEY);
    if (!raw) return { ...fallback, ...volatileKeys };
    const parsed = JSON.parse(raw) as Partial<WorkspaceConfig> | null;
    if (!parsed || typeof parsed !== "object") return fallback;
    // Scrub credentials saved by older clients on their first read.
    if ("api_key" in parsed || "session_token" in parsed || "llm_api_key" in parsed) {
      const safe = { ...parsed } as Record<string, unknown>;
      for (const field of ["api_key", "session_token", "llm_api_key"]) delete safe[field];
      window.localStorage.setItem(WORKSPACE_STORAGE_KEY, JSON.stringify(safe));
    }
    return {
      ...volatileKeys,
      org_id:
        typeof parsed.org_id === "string" && parsed.org_id.trim()
          ? parsed.org_id.trim()
          : DEFAULT_ORG_ID,
      workspace_id:
        typeof parsed.workspace_id === "string" && parsed.workspace_id.trim()
          ? parsed.workspace_id.trim()
          : DEFAULT_WORKSPACE_ID,
      llm_provider:
        parsed.llm_provider === "openai_compatible" ? "openai_compatible" : "gemini",
      llm_model: typeof parsed.llm_model === "string" ? parsed.llm_model : "",
      llm_base_url: typeof parsed.llm_base_url === "string" ? parsed.llm_base_url : "",
    };
  } catch {
    return fallback;
  }
}

export function saveWorkspaceConfig(config: WorkspaceConfig): void {
  if (typeof window === "undefined") return;
  const { api_key, session_token: _session, llm_api_key, ...preferences } = config;
  volatileSecrets = { api_key: api_key || "", llm_api_key: llm_api_key || "", session_token: "" };
  try {
    const { api_key, llm_api_key, ...preferences } = config;
    volatileKeys = { api_key, llm_api_key: llm_api_key ?? "" };
    window.localStorage.setItem(WORKSPACE_STORAGE_KEY, JSON.stringify(preferences));
    window.dispatchEvent(new Event(WORKSPACE_CHANGE_EVENT));
  } catch {
    // Preferences may be unavailable; in-memory credentials still work.
  }
  window.dispatchEvent(new Event(WORKSPACE_CHANGE_EVENT));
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
  const provider = active.llm_provider ?? "gemini";
  const llmModel = (active.llm_model ?? "").trim();
  const llmBaseUrl = (active.llm_base_url ?? "").trim();
  const llmApiKey = (active.llm_api_key ?? "").trim();
  if (provider !== "gemini" || llmModel || llmBaseUrl || llmApiKey) {
    headers.set("X-BaseLineX-Llm-Provider", provider);
  }
  if (llmModel) {
    headers.set("X-BaseLineX-Llm-Model", llmModel);
  }
  if (llmBaseUrl) {
    headers.set("X-BaseLineX-Llm-Base-Url", llmBaseUrl);
  }
  if (llmApiKey) {
    headers.set("X-BaseLineX-Llm-Api-Key", llmApiKey);
  }
  return headers;
}

export async function apiFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  config?: WorkspaceConfig
): Promise<Response> {
  const headers = buildWorkspaceHeaders(init.headers, config);
  const response = await fetch(input, {
    ...init,
    credentials: init.credentials ?? "include",
    headers,
  });
  if (response.status === 401 && typeof window !== "undefined") {
    const urlText =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    if (!urlText.includes("/api/auth/")) {
      window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
    }
  }
  return response;
}
