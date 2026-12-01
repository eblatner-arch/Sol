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
    plaid_client_id: str = ""
    plaid_secret: str = ""
    plaid_env: str = "production"  # 'production' | 'sandbox'
    sync_enabled: bool = True
    sync_hour: int = 3
    sync_minute: int = 17
    daily_sync_interval_minutes: int = 60
    plaid_trial_item_cap: int = 10
    plaid_redirect_uri: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    drive_folder: str = "Sol Budget (Home Assistant)"
    drive_backup_enabled: bool = True
    drive_retention_days: int = 7
    drive_emergency_enabled: bool = True
    drive_emergency_folder: str = "Finances — In Case of Emergency"
    rapidapi_key: str = ""
    rapidapi_zillow_host: str = "zillow-scraper-api2.p.rapidapi.com"


def get_settings(db_path_override: Optional[str] = None) -> Settings:
    ha_opts = _load_haos_options()
    db_path = db_path_override or resolve_database_path()
    db_parent = Path(db_path).resolve().parent
    db_parent.mkdir(parents=True, exist_ok=True)

    secret_key_path = os.environ.get(
        "SECRET_KEY_PATH", str(db_parent / ".secret_key")
    )

    db_cfg = _load_db_app_settings(db_path)

    # Decrypt DB-stored secrets if saved via Web UI
    db_plaid_secret = ""
    if db_cfg.get("plaid_secret_encrypted"):
        try:
            from .crypto import decrypt_secret

            db_plaid_secret = decrypt_secret(db_cfg["plaid_secret_encrypted"], secret_key_path) or ""
        except Exception:
            db_plaid_secret = ""

    db_google_secret = ""
    if db_cfg.get("google_client_secret_encrypted"):
        try:
            from .crypto import decrypt_secret

            db_google_secret = decrypt_secret(db_cfg["google_client_secret_encrypted"], secret_key_path) or ""
        except Exception:
            db_google_secret = ""

    db_rapidapi_key = ""
    if db_cfg.get("rapidapi_key_encrypted"):
        try:
            from .crypto import decrypt_secret

            db_rapidapi_key = decrypt_secret(db_cfg["rapidapi_key_encrypted"], secret_key_path) or ""
        except Exception:
            db_rapidapi_key = ""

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
    plaid_redirect_uri = (
        os.environ.get("PLAID_REDIRECT_URI")
        or db_cfg.get("plaid_redirect_uri", "").strip()
        or str(ha_opts.get("plaid_redirect_uri", "")).strip()
    )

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
    raw_daily_interval: Any = os.environ.get("DAILY_SYNC_INTERVAL_MINUTES")
    if raw_daily_interval is None or str(raw_daily_interval).strip() == "":
        raw_daily_interval = db_cfg.get("daily_sync_interval_minutes")
    if raw_daily_interval is None or str(raw_daily_interval).strip() == "":
        raw_daily_interval = ha_opts.get("daily_sync_interval_minutes", 60)
    try:
        parsed_daily = int(raw_daily_interval)
        daily_sync_interval_minutes = 0 if parsed_daily <= 0 else max(15, min(1440, parsed_daily))
    except (TypeError, ValueError):
        daily_sync_interval_minutes = 60
    raw_trial_cap: Any = os.environ.get("PLAID_TRIAL_ITEM_CAP")
    if raw_trial_cap is None or str(raw_trial_cap).strip() == "":
        raw_trial_cap = db_cfg.get("plaid_trial_item_cap")
    if raw_trial_cap is None or str(raw_trial_cap).strip() == "":
        raw_trial_cap = ha_opts.get("plaid_trial_item_cap", 10)
    try:
        trial_cap = max(0, int(raw_trial_cap))
    except (TypeError, ValueError):
        trial_cap = 10

    google_client_id = (
        os.environ.get("GOOGLE_CLIENT_ID")
        or db_cfg.get("google_client_id", "").strip()
        or str(ha_opts.get("google_client_id", "")).strip()
    )
    google_client_secret = (
        os.environ.get("GOOGLE_CLIENT_SECRET")
        or db_google_secret
        or str(ha_opts.get("google_client_secret", "")).strip()
    )
    drive_folder = (
        os.environ.get("DRIVE_FOLDER")
        or db_cfg.get("drive_folder", "").strip()
        or str(ha_opts.get("drive_folder", "Sol Budget (Home Assistant)")).strip()
        or "Sol Budget (Home Assistant)"
    )

    drive_enabled_raw = os.environ.get("DRIVE_BACKUP_ENABLED") or db_cfg.get("drive_backup_enabled")
    if drive_enabled_raw is not None:
        drive_backup_enabled = str(drive_enabled_raw).lower() in ("1", "true", "yes", "on")
    else:
        drive_backup_enabled = bool(ha_opts.get("drive_backup_enabled", True))

    try:
        drive_retention_days = int(
            os.environ.get("DRIVE_RETENTION_DAYS")
            or db_cfg.get("drive_retention_days")
            or ha_opts.get("drive_retention_days", 7)
        )
    except (TypeError, ValueError):
        drive_retention_days = 7

    drive_emergency_raw = os.environ.get("DRIVE_EMERGENCY_ENABLED") or db_cfg.get("drive_emergency_enabled")
    if drive_emergency_raw is not None:
        drive_emergency_enabled = str(drive_emergency_raw).lower() in ("1", "true", "yes", "on")
    else:
        drive_emergency_enabled = bool(ha_opts.get("drive_emergency_enabled", True))

    drive_emergency_folder = (
        os.environ.get("DRIVE_EMERGENCY_FOLDER")
        or db_cfg.get("drive_emergency_folder", "").strip()
        or str(ha_opts.get("drive_emergency_folder", "Finances — In Case of Emergency")).strip()
        or "Finances — In Case of Emergency"
    )

    rapidapi_key = (
        os.environ.get("RAPIDAPI_KEY")
        or db_rapidapi_key
        or str(ha_opts.get("rapidapi_key", "")).strip()
    )
    rapidapi_zillow_host = (
        os.environ.get("RAPIDAPI_ZILLOW_HOST")
        or db_cfg.get("rapidapi_zillow_host", "").strip()
        or str(ha_opts.get("rapidapi_zillow_host", "zillow-scraper-api2.p.rapidapi.com")).strip()
        or "zillow-scraper-api2.p.rapidapi.com"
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
        daily_sync_interval_minutes=daily_sync_interval_minutes,
        plaid_trial_item_cap=trial_cap,
        plaid_redirect_uri=plaid_redirect_uri,
        google_client_id=google_client_id,
        google_client_secret=google_client_secret,
        drive_folder=drive_folder,
        drive_backup_enabled=drive_backup_enabled,
        drive_retention_days=max(1, min(90, drive_retention_days)),
        drive_emergency_enabled=drive_emergency_enabled,
        drive_emergency_folder=drive_emergency_folder,
        rapidapi_key=rapidapi_key,
        rapidapi_zillow_host=rapidapi_zillow_host,
    )
