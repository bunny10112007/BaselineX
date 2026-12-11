"""Authorization for use of the operator's GitHub credentials."""
import json
import os
import re
from fastapi import HTTPException, Request
from app.core.auth import extract_api_key, get_configured_api_keys, is_valid_api_key
from app.core.tenant import TenantContext, resolve_tenant_context


def repository_scopes() -> dict[str, list[str]]:
    try:
        mapping = json.loads(os.getenv("BASELINEX_GITHUB_REPOSITORIES", "{}"))
        if not isinstance(mapping, dict) or any(
            not isinstance(k, str) or not isinstance(v, list)
            or any(not isinstance(repo, str) for repo in v)
            for k, v in mapping.items()
        ):
            raise ValueError
        for scope, repos in mapping.items():
            org, workspace = scope.split("/")
            resolve_tenant_context(org_id=org, workspace_id=workspace)
            if any(not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
                   or ".." in repo for repo in repos):
                raise ValueError
        return mapping
    except (ValueError, TypeError):
        raise HTTPException(503, "Invalid GitHub repository authorization configuration.")


def require_server_github_access(request: Request, repo: str, tenant: TenantContext) -> None:
    key = extract_api_key(request)
    if key and is_valid_api_key(key, get_configured_api_keys()):
        return  # Configured API keys are operator credentials, not tenant keys.
    user = getattr(request.state, "session_user", None)
    if user is None:
        raise HTTPException(403, "An authenticated workspace session or operator API key is required.")
    allowed = repository_scopes().get(f"{tenant.org_id}/{tenant.workspace_id}", [])
    if repo.lower() not in {value.lower() for value in allowed}:
        raise HTTPException(403, "Repository is not authorized for this workspace.")


def webhook_repository_tenant(repo: str) -> TenantContext:
    scopes = [scope for scope, repos in repository_scopes().items()
              if repo.lower() in {value.lower() for value in repos}]
    if len(scopes) != 1:
        raise HTTPException(403, "Webhook repository must map to exactly one workspace.")
    try:
        org, workspace = scopes[0].split("/")
        return resolve_tenant_context(org_id=org, workspace_id=workspace, actor="github_webhook")
    except ValueError:
        raise HTTPException(503, "Invalid GitHub workspace mapping.")
