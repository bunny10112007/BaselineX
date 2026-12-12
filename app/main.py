from contextlib import asynccontextmanager
import os
from pathlib import Path
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

from app.core.db import initialize_database, postgres_url
from app.core import is_cloud_mode
from app.core.auth import is_auth_gate_enabled, require_api_key
from app.routes.audit import router as audit_router
from app.routes.auth import router as auth_router
from app.routes.github import router as github_router
from app.routes.modernize import router as modernize_router
from app.routes.security import router as security_router
from app.routes.terminal import router as terminal_router
from app.routes.usage import router as usage_router
from app.services.auth_service import (
    is_auth_required,
    is_login_gate_enabled,
    is_signup_allowed,
)
from app.services.llm_provider import get_llm_readiness_status
from app.services.usage_meter import QuotaExceededError

@asynccontextmanager
async def lifespan(_app: FastAPI):
    if postgres_url():
        initialize_database()
    yield


app = FastAPI(title="BaseLineX API", version="1.0.0", lifespan=lifespan)

@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/auth/"):
        return JSONResponse(status_code=422, content={"detail": "Invalid authentication request."})
    return await request_validation_exception_handler(request, exc)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_API_AUTH_DEPENDENCIES = [Depends(require_api_key)]

app.include_router(modernize_router, dependencies=_API_AUTH_DEPENDENCIES)
app.include_router(terminal_router, dependencies=_API_AUTH_DEPENDENCIES)
app.include_router(audit_router, dependencies=_API_AUTH_DEPENDENCIES)
app.include_router(security_router, dependencies=_API_AUTH_DEPENDENCIES)
app.include_router(auth_router)
app.include_router(github_router)
app.include_router(usage_router)


@app.exception_handler(QuotaExceededError)
async def quota_exceeded_exception_handler(
    _request: Request, exc: QuotaExceededError
) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "detail": exc.detail,
            "org_id": exc.org_id,
            "workspace_id": exc.workspace_id,
            "used": exc.used,
            "quota": exc.quota,
        },
    )


def _configured_model() -> str:
    return os.getenv("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"


@app.get("/health")
async def root_health() -> dict[str, object]:
    return {
        "status": "ok",
        "model": _configured_model(),
        "cloud_mode": is_cloud_mode(),
        "auth_enabled": is_auth_gate_enabled(),
        "auth_required": is_auth_required(),
        "login_gate_enabled": is_login_gate_enabled(),
        "allow_signup": is_signup_allowed(),
    }


@app.get("/api/health")
async def health() -> dict[str, object]:
    readiness = get_llm_readiness_status()
    return {
        "status": "ok",
        "service": "BaseLineX",
        "cwd": os.getcwd(),
        "model": _configured_model(),
        "cloud_mode": is_cloud_mode(),
        "auth_enabled": is_auth_gate_enabled(),
        "auth_required": is_auth_required(),
        "login_gate_enabled": is_login_gate_enabled(),
        "allow_signup": is_signup_allowed(),
        "key_mode": readiness["key_mode"],
        "key_mode_label": readiness["key_mode_label"],
        "ai_configured": readiness["ai_configured"],
        "offline_mode": readiness["offline_mode"],
        "runner_ready": readiness["runner_ready"],
        "readiness_warnings": readiness["readiness_warnings"] if "readiness_warnings" in readiness else readiness["warnings"],
    }


@app.api_route(
    "/api/{path:path}",

    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    dependencies=_API_AUTH_DEPENDENCIES,
    include_in_schema=False,
)
async def api_not_found(path: str) -> None:
    raise HTTPException(status_code=404, detail=f"API endpoint '/api/{path}' not found")


dist_dir = Path("frontend/dist")
if dist_dir.is_dir():
    app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="frontend")
