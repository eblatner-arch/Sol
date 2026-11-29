import base64
import hashlib
import os
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings


def _normalize_fernet_key(raw_key: str) -> bytes:
    cleaned = raw_key.strip().encode("utf-8")
    try:
        Fernet(cleaned)
        return cleaned
    except Exception:
        digest = hashlib.sha256(cleaned).digest()
        return base64.urlsafe_b64encode(digest)


def _get_fernet(secret_key_path: Optional[str] = None) -> Fernet:
    env_key = os.environ.get("APP_SECRET_KEY", "").strip()
    if env_key:
        return Fernet(_normalize_fernet_key(env_key))

    key_path = Path(secret_key_path or get_settings().secret_key_path)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.is_file():
        stored = key_path.read_text(encoding="utf-8").strip()
        if stored:
            return Fernet(_normalize_fernet_key(stored))

    generated = Fernet.generate_key()
    key_path.write_bytes(generated)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return Fernet(generated)


def encrypt_secret(plaintext: Optional[str], secret_key_path: Optional[str] = None) -> Optional[str]:
    if not plaintext:
        return None
    f = _get_fernet(secret_key_path)
    return f.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: Optional[str], secret_key_path: Optional[str] = None) -> Optional[str]:
    if not ciphertext:
        return None
    f = _get_fernet(secret_key_path)
    try:
        return f.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Unable to decrypt stored credentials — check APP_SECRET_KEY / .secret_key") from exc
