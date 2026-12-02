import os


def is_cloud_mode() -> bool:
    """Return True when running in public cloud mode (BASELINEX_CLOUD_MODE enabled)."""
    return os.getenv("BASELINEX_CLOUD_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
