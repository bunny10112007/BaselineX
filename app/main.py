import os
from pathlib import Path
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

load_dotenv()

from app.core import is_cloud_mode
from app.routes.audit import router as audit_router
from app.routes.modernize import router as modernize_router
from app.routes.terminal import router as terminal_router

app = FastAPI(title="BaseLineX API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(modernize_router)
app.include_router(terminal_router)
app.include_router(audit_router)


def _configured_model() -> str:
    return os.getenv("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"


@app.get("/health")
async def root_health() -> dict[str, object]:
    return {
        "status": "ok",
        "model": _configured_model(),
        "cloud_mode": is_cloud_mode(),
    }


@app.get("/api/health")
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "service": "BaseLineX",
        "cwd": os.getcwd(),
        "model": _configured_model(),
        "cloud_mode": is_cloud_mode(),
    }


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def api_not_found(path: str) -> None:
    raise HTTPException(status_code=404, detail=f"API endpoint '/api/{path}' not found")


dist_dir = Path("frontend/dist")
if dist_dir.is_dir():
    app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="frontend")
