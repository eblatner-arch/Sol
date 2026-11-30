"""
Google Drive daily backup & restore for Sol Household Budget.

Uses the exact same Google OAuth 2.0 Device Flow ("TVs and Limited Input devices")
and least-privilege `drive.file` scope as the Flight Tracker & OOOI Flight Logger
Home Assistant add-ons, so a single Google OAuth Client ID & Secret works across all three.

Each daily snapshot creates a dated folder `YYYY-MM-DD/` inside the configured
Google Drive folder (`Sol Budget (Home Assistant)` by default) containing:
  1. `sol-YYYY-MM-DD.backup`                 — Full hot SQLite DB + .secret_key + manifest.json
  2. `sol-monarch-YYYY-MM-DD.zip`            — Full Monarch bundle (All + per-account tx & balances CSVs)
  3. `sol-monarch-transactions-YYYY-MM-DD.csv`  — Combined Monarch transactions CSV
  4. `sol-simplifi-YYYY-MM-DD.zip`           — Full Simplifi bundle (All + per-account templates & full CSVs)
  5. `sol-simplifi-transactions-YYYY-MM-DD.csv` — Combined Simplifi transactions CSV

Older dated folders beyond `drive_retention_days` (default: 7 days) are automatically
moved to Google Drive Trash.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import Settings, get_settings
from .continuity_service import (
    build_family_financial_guide_html,
    export_accounts_directory_csv,
    export_recurring_csv,
)
from .crypto import decrypt_secret, encrypt_secret
from .csv_service import build_export_bundle_zip, export_monarch_csv, export_simplifi_csv
from .db import connect_db, init_db

logger = logging.getLogger("sol.gdrive")

SCOPE = "https://www.googleapis.com/auth/drive.file openid email"
DRIVE_API = "https://www.googleapis.com/drive/v3/files"
DRIVE_UP = "https://www.googleapis.com/upload/drive/v3/files"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DEVICE_URL = "https://oauth2.googleapis.com/device/code"

DATE_FOLDER_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BACKUP_VERSION = "1.9.0"

_STATE_LOCK = threading.RLock()
_BACKUP_LOCK = threading.Lock()
_PENDING_DEVICE: Dict[str, Optional[Dict[str, Any]]] = {"pending": None}

HttpFn = Callable[[str, str, Optional[bytes], Optional[Dict[str, str]], int], Tuple[int, bytes]]


class DriveHttpError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


# ---------------------------------------------------------------------------
# Full `.backup` Archive Builder & Safe Restorer
# ---------------------------------------------------------------------------
def _hot_sqlite_backup_bytes(db_path: str) -> Tuple[bytes, Dict[str, int]]:
    src_conn = connect_db(db_path)
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        dst_conn = sqlite3.connect(str(tmp_path))
        try:
            src_conn.backup(dst_conn)
            # Never back up live MCP / Cloudflare Access / OAuth session settings into backup archives
            try:
                dst_conn.execute("DELETE FROM app_settings WHERE key LIKE 'mcp_%'")
                dst_conn.commit()
            except sqlite3.OperationalError:
                pass
            counts: Dict[str, int] = {}
            for tbl in ("accounts", "transactions", "bills", "categories", "rules", "account_balances"):
                try:
                    counts[tbl] = int(dst_conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                except sqlite3.OperationalError:
                    counts[tbl] = 0
        finally:
            dst_conn.close()
            src_conn.close()
        return tmp_path.read_bytes(), counts
    finally:
        tmp_path.unlink(missing_ok=True)


def build_full_backup_archive(
    db_path: Optional[str] = None,
    secret_key_path: Optional[str] = None,
    backup_date: Optional[str] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Creates a `.backup` archive (ZIP format) containing:
      - `budget.db`: Consistent hot SQLite snapshot via `sqlite3.Connection.backup`
      - `.secret_key`: Symmetric key file (if present) so Plaid/Drive secrets stay decryptable
      - `manifest.json`: Version, UTC timestamp, row counts, and SHA-256 checksum
    """
    settings = get_settings(db_path)
    resolved_db = db_path or settings.database_path
    resolved_key = secret_key_path or settings.secret_key_path
    day_str = backup_date or date.today().isoformat()

    db_bytes, counts = _hot_sqlite_backup_bytes(resolved_db)
    db_sha256 = hashlib.sha256(db_bytes).hexdigest()

    key_bytes: Optional[bytes] = None
    key_file = Path(resolved_key)
    if key_file.is_file():
        key_bytes = key_file.read_bytes()

    manifest: Dict[str, Any] = {
        "app": "Sol Household Budget",
        "format": "sol-backup-v1",
        "version": BACKUP_VERSION,
        "backup_date": day_str,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "db_sha256": db_sha256,
        "db_size_bytes": len(db_bytes),
        "includes_secret_key": key_bytes is not None,
        "counts": counts,
    }

    mem = io.BytesIO()
    with zipfile.ZipFile(mem, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("budget.db", db_bytes)
        if key_bytes is not None:
            zf.writestr(".secret_key", key_bytes)
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))

    return mem.getvalue(), manifest


def restore_from_backup_bytes(
    raw_bytes: bytes,
    db_path: Optional[str] = None,
    secret_key_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Safely restores Sol from either:
      - A `.backup` zip archive (containing `budget.db`, optional `.secret_key`, optional `manifest.json`), or
      - A raw SQLite `.db` file.

    Validates SQLite integrity & required schema tables on a temporary copy BEFORE
    touching the live database, and writes `.pre-restore` safety copies first.
    """
    if not raw_bytes or len(raw_bytes) < 16:
        raise ValueError("Backup file is empty or too small.")

    settings = get_settings(db_path)
    resolved_db = Path(db_path or settings.database_path)
    resolved_key = Path(secret_key_path or settings.secret_key_path)

    extracted_db: Optional[bytes] = None
    extracted_key: Optional[bytes] = None
    manifest: Optional[Dict[str, Any]] = None

    if zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        with zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r") as zf:
            names = zf.namelist()
            db_member = next((n for n in names if n == "budget.db" or n.endswith("/budget.db")), None)
            if not db_member:
                db_member = next((n for n in names if n.endswith(".db")), None)
            if not db_member:
                raise ValueError("Backup archive does not contain a budget.db file.")
            extracted_db = zf.read(db_member)

            key_member = next((n for n in names if n == ".secret_key" or n.endswith("/.secret_key")), None)
            if key_member:
                extracted_key = zf.read(key_member)

            manifest_member = next((n for n in names if n == "manifest.json" or n.endswith("/manifest.json")), None)
            if manifest_member:
                try:
                    manifest = json.loads(zf.read(manifest_member).decode("utf-8"))
                except Exception:
                    manifest = None
    elif raw_bytes[:16] == b"SQLite format 3\x00":
        extracted_db = raw_bytes
    else:
        raise ValueError("Unsupported backup format. Please select a Sol .backup archive or SQLite .db file.")

    if manifest and manifest.get("db_sha256"):
        actual_sha = hashlib.sha256(extracted_db).hexdigest()
        if actual_sha != manifest["db_sha256"]:
            raise ValueError("Backup checksum mismatch — the backup file appears corrupted.")

    # Validate SQLite integrity on a temporary file before touching live DB
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        tmp_path.write_bytes(extracted_db)
        check_conn = sqlite3.connect(str(tmp_path))
        try:
            integrity = check_conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise ValueError(f"SQLite integrity check failed: {integrity}")
            tables = {
                str(r[0])
                for r in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            required = {"accounts", "transactions", "categories"}
            missing = required - tables
            if missing:
                raise ValueError(f"Not a valid Sol database (missing tables: {', '.join(sorted(missing))}).")
            counts = {}
            for tbl in ("accounts", "transactions", "bills", "categories", "rules", "account_balances"):
                counts[tbl] = (
                    int(check_conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                    if tbl in tables
                    else 0
                )
        finally:
            check_conn.close()

        # Preserve live MCP / Cloudflare Tunnel / Cloudflare Access settings across restore
        preserved_mcp_settings: List[Tuple[str, str]] = []
        if resolved_db.is_file():
            try:
                live_conn = connect_db(str(resolved_db))
                try:
                    preserved_mcp_settings = [
                        (str(r[0]), str(r[1]))
                        for r in live_conn.execute(
                            "SELECT key, value FROM app_settings WHERE key LIKE 'mcp_%'"
                        ).fetchall()
                    ]
                finally:
                    live_conn.close()
            except Exception:
                preserved_mcp_settings = []

        # Save local pre-restore safety copies
        resolved_db.parent.mkdir(parents=True, exist_ok=True)
        if resolved_db.is_file():
            shutil.copy2(resolved_db, Path(str(resolved_db) + ".pre-restore"))
        if extracted_key is not None and resolved_key.is_file():
            shutil.copy2(resolved_key, Path(str(resolved_key) + ".pre-restore"))

        # Remove stale WAL/SHM sidecars so SQLite never replays old WAL frames over restored DB
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(resolved_db) + suffix)
            sidecar.unlink(missing_ok=True)

        # Atomic replace of budget.db (and .secret_key if included)
        staged_db = Path(str(resolved_db) + ".restoring")
        staged_db.write_bytes(extracted_db)
        os.replace(staged_db, resolved_db)

        if extracted_key is not None:
            staged_key = Path(str(resolved_key) + ".restoring")
            staged_key.write_bytes(extracted_key)
            try:
                os.chmod(staged_key, 0o600)
            except OSError:
                pass
            os.replace(staged_key, resolved_key)

        # Ensure schema is cleanly up-to-date after restore
        init_db(str(resolved_db))

        # Re-apply preserved live MCP / Cloudflare settings (and clear any stale ones from older backups)
        if preserved_mcp_settings:
            post_conn = connect_db(str(resolved_db))
            try:
                post_conn.execute("DELETE FROM app_settings WHERE key LIKE 'mcp_%'")
                post_conn.executemany(
                    "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                    preserved_mcp_settings,
                )
                post_conn.commit()
            finally:
                post_conn.close()
    finally:
        tmp_path.unlink(missing_ok=True)

    return {
        "status": "restored",
        "counts": counts,
        "restored_secret_key": extracted_key is not None,
        "manifest": manifest,
    }


# ---------------------------------------------------------------------------
# Google Drive OAuth State Helpers
# ---------------------------------------------------------------------------
def _state_path(settings: Settings) -> Path:
    return Path(settings.database_path).resolve().parent / "google_drive.json"


def _load_state(settings: Settings) -> Dict[str, Any]:
    path = _state_path(settings)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(settings: Settings, data: Dict[str, Any]) -> None:
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _update_state(settings: Settings, **kwargs: Any) -> Dict[str, Any]:
    with _STATE_LOCK:
        g = _load_state(settings)
        g.update(kwargs)
        _save_state(settings, g)
        return g


def _get_refresh_token(settings: Settings, state: Dict[str, Any]) -> Optional[str]:
    enc = state.get("refresh_token_encrypted")
    if enc:
        try:
            return decrypt_secret(enc, settings.secret_key_path)
        except Exception:
            return None
    raw = state.get("refresh_token")
    return str(raw) if raw else None


def _store_refresh_token(settings: Settings, token: Optional[str]) -> Dict[str, Any]:
    if not token:
        return {"refresh_token_encrypted": None, "refresh_token": None}
    return {
        "refresh_token_encrypted": encrypt_secret(token, settings.secret_key_path),
        "refresh_token": None,
    }


def is_configured(settings: Optional[Settings] = None) -> bool:
    s = settings or get_settings()
    return bool(s.google_client_id.strip() and s.google_client_secret.strip())


def is_connected(settings: Optional[Settings] = None) -> bool:
    s = settings or get_settings()
    st = _load_state(s)
    return bool(_get_refresh_token(s, st))


# ---------------------------------------------------------------------------
# Zero-dependency HTTP Helpers
# ---------------------------------------------------------------------------
def _default_http(
    method: str,
    url: str,
    data: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 60,
) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise DriveHttpError(int(exc.code), body) from exc


def _post_form(url: str, fields: Dict[str, str], http_fn: Optional[HttpFn] = None) -> Dict[str, Any]:
    fn = http_fn or _default_http
    _, body = fn(
        "POST",
        url,
        urllib.parse.urlencode(fields).encode("utf-8"),
        {"Content-Type": "application/x-www-form-urlencoded"},
        30,
    )
    return json.loads(body.decode("utf-8"))


def _gd(
    method: str,
    url: str,
    token: str,
    data: Optional[bytes] = None,
    ctype: Optional[str] = None,
    http_fn: Optional[HttpFn] = None,
) -> Tuple[int, bytes]:
    fn = http_fn or _default_http
    headers = {"Authorization": f"Bearer {token}"}
    if ctype:
        headers["Content-Type"] = ctype
    return fn(method, url, data, headers, 90)


# ---------------------------------------------------------------------------
# OAuth 2.0 Device Flow (TVs & Limited Input devices)
# ---------------------------------------------------------------------------
def _format_drive_http_error(exc: DriveHttpError, prefix: str = "Google Drive") -> str:
    try:
        parsed = json.loads(exc.body)
        if isinstance(parsed.get("error"), dict):
            msg = parsed["error"].get("message") or parsed["error"].get("status") or exc.body[:200]
        else:
            err_code = parsed.get("error") or ""
            err_desc = parsed.get("error_description") or ""
            msg = f"{err_code}: {err_desc}".strip(": ") if (err_code or err_desc) else exc.body[:200]
    except Exception:
        msg = (exc.body or f"HTTP {exc.status}")[:200]
    return f"{prefix}: {msg}"[:240]


def start_device_flow(
    settings: Optional[Settings] = None,
    on_connected: Optional[Callable[[], None]] = None,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    s = settings or get_settings()
    if not is_configured(s):
        raise ValueError(
            "Add your Google OAuth Client ID and Client Secret first (in Settings → Backups or the HA add-on Configuration tab)."
        )

    try:
        res = _post_form(
            DEVICE_URL,
            {"client_id": s.google_client_id.strip(), "scope": SCOPE},
            http_fn=http_fn,
        )
    except DriveHttpError as exc:
        err_msg = _format_drive_http_error(exc, prefix="Google sign-in failed")
        _update_state(s, last_error=err_msg)
        raise RuntimeError(err_msg) from exc
    except Exception as exc:
        err_msg = f"Google sign-in failed: {str(exc)[:200]}"
        _update_state(s, last_error=err_msg)
        raise RuntimeError(err_msg) from exc

    _update_state(s, last_error=None)
    pending = {
        "user_code": res["user_code"],
        "verification_url": res.get("verification_url") or res.get("verification_uri") or "https://www.google.com/device",
        "expires_at": time.time() + int(res.get("expires_in", 1800)),
        "interval": max(2, int(res.get("interval", 5))),
        "device_code": res["device_code"],
        "error": None,
    }
    _PENDING_DEVICE["pending"] = pending

    thread = threading.Thread(
        target=_poll_device_flow,
        args=(pending, s.database_path, on_connected, http_fn),
        daemon=True,
    )
    thread.start()
    return {k: pending[k] for k in ("user_code", "verification_url", "expires_at")}


def _poll_device_flow(
    pending: Dict[str, Any],
    db_path: str,
    on_connected: Optional[Callable[[], None]] = None,
    http_fn: Optional[HttpFn] = None,
) -> None:
    interval = pending["interval"]
    while time.time() < pending["expires_at"] and _PENDING_DEVICE["pending"] is pending:
        time.sleep(interval)
        s = get_settings(db_path)
        try:
            tok = _post_form(
                TOKEN_URL,
                {
                    "client_id": s.google_client_id.strip(),
                    "client_secret": s.google_client_secret.strip(),
                    "device_code": pending["device_code"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                },
                http_fn=http_fn,
            )
        except DriveHttpError as exc:
            try:
                err = json.loads(exc.body).get("error", "")
            except Exception:
                err = ""
            if err == "authorization_pending":
                continue
            if err == "slow_down":
                interval += 5
                continue
            pending["error"] = {
                "access_denied": "You declined access on the Google page.",
                "expired_token": "The code expired. Click Connect Google Drive to start again.",
                "invalid_client": "Invalid Google OAuth Client ID or Client Secret.",
            }.get(err, f"Google sign-in failed ({err or exc.status}).")
            _update_state(s, last_error=pending["error"])
            return
        except Exception as exc:
            logger.warning("Google device poll error: %s", exc)
            continue

        email = ""
        if tok.get("id_token"):
            try:
                part = tok["id_token"].split(".")[1]
                payload = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
                email = json.loads(payload.decode("utf-8")).get("email", "")
            except Exception:
                pass

        cur_state = _load_state(s)
        refresh_tok = tok.get("refresh_token") or _get_refresh_token(s, cur_state)
        updates: Dict[str, Any] = {
            **_store_refresh_token(s, refresh_tok),
            "access_token": tok.get("access_token"),
            "access_exp": time.time() + int(tok.get("expires_in", 3600)) - 60,
            "email": email or cur_state.get("email", ""),
            "connected_at": time.time(),
            "last_error": None,
        }
        _update_state(s, **updates)
        _PENDING_DEVICE["pending"] = None
        logger.info("Google Drive connected%s", f" as {email}" if email else "")
        if on_connected:
            try:
                on_connected()
            except Exception as exc:
                logger.warning("Post-connect Drive callback error: %s", exc)
        return

    if _PENDING_DEVICE["pending"] is pending and not pending.get("error"):
        pending["error"] = "The code expired. Click Connect Google Drive to start again."


def disconnect(settings: Optional[Settings] = None) -> None:
    s = settings or get_settings()
    _PENDING_DEVICE["pending"] = None
    _update_state(
        s,
        refresh_token=None,
        refresh_token_encrypted=None,
        access_token=None,
        access_exp=0,
        folder_id=None,
        emergency_folder_id=None,
        email="",
        last_error=None,
    )


def clear_last_error(settings: Optional[Settings] = None) -> None:
    s = settings or get_settings()
    _update_state(s, last_error=None)


def get_access_token(settings: Optional[Settings] = None, http_fn: Optional[HttpFn] = None) -> str:
    s = settings or get_settings()
    st = _load_state(s)
    refresh_tok = _get_refresh_token(s, st)
    if not refresh_tok:
        raise PermissionError("Google Drive is not connected.")
    if st.get("access_token") and float(st.get("access_exp") or 0) > time.time():
        return str(st["access_token"])

    try:
        tok = _post_form(
            TOKEN_URL,
            {
                "client_id": s.google_client_id.strip(),
                "client_secret": s.google_client_secret.strip(),
                "refresh_token": refresh_tok,
                "grant_type": "refresh_token",
            },
            http_fn=http_fn,
        )
    except DriveHttpError as exc:
        if exc.status in (400, 401):
            _update_state(
                s,
                refresh_token=None,
                refresh_token_encrypted=None,
                access_token=None,
                last_error="Google sign-in expired or was revoked. Connect Google Drive again in Settings.",
            )
            raise PermissionError("Google Drive authorization expired or was revoked.") from exc
        _update_state(s, last_error=_format_drive_http_error(exc, prefix="Google auth error"))
        raise
    except Exception as exc:
        _update_state(s, last_error=f"Google auth error: {str(exc)[:200]}")
        raise

    _update_state(
        s,
        access_token=tok["access_token"],
        access_exp=time.time() + int(tok.get("expires_in", 3600)) - 60,
    )
    return str(tok["access_token"])


# ---------------------------------------------------------------------------
# Google Drive v3 Folder & File Operations
# ---------------------------------------------------------------------------
def _escape_q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _find_entry(
    token: str,
    name: str,
    parent_id: Optional[str] = None,
    mime: Optional[str] = None,
    http_fn: Optional[HttpFn] = None,
) -> Optional[Dict[str, Any]]:
    q = f"name = '{_escape_q(name)}' and trashed = false"
    if parent_id:
        q += f" and '{_escape_q(parent_id)}' in parents"
    if mime:
        q += f" and mimeType = '{_escape_q(mime)}'"
    url = f"{DRIVE_API}?q={urllib.parse.quote(q)}&fields=files(id,name,modifiedTime,size)&spaces=drive&pageSize=1"
    _, body = _gd("GET", url, token, http_fn=http_fn)
    files = json.loads(body.decode("utf-8")).get("files") or []
    return files[0] if files else None


def _ensure_folder(
    token: str,
    name: str,
    parent_id: Optional[str] = None,
    cached_id: Optional[str] = None,
    allow_moved_or_renamed: bool = False,
    http_fn: Optional[HttpFn] = None,
) -> str:
    if cached_id:
        try:
            _, body = _gd("GET", f"{DRIVE_API}/{cached_id}?fields=id,name,trashed,parents", token, http_fn=http_fn)
            meta = json.loads(body.decode("utf-8"))
            if not meta.get("trashed"):
                if allow_moved_or_renamed:
                    return str(meta["id"])
                parent_ok = (parent_id is None) or (parent_id in (meta.get("parents") or []))
                if meta.get("name") == name and parent_ok:
                    return str(meta["id"])
        except DriveHttpError as exc:
            if exc.status != 404:
                raise

    found = _find_entry(token, name, parent_id=parent_id, mime="application/vnd.google-apps.folder", http_fn=http_fn)
    if found:
        return str(found["id"])

    payload: Dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        payload["parents"] = [parent_id]
    _, body = _gd(
        "POST",
        f"{DRIVE_API}?fields=id",
        token,
        json.dumps(payload).encode("utf-8"),
        "application/json",
        http_fn=http_fn,
    )
    return str(json.loads(body.decode("utf-8"))["id"])


def _ensure_root_folder(settings: Settings, token: str, http_fn: Optional[HttpFn] = None) -> str:
    st = _load_state(settings)
    folder_name = settings.drive_folder.strip() or "Sol Budget (Home Assistant)"
    fid = _ensure_folder(
        token,
        name=folder_name,
        parent_id=None,
        cached_id=st.get("folder_id"),
        allow_moved_or_renamed=True,
        http_fn=http_fn,
    )
    if fid != st.get("folder_id"):
        _update_state(settings, folder_id=fid)
    return fid


def _ensure_emergency_folder(settings: Settings, token: str, http_fn: Optional[HttpFn] = None) -> str:
    """
    Ensures the dedicated always-latest Emergency Mirror folder exists.
    Tracks by permanent Google Drive folder ID (`allow_moved_or_renamed=True`), so once
    you drag it into `Important Documents / In Case of Emergency` (and even rename it),
    Sol continues updating the exact same folder in place every single night under `drive.file`.
    """
    st = _load_state(settings)
    folder_name = settings.drive_emergency_folder.strip() or "Finances — In Case of Emergency"
    fid = _ensure_folder(
        token,
        name=folder_name,
        parent_id=None,
        cached_id=st.get("emergency_folder_id"),
        allow_moved_or_renamed=True,
        http_fn=http_fn,
    )
    if fid != st.get("emergency_folder_id"):
        _update_state(settings, emergency_folder_id=fid)
    return fid


def _upload_or_replace_file(
    token: str,
    parent_id: str,
    name: str,
    mime: str,
    content: bytes,
    http_fn: Optional[HttpFn] = None,
) -> str:
    found = _find_entry(token, name, parent_id=parent_id, http_fn=http_fn)
    if found:
        fid = str(found["id"])
        _gd("PATCH", f"{DRIVE_UP}/{fid}?uploadType=media&fields=id", token, content, mime, http_fn=http_fn)
        return fid

    boundary = "sol" + secrets.token_hex(8)
    meta = json.dumps({"name": name, "parents": [parent_id], "mimeType": mime}).encode("utf-8")
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8")
        + meta
        + f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode("utf-8")
        + content
        + f"\r\n--{boundary}--".encode("utf-8")
    )
    _, res = _gd(
        "POST",
        f"{DRIVE_UP}?uploadType=multipart&fields=id",
        token,
        body,
        f"multipart/related; boundary={boundary}",
        http_fn=http_fn,
    )
    return str(json.loads(res.decode("utf-8"))["id"])


def _list_dated_folders(token: str, root_id: str, http_fn: Optional[HttpFn] = None) -> List[Dict[str, Any]]:
    q = f"'{_escape_q(root_id)}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    url = (
        f"{DRIVE_API}?q={urllib.parse.quote(q)}"
        f"&fields=files(id,name,modifiedTime)&spaces=drive&pageSize=100"
    )
    _, body = _gd("GET", url, token, http_fn=http_fn)
    folders = json.loads(body.decode("utf-8")).get("files") or []
    dated = [f for f in folders if DATE_FOLDER_RE.match(str(f.get("name") or ""))]
    dated.sort(key=lambda item: str(item.get("name") or ""), reverse=True)
    return dated


def _prune_old_snapshots(
    token: str,
    root_id: str,
    retention_days: int,
    http_fn: Optional[HttpFn] = None,
) -> List[str]:
    keep = max(1, int(retention_days))
    dated = _list_dated_folders(token, root_id, http_fn=http_fn)
    pruned: List[str] = []
    for old in dated[keep:]:
        fid = str(old["id"])
        _gd(
            "PATCH",
            f"{DRIVE_API}/{fid}?fields=id,trashed",
            token,
            json.dumps({"trashed": True}).encode("utf-8"),
            "application/json",
            http_fn=http_fn,
        )
        pruned.append(str(old["name"]))
    return pruned


# ---------------------------------------------------------------------------
# High-Level Daily Backup, Snapshot Listing & Restore
# ---------------------------------------------------------------------------
def build_daily_backup_artifacts(
    settings: Optional[Settings] = None,
    backup_date: Optional[str] = None,
) -> Tuple[str, List[Tuple[str, str, bytes]], List[Tuple[str, str, bytes]], Dict[str, Any]]:
    """
    Generates:
      - `artifacts` (8 dated files for `Sol Budget (Home Assistant)/YYYY-MM-DD/`), and
      - `emergency_artifacts` (6 always-latest files updated in place inside the
        Emergency Mirror folder so a spouse sees one clean, current set with no old folders).
    """
    s = settings or get_settings()
    day_str = backup_date or date.today().isoformat()
    ref_d = date.fromisoformat(day_str)

    backup_bytes, manifest = build_full_backup_archive(
        db_path=s.database_path,
        secret_key_path=s.secret_key_path,
        backup_date=day_str,
    )

    conn = connect_db(s.database_path)
    try:
        family_guide_dated = build_family_financial_guide_html(conn, backup_date=day_str, use_latest_filenames=False).encode("utf-8")
        family_guide_latest = build_family_financial_guide_html(conn, backup_date=day_str, use_latest_filenames=True).encode("utf-8")
        accounts_dir_csv = export_accounts_directory_csv(conn).encode("utf-8")
        recurring_csv = export_recurring_csv(conn, ref_date=ref_d).encode("utf-8")
        monarch_zip = build_export_bundle_zip(conn, fmt="monarch")
        monarch_csv = export_monarch_csv(conn, account_id=None).encode("utf-8")
        simplifi_zip = build_export_bundle_zip(conn, fmt="simplifi")
        simplifi_csv = export_simplifi_csv(conn, account_id=None).encode("utf-8")
    finally:
        conn.close()

    artifacts: List[Tuple[str, str, bytes]] = [
        ("00-START-HERE-Family-Financial-Guide.html", "text/html", family_guide_dated),
        (f"Accounts-Directory-{day_str}.csv", "text/csv", accounts_dir_csv),
        (f"Recurring-Bills-and-Subscriptions-{day_str}.csv", "text/csv", recurring_csv),
        (f"sol-{day_str}.backup", "application/octet-stream", backup_bytes),
        (f"sol-monarch-{day_str}.zip", "application/zip", monarch_zip),
        (f"sol-monarch-transactions-{day_str}.csv", "text/csv", monarch_csv),
        (f"sol-simplifi-{day_str}.zip", "application/zip", simplifi_zip),
        (f"sol-simplifi-transactions-{day_str}.csv", "text/csv", simplifi_csv),
    ]

    emergency_artifacts: List[Tuple[str, str, bytes]] = [
        ("00-START-HERE-Family-Financial-Guide.html", "text/html", family_guide_latest),
        ("Accounts-Directory-Latest.csv", "text/csv", accounts_dir_csv),
        ("Recurring-Bills-and-Subscriptions-Latest.csv", "text/csv", recurring_csv),
        ("Monarch-Money-Export-Latest.zip", "application/zip", monarch_zip),
        ("Quicken-Simplifi-Export-Latest.zip", "application/zip", simplifi_zip),
        ("Sol-Full-Backup-Latest.backup", "application/octet-stream", backup_bytes),
    ]
    return day_str, artifacts, emergency_artifacts, manifest


def run_google_drive_backup(
    settings: Optional[Settings] = None,
    backup_date: Optional[str] = None,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    """
    Runs a full Sol backup to Google Drive:
      1. Rolling 7-day dated snapshot inside `Sol Budget (Home Assistant)/YYYY-MM-DD/`
      2. Always-latest Emergency Mirror copy (when `drive_emergency_enabled` is True)
         inside your movable Emergency folder (drag once into `Important Documents/In Case of Emergency`).
    """
    s = settings or get_settings()
    if not _BACKUP_LOCK.acquire(blocking=False):
        raise RuntimeError("A Google Drive backup is already running.")
    try:
        token = get_access_token(s, http_fn=http_fn)
        day_str, artifacts, emergency_artifacts, manifest = build_daily_backup_artifacts(s, backup_date=backup_date)
        root_id = _ensure_root_folder(s, token, http_fn=http_fn)
        day_folder_id = _ensure_folder(token, name=day_str, parent_id=root_id, http_fn=http_fn)

        uploaded: List[Dict[str, Any]] = []
        for fname, mime, payload in artifacts:
            fid = _upload_or_replace_file(token, day_folder_id, fname, mime, payload, http_fn=http_fn)
            uploaded.append({"id": fid, "name": fname, "size_bytes": len(payload)})

        pruned = _prune_old_snapshots(token, root_id, s.drive_retention_days, http_fn=http_fn)

        emergency_folder_id: Optional[str] = None
        emergency_uploaded: List[Dict[str, Any]] = []
        if s.drive_emergency_enabled:
            emergency_folder_id = _ensure_emergency_folder(s, token, http_fn=http_fn)
            for fname, mime, payload in emergency_artifacts:
                fid = _upload_or_replace_file(token, emergency_folder_id, fname, mime, payload, http_fn=http_fn)
                emergency_uploaded.append({"id": fid, "name": fname, "size_bytes": len(payload)})

        now_ts = time.time()
        state_updates: Dict[str, Any] = {
            "folder_id": root_id,
            "last_backup": now_ts,
            "last_backup_date": day_str,
            "last_backup_files": [u["name"] for u in uploaded],
            "last_error": None,
        }
        if emergency_folder_id:
            state_updates["emergency_folder_id"] = emergency_folder_id
        _update_state(s, **state_updates)

        return {
            "status": "ok",
            "backup_date": day_str,
            "folder_id": root_id,
            "snapshot_folder_id": day_folder_id,
            "folder_url": f"https://drive.google.com/drive/folders/{root_id}",
            "uploaded": uploaded,
            "emergency_folder_id": emergency_folder_id,
            "emergency_folder_url": f"https://drive.google.com/drive/folders/{emergency_folder_id}" if emergency_folder_id else None,
            "emergency_uploaded": emergency_uploaded,
            "pruned_dates": pruned,
            "retention_days": s.drive_retention_days,
            "counts": manifest.get("counts") or {},
        }
    except PermissionError:
        raise
    except DriveHttpError as exc:
        try:
            msg = json.loads(exc.body).get("error", {}).get("message") or exc.body[:200]
        except Exception:
            msg = exc.body[:200]
        _update_state(s, last_error=f"Drive: {msg}")
        raise RuntimeError(f"Google Drive backup failed: {msg}") from exc
    except Exception as exc:
        _update_state(s, last_error=f"Drive: {str(exc)[:200]}")
        raise
    finally:
        _BACKUP_LOCK.release()


def list_drive_backups(
    settings: Optional[Settings] = None,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    s = settings or get_settings()
    try:
        token = get_access_token(s, http_fn=http_fn)
        root_id = _ensure_root_folder(s, token, http_fn=http_fn)
        dated_folders = _list_dated_folders(token, root_id, http_fn=http_fn)

        snapshots: List[Dict[str, Any]] = []
        for folder in dated_folders:
            fid = str(folder["id"])
            q = f"'{_escape_q(fid)}' in parents and trashed = false"
            url = (
                f"{DRIVE_API}?q={urllib.parse.quote(q)}"
                f"&fields=files(id,name,size,modifiedTime,mimeType)&spaces=drive&pageSize=50"
            )
            _, body = _gd("GET", url, token, http_fn=http_fn)
            files = json.loads(body.decode("utf-8")).get("files") or []
            files.sort(key=lambda x: str(x.get("name") or ""))
            backup_file = next((f for f in files if str(f.get("name") or "").endswith(".backup")), None)
            snapshots.append(
                {
                    "date": folder["name"],
                    "folder_id": fid,
                    "folder_url": f"https://drive.google.com/drive/folders/{fid}",
                    "modified_at": folder.get("modifiedTime"),
                    "backup_file_id": backup_file["id"] if backup_file else None,
                    "backup_file_name": backup_file["name"] if backup_file else None,
                    "files": [
                        {
                            "id": f["id"],
                            "name": f["name"],
                            "size_bytes": int(f.get("size") or 0),
                            "modified_at": f.get("modifiedTime"),
                        }
                        for f in files
                    ],
                }
            )
    except PermissionError:
        raise
    except DriveHttpError as exc:
        err_msg = _format_drive_http_error(exc)
        _update_state(s, last_error=err_msg)
        raise RuntimeError(err_msg) from exc
    except Exception as exc:
        _update_state(s, last_error=f"Google Drive: {str(exc)[:200]}")
        raise

    return {
        "folder": s.drive_folder,
        "folder_id": root_id,
        "folder_url": f"https://drive.google.com/drive/folders/{root_id}",
        "retention_days": s.drive_retention_days,
        "snapshots": snapshots,
    }


def restore_from_google_drive(
    settings: Optional[Settings] = None,
    file_id: Optional[str] = None,
    folder_id: Optional[str] = None,
    http_fn: Optional[HttpFn] = None,
) -> Dict[str, Any]:
    s = settings or get_settings()
    try:
        token = get_access_token(s, http_fn=http_fn)

        target_file_id = (file_id or "").strip()
        if not target_file_id:
            if not folder_id:
                raise ValueError("Provide a backup file_id or folder_id to restore.")
            q = f"'{_escape_q(folder_id)}' in parents and trashed = false"
            _, body = _gd(
                "GET",
                f"{DRIVE_API}?q={urllib.parse.quote(q)}&fields=files(id,name)&spaces=drive&pageSize=25",
                token,
                http_fn=http_fn,
            )
            files = json.loads(body.decode("utf-8")).get("files") or []
            match = next((f for f in files if str(f.get("name") or "").endswith(".backup")), None)
            if not match:
                raise ValueError("No .backup archive found inside the selected Google Drive snapshot folder.")
            target_file_id = str(match["id"])

        _, raw_bytes = _gd("GET", f"{DRIVE_API}/{target_file_id}?alt=media", token, http_fn=http_fn)
    except (PermissionError, ValueError):
        raise
    except DriveHttpError as exc:
        err_msg = _format_drive_http_error(exc, prefix="Drive restore failed")
        _update_state(s, last_error=err_msg)
        raise RuntimeError(err_msg) from exc
    except Exception as exc:
        _update_state(s, last_error=f"Drive restore failed: {str(exc)[:200]}")
        raise

    result = restore_from_backup_bytes(
        raw_bytes,
        db_path=s.database_path,
        secret_key_path=s.secret_key_path,
    )
    return {**result, "restored_from": "google_drive", "file_id": target_file_id}


def get_status(settings: Optional[Settings] = None) -> Dict[str, Any]:
    s = settings or get_settings()
    st = _load_state(s)
    pending = _PENDING_DEVICE.get("pending")
    pending_public = None
    if pending:
        if pending.get("error") or time.time() < float(pending.get("expires_at") or 0):
            pending_public = {
                "user_code": pending.get("user_code"),
                "verification_url": pending.get("verification_url"),
                "expires_at": pending.get("expires_at"),
                "error": pending.get("error"),
            }
        else:
            _PENDING_DEVICE["pending"] = None

    folder_id = st.get("folder_id")
    emergency_folder_id = st.get("emergency_folder_id")
    return {
        "configured": is_configured(s),
        "connected": is_connected(s),
        "has_client_id": bool(s.google_client_id.strip()),
        "has_client_secret": bool(s.google_client_secret.strip()),
        "client_id_preview": (
            s.google_client_id[:12] + "…" + s.google_client_id[-8:]
            if len(s.google_client_id) > 24
            else s.google_client_id
        ),
        "email": st.get("email") or "",
        "folder": s.drive_folder,
        "folder_id": folder_id,
        "folder_url": f"https://drive.google.com/drive/folders/{folder_id}" if folder_id else None,
        "emergency_enabled": s.drive_emergency_enabled,
        "emergency_folder": s.drive_emergency_folder,
        "emergency_folder_id": emergency_folder_id,
        "emergency_folder_url": f"https://drive.google.com/drive/folders/{emergency_folder_id}" if emergency_folder_id else None,
        "enabled": s.drive_backup_enabled,
        "retention_days": s.drive_retention_days,
        "sync_hour": s.sync_hour,
        "sync_minute": s.sync_minute,
        "last_backup": st.get("last_backup"),
        "last_backup_date": st.get("last_backup_date"),
        "last_backup_files": st.get("last_backup_files") or [],
        "last_error": st.get("last_error"),
        "pending": pending_public,
    }
