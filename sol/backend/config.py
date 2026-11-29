import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional


def _load_haos_options(options_path: str = "/data/options.json") -> Dict[str, Any]:
    path = Path(options_path)
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def resolve_database_path() -> str:
    env_db = os.environ.get("DATABASE_PATH")
    if env_db:
        return env_db
    data_dir = Path("/data")
    if data_dir.is_dir() and os.access(data_dir, os.W_OK):
        return "/data/budget.db"
    local_dir = Path(__file__).resolve().parent.parent / "data"
    local_dir.mkdir(parents=True, exist_ok=True)
    return str(local_dir / "budget.db")


def _load_db_app_settings(db_path: str) -> Dict[str, str]:
    p = Path(db_path)
    if not p.is_file():
        return {}
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        conn.close()
        return {r["key"]: r["value"] for r in rows}
    except Exception:
        return {}


@dataclass
class Settings:
    database_path: str
    secret_key_path: str
    plaid_client_id: str
    plaid_secret: str
    plaid_env: str  # 'production' | 'sandbox'
    sync_enabled: bool
    sync_hour: int
    sync_minute: int
    plaid_trial_item_cap: int = 10


def get_settings(db_path_override: Optional[str] = None) -> Settings:
    ha_opts = _load_haos_options()
    db_path = db_path_override or resolve_database_path()
    db_parent = Path(db_path).resolve().parent
    db_parent.mkdir(parents=True, exist_ok=True)

    secret_key_path = os.environ.get(
        "SECRET_KEY_PATH", str(db_parent / ".secret_key")
    )

    db_cfg = _load_db_app_settings(db_path)

    # Decrypt DB-stored plaid_secret if saved via Web UI
    db_plaid_secret = ""
    if db_cfg.get("plaid_secret_encrypted"):
        try:
            from .crypto import decrypt_secret

            db_plaid_secret = decrypt_secret(db_cfg["plaid_secret_encrypted"], secret_key_path) or ""
        except Exception:
            db_plaid_secret = ""

    plaid_client_id = (
        os.environ.get("PLAID_CLIENT_ID")
        or db_cfg.get("plaid_client_id", "").strip()
        or str(ha_opts.get("plaid_client_id", "")).strip()
    )
    plaid_secret = (
        os.environ.get("PLAID_SECRET")
        or db_plaid_secret
        or str(ha_opts.get("plaid_secret", "")).strip()
    )
    plaid_env = (
        os.environ.get("PLAID_ENV")
        or db_cfg.get("plaid_env", "").strip()
        or str(ha_opts.get("plaid_env", "production")).strip()
        or "production"
    ).lower()

    sync_enabled_raw = os.environ.get("SYNC_ENABLED") or db_cfg.get("sync_enabled")
    if sync_enabled_raw is not None:
        sync_enabled = str(sync_enabled_raw).lower() in ("1", "true", "yes", "on")
    else:
        sync_enabled = bool(ha_opts.get("sync_enabled", True))

    sync_hour = int(
        os.environ.get("SYNC_HOUR")
        or db_cfg.get("sync_hour")
        or ha_opts.get("sync_hour", 3)
    )
    sync_minute = int(
        os.environ.get("SYNC_MINUTE")
        or db_cfg.get("sync_minute")
        or ha_opts.get("sync_minute", 17)
    )
    trial_cap = int(
        os.environ.get("PLAID_TRIAL_ITEM_CAP")
        or db_cfg.get("plaid_trial_item_cap")
        or ha_opts.get("plaid_trial_item_cap", 10)
    )

    return Settings(
        database_path=db_path,
        secret_key_path=secret_key_path,
        plaid_client_id=plaid_client_id,
        plaid_secret=plaid_secret,
        plaid_env=plaid_env,
        sync_enabled=sync_enabled,
        sync_hour=max(0, min(23, sync_hour)),
        sync_minute=max(0, min(59, sync_minute)),
        plaid_trial_item_cap=trial_cap,
    )
