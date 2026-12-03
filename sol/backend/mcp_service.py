import base64
import hashlib
import hmac
import html
import json
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse
from urllib.request import Request as UrlRequest, urlopen

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .crypto import decrypt_secret, encrypt_secret

MCP_PROTOCOL_VERSION = "2025-03-26"
ACCESS_TOKEN_TTL_SECONDS = 86400  # 24 hours
REFRESH_TOKEN_TTL_SECONDS = 90 * 86400  # 90 days rolling
AUTH_CODE_TTL_SECONDS = 300  # 5 minutes
MAX_FAILED_PASSCODE_ATTEMPTS = 5
PASSCODE_LOCKOUT_SECONDS = 600  # 10 minutes
MAX_AUDIT_ENTRIES = 60
CF_JWKS_CACHE_TTL_SECONDS = 3600  # 1 hour

# In-memory short-lived state (auth codes + passcode rate limiting + CF JWKS cache)
_AUTH_CODES: Dict[str, Dict[str, Any]] = {}
_PASSCODE_FAILURES: Dict[str, List[float]] = {}
_CF_JWKS_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_hex(val: str) -> str:
    return hashlib.sha256((val or "").encode("utf-8")).hexdigest()


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row and row["value"] is not None else ""


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """,
        (key, value),
    )


def _hash_passcode(passcode: str, salt: Optional[str] = None) -> str:
    s = salt or secrets.token_hex(12)
    h = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), s.encode("utf-8"), 120_000).hex()
    return f"pbkdf2${s}${h}"


def _verify_passcode(passcode: str, stored: str) -> bool:
    if not stored or not passcode:
        return False
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2":
        return False
    _, salt, expected = parts
    actual = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()
    return hmac.compare_digest(actual, expected)


def _generate_readable_passcode() -> str:
    # 3 groups of 4 uppercase alphanumeric chars (avoiding 0/O/1/I ambiguity)
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "-".join(parts)


def ensure_mcp_credentials(conn: sqlite3.Connection) -> Dict[str, Any]:
    """
    Ensures static OAuth Client ID, Client Secret, and default consent passcode exist
    in `app_settings` (with secrets Fernet-encrypted). Safe to call repeatedly.
    """
    client_id = _get_setting(conn, "mcp_static_client_id").strip()
    client_secret_enc = _get_setting(conn, "mcp_static_client_secret_enc").strip()
    passcode_hash = _get_setting(conn, "mcp_passcode_hash").strip()
    passcode_enc = _get_setting(conn, "mcp_passcode_enc").strip()

    if not client_id:
        client_id = f"sol_client_{secrets.token_hex(12)}"
        _set_setting(conn, "mcp_static_client_id", client_id)

    client_secret = decrypt_secret(client_secret_enc) if client_secret_enc else ""
    if not client_secret:
        client_secret = f"sol_secret_{secrets.token_urlsafe(24)}"
        _set_setting(conn, "mcp_static_client_secret_enc", encrypt_secret(client_secret))

    passcode_plain = decrypt_secret(passcode_enc) if passcode_enc else ""
    if not passcode_hash:
        passcode_plain = _generate_readable_passcode()
        passcode_hash = _hash_passcode(passcode_plain)
        _set_setting(conn, "mcp_passcode_hash", passcode_hash)
        _set_setting(conn, "mcp_passcode_enc", encrypt_secret(passcode_plain))

    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "passcode": passcode_plain,
    }


def rotate_mcp_credentials(conn: sqlite3.Connection, rotate_passcode: bool = False) -> Dict[str, Any]:
    client_id = f"sol_client_{secrets.token_hex(12)}"
    client_secret = f"sol_secret_{secrets.token_urlsafe(24)}"
    _set_setting(conn, "mcp_static_client_id", client_id)
    _set_setting(conn, "mcp_static_client_secret_enc", encrypt_secret(client_secret))
    if rotate_passcode:
        new_pass = _generate_readable_passcode()
        _set_setting(conn, "mcp_passcode_hash", _hash_passcode(new_pass))
        _set_setting(conn, "mcp_passcode_enc", encrypt_secret(new_pass))
    # Revoke existing tokens on rotation for safety
    _save_tokens(conn, [])
    return ensure_mcp_credentials(conn)


def _load_tokens(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    enc = _get_setting(conn, "mcp_tokens_enc").strip()
    if not enc:
        return []
    raw = decrypt_secret(enc)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _save_tokens(conn: sqlite3.Connection, tokens: List[Dict[str, Any]]) -> None:
    _set_setting(conn, "mcp_tokens_enc", encrypt_secret(json.dumps(tokens)))


def _load_dynamic_clients(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    raw = _get_setting(conn, "mcp_dynamic_clients_json").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _save_dynamic_clients(conn: sqlite3.Connection, clients: Dict[str, Dict[str, Any]]) -> None:
    _set_setting(conn, "mcp_dynamic_clients_json", json.dumps(clients))


def _load_audit_log(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    raw = _get_setting(conn, "mcp_audit_log_json").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _append_audit_log(
    conn: sqlite3.Connection,
    tool_name: str,
    status: str,
    summary: str = "",
    client_name: str = "",
) -> None:
    log = _load_audit_log(conn)
    log.insert(
        0,
        {
            "at": _utc_now_iso(),
            "tool": tool_name,
            "status": status,
            "summary": (summary or "")[:180],
            "client": client_name or "MCP Client",
        },
    )
    _set_setting(conn, "mcp_audit_log_json", json.dumps(log[:MAX_AUDIT_ENTRIES]))


def _normalize_cf_team_domain(raw: str) -> str:
    cleaned = (raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.startswith("http://"):
        cleaned = "https://" + cleaned[len("http://"):]
    if not cleaned.startswith("https://"):
        if "." not in cleaned:
            cleaned = f"https://{cleaned}.cloudflareaccess.com"
        else:
            cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    if not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("Cloudflare Team Domain must look like https://yourteam.cloudflareaccess.com")
    return f"https://{parsed.netloc.lower()}"


def get_mcp_status(conn: sqlite3.Connection, request_origin: str = "") -> Dict[str, Any]:
    creds = ensure_mcp_credentials(conn)
    enabled = _get_setting(conn, "mcp_enabled") == "1"
    allow_writes = _get_setting(conn, "mcp_allow_writes") != "0"
    allow_dcr = _get_setting(conn, "mcp_allow_dcr") == "1"
    public_url = _get_setting(conn, "mcp_public_url").strip().rstrip("/")
    cf_access_enabled = _get_setting(conn, "mcp_cf_access_enabled") == "1"
    cf_team_domain = _get_setting(conn, "mcp_cf_team_domain").strip().rstrip("/")
    cf_aud = _get_setting(conn, "mcp_cf_aud").strip()
    effective_origin = public_url or request_origin.rstrip("/")
    mcp_url = f"{effective_origin}/mcp" if effective_origin else "/mcp"

    now = time.time()
    tokens = [t for t in _load_tokens(conn) if float(t.get("refresh_expires_at") or 0) > now]
    active_sessions = [
        {
            "id": t.get("id"),
            "client_id": t.get("client_id"),
            "client_name": t.get("client_name") or t.get("client_id") or "Connected App",
            "scope": t.get("scope") or "sol:read sol:write",
            "created_at": t.get("created_at"),
            "last_used_at": t.get("last_used_at"),
        }
        for t in tokens
    ]
    audit = _load_audit_log(conn)

    return {
        "enabled": enabled,
        "allow_writes": allow_writes,
        "allow_dcr": allow_dcr,
        "public_url": public_url,
        "mcp_url": mcp_url,
        "cf_access_enabled": cf_access_enabled,
        "cf_team_domain": cf_team_domain,
        "cf_aud": cf_aud,
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "passcode": creds["passcode"],
        "active_sessions": active_sessions,
        "active_session_count": len(active_sessions),
        "tool_count": len(MCP_TOOLS),
        "recent_audit": audit[:20],
    }


def save_mcp_settings(
    conn: sqlite3.Connection,
    enabled: Optional[bool] = None,
    allow_writes: Optional[bool] = None,
    allow_dcr: Optional[bool] = None,
    public_url: Optional[str] = None,
    passcode: Optional[str] = None,
    cf_access_enabled: Optional[bool] = None,
    cf_team_domain: Optional[str] = None,
    cf_aud: Optional[str] = None,
) -> Dict[str, Any]:
    ensure_mcp_credentials(conn)
    if enabled is not None:
        _set_setting(conn, "mcp_enabled", "1" if enabled else "0")
    if allow_writes is not None:
        _set_setting(conn, "mcp_allow_writes", "1" if allow_writes else "0")
    if allow_dcr is not None:
        _set_setting(conn, "mcp_allow_dcr", "1" if allow_dcr else "0")
    if public_url is not None:
        cleaned = public_url.strip().rstrip("/")
        if cleaned and not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            raise ValueError("Public URL must start with https:// (e.g. https://sol.yourdomain.com)")
        _set_setting(conn, "mcp_public_url", cleaned)
    if cf_access_enabled is not None:
        _set_setting(conn, "mcp_cf_access_enabled", "1" if cf_access_enabled else "0")
    if cf_team_domain is not None:
        _set_setting(conn, "mcp_cf_team_domain", _normalize_cf_team_domain(cf_team_domain))
    if cf_aud is not None:
        _set_setting(conn, "mcp_cf_aud", cf_aud.strip())
    if passcode is not None and passcode.strip():
        clean_pass = passcode.strip()
        if len(clean_pass) < 6:
            raise ValueError("Consent passcode must be at least 6 characters.")
        _set_setting(conn, "mcp_passcode_hash", _hash_passcode(clean_pass))
        _set_setting(conn, "mcp_passcode_enc", encrypt_secret(clean_pass))
    return get_mcp_status(conn)


def revoke_mcp_tokens(conn: sqlite3.Connection, session_id: Optional[str] = None) -> int:
    tokens = _load_tokens(conn)
    if session_id is None:
        count = len(tokens)
        _save_tokens(conn, [])
        return count
    kept = [t for t in tokens if t.get("id") != session_id]
    removed = len(tokens) - len(kept)
    _save_tokens(conn, kept)
    return removed


def resolve_public_origin(conn: sqlite3.Connection, request_headers: Any, request_url: Any) -> str:
    configured = _get_setting(conn, "mcp_public_url").strip().rstrip("/")
    if configured:
        return configured
    proto = (request_headers.get("x-forwarded-proto") or request_url.scheme or "https").split(",")[0].strip()
    host = (request_headers.get("x-forwarded-host") or request_headers.get("host") or request_url.netloc or "").split(",")[0].strip()
    if host:
        return f"{proto}://{host}".rstrip("/")
    return f"{request_url.scheme}://{request_url.netloc}".rstrip("/")


# ---------------------------------------------------------------------------
# OAuth 2.1 Discovery, Dynamic Client Registration, Consent & Token Issuance
# ---------------------------------------------------------------------------
def build_protected_resource_metadata(origin: str) -> Dict[str, Any]:
    return {
        "resource": f"{origin}/mcp",
        "authorization_servers": [origin],
        "scopes_supported": ["sol:read", "sol:write"],
        "bearer_methods_supported": ["header"],
    }


def build_authorization_server_metadata(conn: sqlite3.Connection, origin: str) -> Dict[str, Any]:
    allow_dcr = _get_setting(conn, "mcp_allow_dcr") == "1"
    meta: Dict[str, Any] = {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/oauth/authorize",
        "token_endpoint": f"{origin}/oauth/token",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic", "none"],
        "scopes_supported": ["sol:read", "sol:write"],
    }
    if allow_dcr:
        meta["registration_endpoint"] = f"{origin}/oauth/register"
    return meta


def register_dynamic_client(conn: sqlite3.Connection, body: Dict[str, Any]) -> Dict[str, Any]:
    if _get_setting(conn, "mcp_enabled") != "1":
        raise PermissionError("Sol MCP server is currently disabled in Settings.")
    if _get_setting(conn, "mcp_allow_dcr") != "1":
        raise PermissionError(
            "Dynamic Client Registration is disabled. Use the static OAuth Client ID and Client Secret from Sol Settings -> AI & MCP."
        )

    redirect_uris = body.get("redirect_uris") or []
    if not isinstance(redirect_uris, list) or not redirect_uris:
        raise ValueError("redirect_uris must be a non-empty list of HTTPS URLs.")
    for uri in redirect_uris:
        parsed = urlparse(str(uri))
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError(f"Invalid redirect_uri: {uri}")

    client_id = f"sol_dyn_{secrets.token_hex(12)}"
    client_secret = f"sol_dsec_{secrets.token_urlsafe(24)}"
    client_name = str(body.get("client_name") or "Gemini Custom App").strip()[:80]
    auth_method = str(body.get("token_endpoint_auth_method") or "client_secret_post")

    clients = _load_dynamic_clients(conn)
    # Cap stored dynamic clients to prevent unbounded growth
    if len(clients) >= 25:
        oldest_key = sorted(clients.keys(), key=lambda k: clients[k].get("created_at", ""))[0]
        clients.pop(oldest_key, None)

    record = {
        "client_id": client_id,
        "client_secret_hash": _sha256_hex(client_secret),
        "client_name": client_name,
        "redirect_uris": [str(u) for u in redirect_uris],
        "token_endpoint_auth_method": auth_method,
        "created_at": _utc_now_iso(),
    }
    clients[client_id] = record
    _save_dynamic_clients(conn, clients)

    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "client_id_issued_at": int(time.time()),
        "client_secret_expires_at": 0,
        "client_name": client_name,
        "redirect_uris": record["redirect_uris"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
    }


def _resolve_oauth_client(conn: sqlite3.Connection, client_id: str) -> Optional[Dict[str, Any]]:
    creds = ensure_mcp_credentials(conn)
    if client_id and hmac.compare_digest(client_id, creds["client_id"]):
        return {
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "client_name": "Sol MCP Client (Gemini)",
            "is_static": True,
            "redirect_uris": [],
        }
    dyn = _load_dynamic_clients(conn).get(client_id)
    if dyn:
        return {
            "client_id": dyn["client_id"],
            "client_secret_hash": dyn.get("client_secret_hash"),
            "client_name": dyn.get("client_name") or "Dynamic MCP Client",
            "is_static": False,
            "redirect_uris": dyn.get("redirect_uris") or [],
        }
    return None


def _is_valid_redirect_uri(uri: str, client: Dict[str, Any]) -> bool:
    if not uri:
        return False
    parsed = urlparse(uri)
    if parsed.scheme == "https" and parsed.netloc:
        if client.get("is_static"):
            return True
        allowed = client.get("redirect_uris") or []
        return not allowed or uri in allowed
    if parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1"):
        return True
    return False


def _check_passcode_rate_limit(ip: str) -> bool:
    now = time.time()
    recent = [ts for ts in _PASSCODE_FAILURES.get(ip, []) if now - ts < PASSCODE_LOCKOUT_SECONDS]
    _PASSCODE_FAILURES[ip] = recent
    return len(recent) < MAX_FAILED_PASSCODE_ATTEMPTS


def _record_passcode_failure(ip: str) -> None:
    now = time.time()
    recent = [ts for ts in _PASSCODE_FAILURES.get(ip, []) if now - ts < PASSCODE_LOCKOUT_SECONDS]
    recent.append(now)
    _PASSCODE_FAILURES[ip] = recent


def render_authorize_html(
    *,
    client_name: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    allow_writes: bool,
    error_message: str = "",
) -> str:
    e = html.escape
    perm_label = (
        "Full Read &amp; Write (Budget, Categories, Transactions, Recurring, Rules, Accounts &amp; Reports)"
        if allow_writes
        else "Read-Only (Overview, Spending Plan, Transactions &amp; Reports)"
    )
    err_html = (
        f'<div class="err">{e(error_message)}</div>' if error_message else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Authorize MCP Access · Sol</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100dvh;
      display: grid;
      place-items: center;
      padding: 20px;
      background: #0b0f17;
      color: #f4f6fb;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    .card {{
      width: 100%;
      max-width: 420px;
      background: #121826;
      border: 1px solid rgba(255,255,255,0.1);
      border-radius: 18px;
      padding: 24px;
      box-shadow: 0 24px 64px rgba(0,0,0,0.45);
    }}
    h1 {{ margin: 0 0 6px; font-size: 20px; font-weight: 800; letter-spacing: -0.02em; }}
    p {{ margin: 0; color: #94a3b8; font-size: 13.5px; line-height: 1.5; }}
    .meta {{
      margin: 16px 0;
      padding: 12px 14px;
      border-radius: 12px;
      background: #0b0f17;
      border: 1px solid rgba(255,255,255,0.08);
      font-size: 12.5px;
      line-height: 1.55;
    }}
    .meta strong {{ color: #f8fafc; }}
    label {{ display: block; font-size: 12px; font-weight: 700; color: #cbd5e1; margin-bottom: 6px; }}
    input[type="password"] {{
      width: 100%;
      padding: 10px 12px;
      border-radius: 11px;
      border: 1px solid rgba(255,255,255,0.14);
      background: #0b0f17;
      color: #ffffff;
      font-size: 15px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      letter-spacing: 0.06em;
    }}
    input[type="password"]:focus {{
      outline: none;
      border-color: #ea580c;
      box-shadow: 0 0 0 3px rgba(234,88,12,0.22);
    }}
    .err {{
      margin: 12px 0;
      padding: 10px 12px;
      border-radius: 10px;
      background: rgba(220,58,52,0.16);
      border: 1px solid rgba(220,58,52,0.35);
      color: #fca5a5;
      font-size: 12.5px;
      font-weight: 600;
    }}
    .actions {{
      display: flex;
      gap: 10px;
      margin-top: 16px;
    }}
    button {{
      flex: 1;
      padding: 10px 14px;
      border-radius: 11px;
      border: 1px solid rgba(255,255,255,0.12);
      font-size: 14px;
      font-weight: 700;
      cursor: pointer;
    }}
    .btn-deny {{ background: transparent; color: #cbd5e1; }}
    .btn-allow {{ background: #ea580c; border-color: #ea580c; color: #ffffff; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Connect to Sol Budget</h1>
    <p><strong>{e(client_name)}</strong> is requesting MCP access to your Sol Household Finance instance.</p>
    <div class="meta">
      <div><strong>Access Level:</strong> {perm_label}</div>
      <div><strong>Redirect:</strong> {e(urlparse(redirect_uri).netloc)}</div>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="client_id" value="{e(client_id)}" />
      <input type="hidden" name="redirect_uri" value="{e(redirect_uri)}" />
      <input type="hidden" name="state" value="{e(state)}" />
      <input type="hidden" name="scope" value="{e(scope)}" />
      <input type="hidden" name="code_challenge" value="{e(code_challenge)}" />
      <input type="hidden" name="code_challenge_method" value="{e(code_challenge_method)}" />
      <label for="passcode">Sol MCP Consent Passcode (from Settings &rarr; AI &amp; MCP)</label>
      <input id="passcode" name="passcode" type="password" placeholder="XXXX-XXXX-XXXX" required autofocus />
      <div class="actions">
        <button type="submit" name="decision" value="deny" class="btn-deny" formnovalidate>Deny</button>
        <button type="submit" name="decision" value="approve" class="btn-allow">Approve</button>
      </div>
    </form>
  </div>
</body>
</html>"""


def create_authorization_code(
    conn: sqlite3.Connection,
    *,
    client_id: str,
    redirect_uri: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    passcode: str,
    remote_ip: str,
) -> Tuple[Optional[str], Optional[str]]:
    if _get_setting(conn, "mcp_enabled") != "1":
        return None, "Sol MCP server is disabled in Settings."
    if not _check_passcode_rate_limit(remote_ip):
        return None, "Too many incorrect passcode attempts. Wait 10 minutes and try again."

    client = _resolve_oauth_client(conn, client_id)
    if not client or not _is_valid_redirect_uri(redirect_uri, client):
        return None, "Invalid client_id or redirect_uri."

    stored_hash = _get_setting(conn, "mcp_passcode_hash")
    if not _verify_passcode(passcode.strip(), stored_hash):
        _record_passcode_failure(remote_ip)
        return None, "Incorrect Sol MCP consent passcode."

    # Prune expired codes
    now = time.time()
    for k in [k for k, v in _AUTH_CODES.items() if v["expires_at"] < now]:
        _AUTH_CODES.pop(k, None)

    code = secrets.token_urlsafe(32)
    _AUTH_CODES[code] = {
        "client_id": client["client_id"],
        "client_name": client["client_name"],
        "redirect_uri": redirect_uri,
        "scope": scope or "sol:read sol:write",
        "code_challenge": code_challenge or "",
        "code_challenge_method": (code_challenge_method or "S256").upper(),
        "expires_at": now + AUTH_CODE_TTL_SECONDS,
    }
    return code, None


def exchange_oauth_token(
    conn: sqlite3.Connection,
    *,
    grant_type: str,
    code: str = "",
    redirect_uri: str = "",
    client_id: str = "",
    client_secret: str = "",
    code_verifier: str = "",
    refresh_token: str = "",
) -> Dict[str, Any]:
    if _get_setting(conn, "mcp_enabled") != "1":
        raise PermissionError("Sol MCP server is disabled.")

    now = time.time()
    tokens = [t for t in _load_tokens(conn) if float(t.get("refresh_expires_at") or 0) > now]

    if grant_type == "authorization_code":
        entry = _AUTH_CODES.pop(code, None)
        if not entry or entry["expires_at"] < now:
            raise ValueError("Invalid or expired authorization code.")
        if client_id and entry["client_id"] != client_id:
            raise ValueError("client_id mismatch.")
        if redirect_uri and entry["redirect_uri"] != redirect_uri:
            raise ValueError("redirect_uri mismatch.")

        client = _resolve_oauth_client(conn, entry["client_id"])
        if not client:
            raise ValueError("Unknown OAuth client.")

        # Verify client_secret if provided (or required for static clients without PKCE)
        if client_secret:
            if client.get("is_static"):
                if not hmac.compare_digest(client_secret, client["client_secret"]):
                    raise ValueError("Invalid client_secret.")
            elif client.get("client_secret_hash"):
                if not hmac.compare_digest(_sha256_hex(client_secret), client["client_secret_hash"]):
                    raise ValueError("Invalid client_secret.")

        # Verify PKCE S256 when a code_challenge was supplied
        if entry.get("code_challenge"):
            if not code_verifier:
                raise ValueError("Missing PKCE code_verifier.")
            if entry.get("code_challenge_method") == "S256":
                if not hmac.compare_digest(_pkce_s256(code_verifier), entry["code_challenge"]):
                    raise ValueError("Invalid PKCE code_verifier.")
            elif not hmac.compare_digest(code_verifier, entry["code_challenge"]):
                raise ValueError("Invalid PKCE code_verifier.")
        elif not client_secret:
            raise ValueError("Either PKCE code_challenge or client_secret is required.")

        access_tok = f"sol_at_{secrets.token_urlsafe(36)}"
        refresh_tok = f"sol_rt_{secrets.token_urlsafe(36)}"
        session = {
            "id": secrets.token_hex(8),
            "client_id": entry["client_id"],
            "client_name": entry["client_name"],
            "scope": entry["scope"],
            "access_token_hash": _sha256_hex(access_tok),
            "refresh_token_hash": _sha256_hex(refresh_tok),
            "created_at": _utc_now_iso(),
            "last_used_at": _utc_now_iso(),
            "expires_at": now + ACCESS_TOKEN_TTL_SECONDS,
            "refresh_expires_at": now + REFRESH_TOKEN_TTL_SECONDS,
        }
        tokens.append(session)
        _save_tokens(conn, tokens[-20:])
        return {
            "access_token": access_tok,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL_SECONDS,
            "refresh_token": refresh_tok,
            "scope": entry["scope"],
        }

    if grant_type == "refresh_token":
        if not refresh_token:
            raise ValueError("Missing refresh_token.")
        rt_hash = _sha256_hex(refresh_token)
        match = next((t for t in tokens if hmac.compare_digest(t.get("refresh_token_hash", ""), rt_hash)), None)
        if not match:
            raise ValueError("Invalid or expired refresh_token.")

        new_access = f"sol_at_{secrets.token_urlsafe(36)}"
        new_refresh = f"sol_rt_{secrets.token_urlsafe(36)}"
        match["access_token_hash"] = _sha256_hex(new_access)
        match["refresh_token_hash"] = _sha256_hex(new_refresh)
        match["expires_at"] = now + ACCESS_TOKEN_TTL_SECONDS
        match["refresh_expires_at"] = now + REFRESH_TOKEN_TTL_SECONDS
        match["last_used_at"] = _utc_now_iso()
        _save_tokens(conn, tokens)
        return {
            "access_token": new_access,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL_SECONDS,
            "refresh_token": new_refresh,
            "scope": match.get("scope") or "sol:read sol:write",
        }

    raise ValueError(f"Unsupported grant_type: {grant_type}")


def verify_bearer_token(conn: sqlite3.Connection, auth_header: str) -> Optional[Dict[str, Any]]:
    if _get_setting(conn, "mcp_enabled") != "1":
        return None
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return None
    raw_tok = auth_header[7:].strip()
    if not raw_tok:
        return None
    tok_hash = _sha256_hex(raw_tok)
    now = time.time()
    tokens = _load_tokens(conn)
    for t in tokens:
        if hmac.compare_digest(t.get("access_token_hash", ""), tok_hash) and float(t.get("expires_at") or 0) > now:
            t["last_used_at"] = _utc_now_iso()
            _save_tokens(conn, tokens)
            return t
    return None


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def _jwk_to_rsa_public_key(jwk: Dict[str, Any]):
    if jwk.get("kty") != "RSA" or not jwk.get("n") or not jwk.get("e"):
        return None
    n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
    e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
    return rsa.RSAPublicNumbers(e, n).public_key()


def _fetch_cf_jwks(team_domain: str, *, force_refresh: bool = False) -> Dict[str, Any]:
    now = time.time()
    cached = _CF_JWKS_CACHE.get(team_domain)
    if not force_refresh and cached and (now - cached[0]) < CF_JWKS_CACHE_TTL_SECONDS:
        return cached[1]
    certs_url = f"{team_domain.rstrip('/')}/cdn-cgi/access/certs"
    req = UrlRequest(certs_url, headers={"Accept": "application/json", "User-Agent": "Sol-MCP/1.22"})
    with urlopen(req, timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    keys_by_kid: Dict[str, Any] = {}
    for jwk in data.get("keys") or []:
        kid = str(jwk.get("kid") or "").strip()
        pub = _jwk_to_rsa_public_key(jwk)
        if kid and pub is not None:
            keys_by_kid[kid] = pub
    _CF_JWKS_CACHE[team_domain] = (now, keys_by_kid)
    return keys_by_kid


def verify_cf_access_jwt(
    conn: sqlite3.Connection,
    jwt_token: str,
    *,
    jwks_override: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Cryptographically verifies a Cloudflare Access `Cf-Access-Jwt-Assertion` JWT
    (RS256 signature against Cloudflare's JWKS + issuer, audience, and expiry checks).
    """
    if _get_setting(conn, "mcp_enabled") != "1":
        return None
    if _get_setting(conn, "mcp_cf_access_enabled") != "1":
        return None
    team_domain = _get_setting(conn, "mcp_cf_team_domain").strip().rstrip("/")
    expected_aud = _get_setting(conn, "mcp_cf_aud").strip()
    token = (jwt_token or "").strip()
    if not team_domain or not expected_aud or not token:
        return None

    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        signature = _b64url_decode(sig_b64)
    except Exception:
        return None

    if header.get("alg") != "RS256":
        return None
    kid = str(header.get("kid") or "").strip()
    if not kid:
        return None

    now = time.time()
    skew = 30
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)) or float(exp) <= (now - skew):
        return None
    nbf = payload.get("nbf")
    if isinstance(nbf, (int, float)) and float(nbf) > (now + skew):
        return None

    iss = str(payload.get("iss") or "").strip().rstrip("/").lower()
    if iss != team_domain.lower():
        return None

    aud_claim = payload.get("aud")
    aud_list = aud_claim if isinstance(aud_claim, list) else ([aud_claim] if isinstance(aud_claim, str) else [])
    if not any(hmac.compare_digest(str(a), expected_aud) for a in aud_list):
        return None

    try:
        if jwks_override is not None:
            keys_by_kid = jwks_override
        else:
            keys_by_kid = _fetch_cf_jwks(team_domain, force_refresh=False)
            if kid not in keys_by_kid:
                keys_by_kid = _fetch_cf_jwks(team_domain, force_refresh=True)
    except Exception:
        return None

    pub_key = keys_by_kid.get(kid)
    if pub_key is None:
        return None

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception:
        return None

    email = str(payload.get("email") or payload.get("sub") or "Cloudflare Access").strip()
    return {
        "auth_type": "cloudflare_access",
        "client_name": f"Cloudflare Access ({email})",
        "email": email,
        "scope": "sol:read sol:write",
    }


# ---------------------------------------------------------------------------
# MCP Tool Catalog (Full Read & Write across Sol)
# ---------------------------------------------------------------------------
def _tool(
    name: str,
    description: str,
    properties: Dict[str, Any],
    required: Optional[List[str]] = None,
    *,
    read_only: bool = False,
    destructive: bool = False,
    idempotent: bool = False,
) -> Dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        },
    }


MCP_TOOLS: List[Dict[str, Any]] = [
    # --- READ TOOLS ---
    _tool(
        "get_dashboard",
        "Get Sol's household dashboard overview for a month (net worth, spending plan summary, accounts, recent transactions, needs-review queue).",
        {"month": {"type": "string", "description": "Optional YYYY-MM month (defaults to current month)."}},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "get_spending_plan",
        "Get the full monthly Spending Plan / budget (income, top bills & subscriptions, category groups, subcategories, planned targets, actual spent, and remaining).",
        {"month": {"type": "string", "description": "Optional YYYY-MM month (defaults to current month)."}},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "run_report",
        "Run a spending & cash-flow report with flexible date range, account, category, category group, spending filter, and merchant search filters.",
        {
            "start_month": {"type": "string", "description": "Start month YYYY-MM."},
            "end_month": {"type": "string", "description": "End month YYYY-MM."},
            "account_id": {"type": "integer", "description": "Optional account ID filter."},
            "category_id": {"type": "integer", "description": "Optional category ID filter."},
            "group_id": {"type": "integer", "description": "Optional category group ID filter."},
            "spending_filter": {
                "type": "string",
                "description": "Optional filter: all (default) | non_bills | bills_only.",
            },
            "search": {"type": "string", "description": "Optional merchant/notes search filter."},
        },
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_accounts",
        "List all household accounts with latest balances, institutions, types, sync cadences, closed/hidden status, and Home group order.",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "get_balance_history",
        "Get historical balance time-series points for a single account or a combined group ('investments', 'zillow', 'cash', 'credit', 'loans').",
        {
            "account_id": {"type": "integer", "description": "Optional single account ID."},
            "group": {"type": "string", "description": "Optional combined group: investments | zillow | cash | credit | loans | all."},
            "include_closed": {"type": "boolean", "description": "Include closed accounts in group totals."},
        },
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_transactions",
        "Search and filter household transactions.",
        {
            "month": {"type": "string", "description": "Optional YYYY-MM filter (leave empty for all months or use start_date/end_date)."},
            "start_date": {"type": "string", "description": "Optional YYYY-MM-DD start date."},
            "end_date": {"type": "string", "description": "Optional YYYY-MM-DD end date."},
            "search": {"type": "string", "description": "Search merchant, notes, or tags."},
            "account_id": {"type": "integer", "description": "Filter by account ID."},
            "category_id": {"type": "integer", "description": "Filter by category ID."},
            "group_id": {"type": "integer", "description": "Filter by category group ID."},
            "bucket": {"type": "string", "description": "Filter: uncategorized | bills | income | transfer | fixed | flex."},
            "review_status": {"type": "string", "description": "Filter: needs_review | reviewed."},
            "include_hidden": {"type": "boolean", "description": "Include hidden transactions (default false)."},
            "limit": {"type": "integer", "description": "Max rows to return (default 100, max 500)."},
            "offset": {"type": "integer", "description": "Optional pagination offset (default 0)."},
        },
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_categories",
        "List all category groups and subcategories (IDs, names, icons, sections, budget_mode, budget_bucket, include_in_budget, sort_order).",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_recurring_bills",
        "List all recurring Top Bills & Subscriptions (expected amounts, due days, frequencies, intervals, custom dates, linked categories/accounts, regex patterns, amount bounds).",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "get_recurring_suggestions",
        "Discover recurring bills, subscriptions, and paychecks automatically from unlinked transaction history ($0 local analysis).",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_rules",
        "List all transaction automation rules.",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "list_merchants",
        "List merchants with transaction counts and total spend.",
        {},
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "find_transfer_candidates",
        "Find opposite-sign candidate transactions on other accounts that can be linked as a transfer pair with tx_id.",
        {"tx_id": {"type": "integer", "description": "Transaction ID to find transfer peers for."}},
        required=["tx_id"],
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "preview_rule",
        "Preview which existing transactions a rule will match (returns total_matches and sample_matches) before creating or updating the rule.",
        {
            "match_type": {"type": "string", "description": "Match mode: contains | exact | regex."},
            "match_merchant_regex": {"type": "string", "description": "Merchant text or regex pattern to match (comma-separated terms in contains mode)."},
            "exclude_merchant_contains": {"type": "string", "description": "Optional comma-separated terms that must NOT appear in the merchant name."},
            "direction": {"type": "string", "description": "Optional transaction direction filter: any | expense | income."},
            "match_account_id": {"type": "integer", "description": "Optional account ID filter."},
            "min_amount": {"type": "number", "description": "Optional minimum amount (set equal to max_amount for exact amount, or omit max_amount for greater-than-or-equal)."},
            "max_amount": {"type": "number", "description": "Optional maximum amount (omit min_amount for less-than-or-equal)."},
        },
        read_only=True,
        idempotent=True,
    ),
    _tool(
        "get_category_suggestions",
        "Get smart, ranked category and Transfer - <Account> suggestions for a transaction or merchant.",
        {
            "tx_id": {"type": "integer", "description": "Optional transaction ID to analyze."},
            "merchant": {"type": "string", "description": "Optional merchant text."},
            "amount": {"type": "number", "description": "Optional signed amount."},
            "account_id": {"type": "integer", "description": "Optional account ID."},
            "tx_date": {"type": "string", "description": "Optional YYYY-MM-DD date."},
            "limit": {"type": "integer", "description": "Max suggestions (default 6, max 12)."},
        },
        read_only=True,
        idempotent=True,
    ),
    # --- TRANSACTIONS WRITE TOOLS ---
    _tool(
        "create_transaction",
        "Create a new transaction with full control over every field (expenses are negative amounts, income is positive).",
        {
            "account_id": {"type": "integer", "description": "Account ID."},
            "tx_date": {"type": "string", "description": "Date in YYYY-MM-DD format."},
            "amount": {"type": "number", "description": "Signed amount: negative for expenses/outflows, positive for income/inflows."},
            "merchant_raw": {"type": "string", "description": "Merchant or statement description."},
            "merchant_clean": {"type": "string", "description": "Optional display merchant name."},
            "category_id": {"type": "integer", "description": "Optional category ID."},
            "transfer_account_id": {"type": "integer", "description": "Optional target account ID for Simplifi-style Transfer - <Account> linking."},
            "is_bill": {"type": "integer", "description": "1 if Top Bill/Subscription, else 0."},
            "bill_id": {"type": "integer", "description": "Optional recurring bill ID to link."},
            "is_reviewed": {"type": "integer", "description": "1 = reviewed, 0 = needs review."},
            "is_transfer": {"type": "integer", "description": "1 if transfer, else 0."},
            "is_hidden": {"type": "integer", "description": "1 to hide completely, else 0."},
            "exclude_from_budget": {"type": "integer", "description": "1 to hide from Spending Plan only, else 0."},
            "exclude_from_reports": {"type": "integer", "description": "1 to hide from Reports only, else 0."},
            "include_transfer_in_budget": {"type": "integer", "description": "1 to opt a transfer into Spending Plan, else 0."},
            "include_transfer_in_reports": {"type": "integer", "description": "1 to opt a transfer into Reports, else 0."},
            "tags": {"type": "string", "description": "Comma-separated tags."},
            "notes": {"type": "string", "description": "Notes/memo."},
        },
        required=["account_id", "tx_date", "amount", "merchant_raw"],
    ),
    _tool(
        "update_transaction",
        "Update any field on an existing transaction (merchant, category, Transfer - <Account>, date, amount, account, bill link, pending/posted status, reviewed, transfer, hide/opt-in flags, tags, notes, and optional bulk merchant rename).",
        {
            "tx_id": {"type": "integer", "description": "Transaction ID to update."},
            "account_id": {"type": "integer"},
            "tx_date": {"type": "string", "description": "YYYY-MM-DD."},
            "amount": {"type": "number", "description": "Signed amount."},
            "merchant_clean": {"type": "string"},
            "rename_all_matching": {"type": "boolean", "description": "Rename all transactions with the previous merchant name."},
            "create_rename_rule": {"type": "boolean", "description": "Also create a renaming rule for future imports."},
            "category_id": {"type": "integer"},
            "clear_category": {"type": "boolean"},
            "transfer_account_id": {"type": "integer", "description": "Set to another account ID to link or auto-create a Transfer - <Account> counterpart (null to unlink)."},
            "is_bill": {"type": "integer", "description": "0 or 1."},
            "bill_id": {"type": "integer"},
            "clear_bill": {"type": "boolean"},
            "is_pending": {"type": "integer", "description": "0 = posted, 1 = pending."},
            "is_reviewed": {"type": "integer", "description": "0 or 1."},
            "is_transfer": {"type": "integer", "description": "0 or 1."},
            "is_hidden": {"type": "integer", "description": "0 or 1."},
            "exclude_from_budget": {"type": "integer", "description": "0 or 1."},
            "exclude_from_reports": {"type": "integer", "description": "0 or 1."},
            "include_transfer_in_budget": {"type": "integer", "description": "0 or 1."},
            "include_transfer_in_reports": {"type": "integer", "description": "0 or 1."},
            "tags": {"type": "string"},
            "notes": {"type": "string"},
        },
        required=["tx_id"],
        idempotent=True,
    ),
    _tool(
        "delete_transaction",
        "Delete a transaction permanently (also records a Plaid tombstone so it will not re-import).",
        {"tx_id": {"type": "integer", "description": "Transaction ID to delete."}},
        required=["tx_id"],
        destructive=True,
    ),
    _tool(
        "split_transaction",
        "Split a transaction into multiple categorized child rows whose amounts sum to the original transaction amount.",
        {
            "tx_id": {"type": "integer", "description": "Transaction ID to split."},
            "splits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "amount": {"type": "number"},
                        "category_id": {"type": "integer"},
                        "merchant_clean": {"type": "string"},
                        "is_bill": {"type": "integer"},
                        "bill_id": {"type": "integer"},
                        "exclude_from_budget": {"type": "integer"},
                        "exclude_from_reports": {"type": "integer"},
                        "notes": {"type": "string"},
                        "tags": {"type": "string"},
                    },
                    "required": ["amount"],
                },
            },
        },
        required=["tx_id", "splits"],
    ),
    _tool(
        "unsplit_transaction",
        "Restore an unsplit original transaction from one of its split child rows.",
        {"tx_id": {"type": "integer", "description": "Split child or parent transaction ID."}},
        required=["tx_id"],
    ),
    _tool(
        "bulk_update_transactions",
        "Perform a bulk action on multiple transaction IDs: categorize, review, unreview, hide_budget, unhide_budget, hide_reports, unhide_reports, hide_all, unhide_all, rename, link_bill, tag, or delete.",
        {
            "tx_ids": {"type": "array", "items": {"type": "integer"}},
            "action": {"type": "string", "description": "Action name (categorize | review | unreview | hide_budget | unhide_budget | hide_reports | unhide_reports | hide_all | unhide_all | rename | link_bill | tag | delete)."},
            "category_id": {"type": "integer"},
            "merchant_clean": {"type": "string"},
            "bill_id": {"type": "integer"},
            "tags": {"type": "string"},
        },
        required=["tx_ids", "action"],
        destructive=True,
    ),
    _tool(
        "review_all_transactions",
        "Mark all unreviewed transactions (optionally limited to a YYYY-MM month) as reviewed.",
        {"month": {"type": "string", "description": "Optional YYYY-MM month."}},
        idempotent=True,
    ),
    _tool(
        "link_transfer_pair",
        "Link two opposite-sign transactions on different accounts as a transfer pair (automatically defaults both to the Transfer category).",
        {
            "tx_id": {"type": "integer"},
            "peer_tx_id": {"type": "integer"},
        },
        required=["tx_id", "peer_tx_id"],
        idempotent=True,
    ),
    _tool(
        "unlink_transfer_pair",
        "Unlink a transfer pair and prevent it from auto-relinking.",
        {"tx_id": {"type": "integer"}},
        required=["tx_id"],
        idempotent=True,
    ),
    _tool(
        "auto_link_transfers",
        "Automatically detect and link matching opposite-sign transfer pairs across accounts.",
        {},
        idempotent=True,
    ),
    _tool(
        "rename_merchant",
        "Rename a merchant across all matching transactions and optionally create a renaming rule and default category.",
        {
            "old_merchant": {"type": "string"},
            "new_merchant": {"type": "string"},
            "create_rule": {"type": "boolean"},
            "default_category_id": {"type": "integer"},
        },
        required=["old_merchant", "new_merchant"],
    ),
    # --- BUDGET & CATEGORIES / GROUPS WRITE TOOLS ---
    _tool(
        "set_budget_target",
        "Set or update a monthly Spending Plan / budget planned target for a category, category group, recurring bill, income, or bucket.",
        {
            "month": {"type": "string", "description": "YYYY-MM month."},
            "scope_type": {"type": "string", "description": "category | group | bill | income | bucket."},
            "planned_amount": {"type": "number", "description": "Planned dollar amount (>= 0)."},
            "category_id": {"type": "integer", "description": "Required when scope_type is 'category'."},
            "group_id": {"type": "integer", "description": "Required when scope_type is 'group'."},
            "bill_id": {"type": "integer", "description": "Required when scope_type is 'bill'."},
            "bucket_name": {"type": "string", "description": "Optional bucket name when scope_type is 'bucket' or 'income'."},
        },
        required=["month", "scope_type", "planned_amount"],
        idempotent=True,
    ),
    _tool(
        "create_category_group",
        "Create a new category group.",
        {
            "name": {"type": "string"},
            "icon": {"type": "string"},
            "section": {"type": "string", "description": "expense | income | transfer | ignored."},
            "budget_mode": {"type": "string", "description": "subcategory | group."},
            "budget_bucket": {"type": "string", "description": "flex | fixed | income | transfer | ignored."},
            "include_in_budget": {"type": "integer", "description": "1 = show in Spending Plan, 0 = hide from Spending Plan."},
            "sort_order": {"type": "integer"},
        },
        required=["name"],
    ),
    _tool(
        "update_category_group",
        "Update any field on a category group (name, icon, section, budget_mode, budget_bucket, include_in_budget, sort_order).",
        {
            "group_id": {"type": "integer"},
            "name": {"type": "string"},
            "icon": {"type": "string"},
            "section": {"type": "string"},
            "budget_mode": {"type": "string"},
            "budget_bucket": {"type": "string"},
            "include_in_budget": {"type": "integer"},
            "sort_order": {"type": "integer"},
        },
        required=["group_id"],
        idempotent=True,
    ),
    _tool(
        "delete_category_group",
        "Delete a category group and its subcategories (transactions are preserved as uncategorized).",
        {"group_id": {"type": "integer"}},
        required=["group_id"],
        destructive=True,
    ),
    _tool(
        "create_category",
        "Create a new subcategory inside a category group.",
        {
            "group_id": {"type": "integer"},
            "name": {"type": "string"},
            "icon": {"type": "string"},
            "budget_bucket": {"type": "string", "description": "flex | fixed | income | transfer | ignored."},
            "include_in_budget": {"type": "integer", "description": "1 = show in Spending Plan, 0 = hide."},
            "sort_order": {"type": "integer"},
        },
        required=["group_id", "name"],
    ),
    _tool(
        "update_category",
        "Update any field on a category (move to another group_id, rename, icon, budget_bucket, include_in_budget, sort_order).",
        {
            "category_id": {"type": "integer"},
            "group_id": {"type": "integer"},
            "name": {"type": "string"},
            "icon": {"type": "string"},
            "budget_bucket": {"type": "string"},
            "include_in_budget": {"type": "integer"},
            "sort_order": {"type": "integer"},
        },
        required=["category_id"],
        idempotent=True,
    ),
    _tool(
        "delete_category",
        "Delete a category (existing transactions remain intact as uncategorized).",
        {"category_id": {"type": "integer"}},
        required=["category_id"],
        destructive=True,
    ),
    _tool(
        "bulk_category_budget_visibility",
        "Bulk show or hide categories in the Spending Plan.",
        {
            "include_in_budget": {"type": "integer", "description": "1 to show in Spending Plan, 0 to hide."},
            "only_with_targets": {"type": "boolean", "description": "If true, only include categories that have a budget target."},
        },
        required=["include_in_budget"],
        idempotent=True,
    ),
    # --- RECURRING BILLS, SUBSCRIPTIONS & INCOME WRITE TOOLS ---
    _tool(
        "create_recurring_bill",
        "Create a recurring Bill, Subscription, or Recurring Income with full control over flow_type, frequency, due day, custom dates, category, account, Transfer - <Account>, budget/report visibility, and auto-matching regex.",
        {
            "name": {"type": "string"},
            "expected_amount": {"type": "number", "description": "Positive expected amount per occurrence."},
            "flow_type": {"type": "string", "description": "expense (default) | income (paycheck/deposit)."},
            "due_day": {"type": "integer", "description": "Day of month 1-31."},
            "frequency": {"type": "string", "description": "weekly | monthly | yearly | custom_dates."},
            "interval_count": {"type": "integer", "description": "Every N periods (default 1)."},
            "anchor_date": {"type": "string", "description": "Optional YYYY-MM-DD anchor date."},
            "start_date": {"type": "string", "description": "Optional YYYY-MM-DD inclusive start date (no occurrences or matching before this date)."},
            "end_date": {"type": "string", "description": "Optional YYYY-MM-DD inclusive end date (no occurrences or matching after this date)."},
            "custom_dates": {"type": "array", "items": {"type": "string"}, "description": "List of YYYY-MM-DD dates when frequency='custom_dates'."},
            "custom_dates_repeat": {"type": "string", "description": "Optional repeat rule for custom_dates: none | yearly | monthly (monthly/yearly clamp past month-end to last day)."},
            "monthly_days": {"type": "array", "items": {"type": "integer"}, "description": "Optional list of day-of-month integers 1-31 for multi-occurrence monthly schedules (e.g. [1, 16] for 1st & 16th; days > month length snap to last day)."},
            "category_id": {"type": "integer"},
            "account_id": {"type": "integer"},
            "transfer_account_id": {"type": "integer", "description": "Optional target account ID if this recurring item is a transfer."},
            "match_merchant_regex": {"type": "string"},
            "min_amount": {"type": "number", "description": "Optional minimum magnitude bound for variable bills / multi-tier memberships."},
            "max_amount": {"type": "number", "description": "Optional maximum magnitude bound for variable bills / multi-tier memberships."},
            "exclude_merchant_contains": {"type": "string", "description": "Optional comma-separated terms that prevent matching."},
            "auto_mark_reviewed": {"type": "integer", "description": "0 or 1 — auto-mark matched transactions reviewed."},
            "is_autopay": {"type": "integer", "description": "0 or 1."},
            "is_subscription": {"type": "integer", "description": "0 = Bill, 1 = Subscription."},
            "exclude_from_budget": {"type": "integer", "description": "0 or 1."},
            "exclude_from_reports": {"type": "integer", "description": "0 or 1."},
            "include_transfer_in_budget": {"type": "integer", "description": "0 or 1."},
            "include_transfer_in_reports": {"type": "integer", "description": "0 or 1."},
            "is_active": {"type": "integer", "description": "0 or 1."},
            "apply_retroactive": {"type": "boolean", "description": "Link existing matching transactions immediately (default true)."},
        },
        required=["name", "expected_amount"],
    ),
    _tool(
        "update_recurring_bill",
        "Update any field on a recurring Bill, Subscription, or Recurring Income.",
        {
            "bill_id": {"type": "integer"},
            "name": {"type": "string"},
            "expected_amount": {"type": "number"},
            "flow_type": {"type": "string", "description": "expense | income."},
            "due_day": {"type": "integer"},
            "frequency": {"type": "string"},
            "interval_count": {"type": "integer"},
            "anchor_date": {"type": "string"},
            "start_date": {"type": "string", "description": "Optional YYYY-MM-DD inclusive start date."},
            "clear_start_date": {"type": "boolean"},
            "end_date": {"type": "string", "description": "Optional YYYY-MM-DD inclusive end date."},
            "clear_end_date": {"type": "boolean"},
            "custom_dates": {"type": "array", "items": {"type": "string"}},
            "custom_dates_repeat": {"type": "string", "description": "none | yearly | monthly."},
            "monthly_days": {"type": "array", "items": {"type": "integer"}, "description": "List of day-of-month integers 1-31 (e.g. [1, 16])."},
            "category_id": {"type": "integer"},
            "clear_category": {"type": "boolean"},
            "account_id": {"type": "integer"},
            "clear_account": {"type": "boolean"},
            "transfer_account_id": {"type": "integer"},
            "clear_transfer_account": {"type": "boolean"},
            "match_merchant_regex": {"type": "string"},
            "min_amount": {"type": "number"},
            "max_amount": {"type": "number"},
            "clear_amount_bounds": {"type": "boolean"},
            "exclude_merchant_contains": {"type": "string"},
            "auto_mark_reviewed": {"type": "integer"},
            "is_autopay": {"type": "integer"},
            "is_subscription": {"type": "integer"},
            "exclude_from_budget": {"type": "integer"},
            "exclude_from_reports": {"type": "integer"},
            "include_transfer_in_budget": {"type": "integer"},
            "include_transfer_in_reports": {"type": "integer"},
            "is_active": {"type": "integer"},
        },
        required=["bill_id"],
        idempotent=True,
    ),
    _tool(
        "delete_recurring_bill",
        "Delete a recurring Bill, Subscription, or Recurring Income.",
        {"bill_id": {"type": "integer"}},
        required=["bill_id"],
        destructive=True,
    ),
    _tool(
        "skip_recurring_bill",
        "Skip or unskip a recurring Bill, Subscription, or Income for a single month (YYYY-MM) without affecting other months.",
        {
            "bill_id": {"type": "integer", "description": "Recurring item ID."},
            "month": {"type": "string", "description": "Target month YYYY-MM."},
            "skip": {"type": "boolean", "description": "true to skip for this month, false to unskip (default true)."},
        },
        required=["bill_id", "month"],
        idempotent=True,
    ),
    _tool(
        "dismiss_recurring_suggestion",
        "Dismiss an auto-detected recurring bill suggestion by its suggestion_key.",
        {"suggestion_key": {"type": "string", "description": "Key returned by get_recurring_suggestions."}},
        required=["suggestion_key"],
        idempotent=True,
    ),
    _tool(
        "sync_transfers",
        "Backfill Transfer - <Account> metadata on all already-linked transfer pairs across accounts.",
        {},
        idempotent=True,
    ),
    # --- RULES WRITE TOOLS ---
    _tool(
        "create_rule",
        "Create a transaction automation rule (optional apply_now: true to run immediately).",
        {
            "priority": {"type": "integer"},
            "match_type": {"type": "string", "description": "Match mode: contains | exact | regex (default regex for backward compatibility)."},
            "match_merchant_regex": {"type": "string", "description": "Merchant text or regex pattern to match (comma-separated terms in contains mode)."},
            "exclude_merchant_contains": {"type": "string", "description": "Optional comma-separated terms that must NOT appear in the merchant name."},
            "direction": {"type": "string", "description": "Optional direction filter: any | expense | income."},
            "match_account_id": {"type": "integer"},
            "min_amount": {"type": "number"},
            "max_amount": {"type": "number"},
            "set_merchant": {"type": "string"},
            "set_category_id": {"type": "integer"},
            "set_transfer_account_id": {"type": "integer", "description": "Optional target account ID to mark matched rows as Transfer - <Account>."},
            "set_is_bill": {"type": "integer"},
            "set_bill_id": {"type": "integer"},
            "set_is_transfer": {"type": "integer"},
            "set_is_hidden": {"type": "integer"},
            "set_exclude_from_budget": {"type": "integer"},
            "set_exclude_from_reports": {"type": "integer"},
            "set_is_reviewed": {"type": "integer"},
            "set_tags": {"type": "string"},
            "enabled": {"type": "integer"},
            "apply_now": {"type": "boolean"},
        },
    ),
    _tool(
        "update_rule",
        "Update an existing transaction automation rule (partial update — omitted fields are preserved).",
        {
            "rule_id": {"type": "integer"},
            "priority": {"type": "integer"},
            "match_type": {"type": "string", "description": "Match mode: contains | exact | regex."},
            "match_merchant_regex": {"type": "string"},
            "exclude_merchant_contains": {"type": "string", "description": "Optional comma-separated terms that must NOT appear in the merchant name."},
            "direction": {"type": "string", "description": "Optional direction filter: any | expense | income."},
            "match_account_id": {"type": "integer"},
            "min_amount": {"type": "number"},
            "max_amount": {"type": "number"},
            "set_merchant": {"type": "string"},
            "set_category_id": {"type": "integer"},
            "set_transfer_account_id": {"type": "integer"},
            "set_is_bill": {"type": "integer"},
            "set_bill_id": {"type": "integer"},
            "set_is_transfer": {"type": "integer"},
            "set_is_hidden": {"type": "integer"},
            "set_exclude_from_budget": {"type": "integer"},
            "set_exclude_from_reports": {"type": "integer"},
            "set_is_reviewed": {"type": "integer"},
            "set_tags": {"type": "string"},
            "enabled": {"type": "integer"},
            "apply_now": {"type": "boolean"},
        },
        required=["rule_id"],
        idempotent=True,
    ),
    _tool(
        "delete_rule",
        "Delete an automation rule.",
        {"rule_id": {"type": "integer"}},
        required=["rule_id"],
        destructive=True,
    ),
    _tool(
        "consolidate_bill_rules",
        "Merge redundant bill-linking rules into their Recurring bill definitions and delete the shadow rules.",
        {},
        idempotent=True,
    ),
    _tool(
        "apply_rules",
        "Apply all enabled automation rules to existing transactions.",
        {"only_uncategorized": {"type": "boolean", "description": "Only apply to uncategorized transactions (default false)."}},
        idempotent=True,
    ),
    # --- ACCOUNTS & BALANCES WRITE TOOLS ---
    _tool(
        "create_account",
        "Create a manual account.",
        {
            "name": {"type": "string"},
            "account_type": {"type": "string", "description": "checking | savings | credit | investment | loan | asset."},
            "tracking_mode": {"type": "string", "description": "transactions | balance_only."},
            "sync_cadence": {"type": "string", "description": "manual | weekly | monthly | daily."},
            "sync_day": {"type": "integer"},
            "sync_start_date": {"type": "string"},
            "owner": {"type": "string"},
            "mask": {"type": "string"},
            "institution_name": {"type": "string"},
            "initial_balance": {"type": "number"},
            "zillow_zpid": {"type": "string"},
        },
        required=["name"],
    ),
    _tool(
        "update_account",
        "Update any field on an account (name, type, tracking_mode, sync_cadence, sync_day, owner, is_hidden, sort_order, institution_name, zillow_zpid).",
        {
            "account_id": {"type": "integer"},
            "name": {"type": "string"},
            "mask": {"type": "string"},
            "account_type": {"type": "string"},
            "tracking_mode": {"type": "string"},
            "sync_cadence": {"type": "string"},
            "sync_day": {"type": "integer"},
            "sync_start_date": {"type": "string"},
            "owner": {"type": "string"},
            "is_hidden": {"type": "integer"},
            "sort_order": {"type": "integer"},
            "institution_name": {"type": "string"},
            "zillow_zpid": {"type": "string"},
        },
        required=["account_id"],
        idempotent=True,
    ),
    _tool(
        "close_account",
        "Close an account (zeroes balance cleanly, pauses sync, removes from Emergency Guide, retains transaction history).",
        {
            "account_id": {"type": "integer"},
            "closed_at": {"type": "string", "description": "Optional YYYY-MM-DD close date (defaults to today)."},
        },
        required=["account_id"],
        destructive=True,
    ),
    _tool(
        "reopen_account",
        "Reopen a previously closed account and restore its prior balance and sync cadence.",
        {"account_id": {"type": "integer"}},
        required=["account_id"],
        idempotent=True,
    ),
    _tool(
        "reorder_accounts",
        "Set the custom display order of accounts on the Home overview screen.",
        {"ordered_ids": {"type": "array", "items": {"type": "integer"}}},
        required=["ordered_ids"],
        idempotent=True,
    ),
    _tool(
        "save_account_group_order",
        "Set the display order of account type groups on the Home overview screen.",
        {"group_order": {"type": "array", "items": {"type": "string"}}},
        required=["group_order"],
        idempotent=True,
    ),
    _tool(
        "log_balance_snapshot",
        "Record one or more balance snapshots for accounts on a specific date.",
        {
            "balance_date": {"type": "string", "description": "Optional YYYY-MM-DD date (defaults to today)."},
            "entries": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "account_id": {"type": "integer"},
                        "current_balance": {"type": "number"},
                        "available_balance": {"type": "number"},
                        "credit_limit": {"type": "number"},
                    },
                    "required": ["account_id", "current_balance"],
                },
            },
        },
        required=["entries"],
        idempotent=True,
    ),
]

READ_ONLY_TOOLS = {t["name"] for t in MCP_TOOLS if t["annotations"].get("readOnlyHint")}


def handle_mcp_rpc(
    db_factory: Callable[[], Any],
    rpc_body: Dict[str, Any],
    *,
    dispatcher: Callable[[str, Dict[str, Any]], Any],
    app_version: str,
    client_name: str = "MCP Client",
) -> Tuple[int, Optional[Dict[str, Any]]]:
    """
    Processes a single JSON-RPC 2.0 MCP message.
    Returns `(http_status_code, response_json_or_None)`.
    """
    if not isinstance(rpc_body, dict) or rpc_body.get("jsonrpc") != "2.0":
        return 400, {
            "jsonrpc": "2.0",
            "id": rpc_body.get("id") if isinstance(rpc_body, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
        }

    req_id = rpc_body.get("id")
    method = rpc_body.get("method") or ""
    params = rpc_body.get("params") or {}

    # Notifications have no `id` and expect 202 Accepted with empty body
    if method.startswith("notifications/"):
        return 202, None

    if method == "initialize":
        client_proto = params.get("protocolVersion") or MCP_PROTOCOL_VERSION
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto if client_proto in ("2025-03-26", "2024-11-05") else MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "Sol Household Finance", "version": app_version},
                "instructions": (
                    "Sol Household Finance MCP server. Use list_categories, list_accounts, and list_recurring_bills "
                    "to look up IDs before creating or updating transactions, budgets, rules, or recurring items. "
                    "Expenses are negative numbers (e.g. -42.50); income/deposits are positive numbers."
                ),
            },
        }

    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        with db_factory() as conn:
            allow_writes = _get_setting(conn, "mcp_allow_writes") != "0"
        visible_tools = MCP_TOOLS if allow_writes else [t for t in MCP_TOOLS if t["name"] in READ_ONLY_TOOLS]
        return 200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": visible_tools}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool arguments must be a JSON object."},
            }

        known_names = {t["name"] for t in MCP_TOOLS}
        if tool_name not in known_names:
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
            }

        with db_factory() as conn:
            allow_writes = _get_setting(conn, "mcp_allow_writes") != "0"
            if not allow_writes and tool_name not in READ_ONLY_TOOLS:
                _append_audit_log(conn, tool_name, "blocked", "Read-only mode active", client_name=client_name)
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [
                            {
                                "type": "text",
                                "text": "Sol MCP is currently in Read-Only mode. Enable Full Read & Write in Sol Settings -> AI & MCP to make changes.",
                            }
                        ],
                    },
                }

        try:
            data = dispatcher(tool_name, args)
            summary = f"keys={','.join(list(args.keys())[:4])}" if args else "ok"
            with db_factory() as conn:
                _append_audit_log(conn, tool_name, "ok", summary, client_name=client_name)
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(data, ensure_ascii=False, default=str),
                        }
                    ],
                    "structuredContent": data if isinstance(data, dict) else {"result": data},
                },
            }
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            with db_factory() as conn:
                _append_audit_log(conn, tool_name, "error", str(detail), client_name=client_name)
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"Error running {tool_name}: {detail}"}],
                },
            }

    return 200, {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
