"""SQLite-opslag en versleuteling van inloggegevens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import threading
from pathlib import Path

from cryptography.fernet import Fernet

DATA = Path(os.environ.get("DATA_DIR", "/data"))
DATA.mkdir(parents=True, exist_ok=True)


def _load_key() -> bytes:
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return base64.urlsafe_b64encode(hashlib.sha256(env.encode()).digest())
    f = DATA / "secret.key"
    if not f.exists():
        f.write_bytes(Fernet.generate_key())
        f.chmod(0o600)
    return f.read_bytes().strip()


_KEY = _load_key()
_fernet = Fernet(_KEY)
SESSION_SECRET = hashlib.sha256(b"session:" + _KEY).hexdigest()


def enc(value: str) -> str:
    return _fernet.encrypt(value.encode()).decode() if value else ""


def dec(value: str) -> str:
    return _fernet.decrypt(value.encode()).decode() if value else ""


_db = sqlite3.connect(DATA / "beheer.db", check_same_thread=False)
_db.row_factory = sqlite3.Row
_lock = threading.RLock()

with _lock:
    _db.executescript(
        """
        CREATE TABLE IF NOT EXISTS servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            host TEXT NOT NULL,
            port INTEGER NOT NULL,
            os TEXT NOT NULL,
            username TEXT NOT NULL,
            auth TEXT NOT NULL DEFAULT 'password',
            password TEXT NOT NULL DEFAULT '',
            private_key TEXT NOT NULL DEFAULT '',
            winrm_ssl INTEGER NOT NULL DEFAULT 0,
            winrm_verify INTEGER NOT NULL DEFAULT 0,
            hostkey TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            log TEXT NOT NULL DEFAULT '',
            started REAL NOT NULL,
            finished REAL
        );
        CREATE INDEX IF NOT EXISTS jobs_server ON jobs(server_id, id);
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            pwhash TEXT NOT NULL
        );
        """
    )
    _db.commit()


def q(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in _db.execute(sql, args).fetchall()]


def x(sql: str, args=()) -> int:
    with _lock:
        cur = _db.execute(sql, args)
        _db.commit()
        return cur.lastrowid


# Migraties voor databases van een eerdere versie.
x("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
_cols = {r["name"] for r in q("PRAGMA table_info(servers)")}
if "vm_name" not in _cols:
    x("ALTER TABLE servers ADD COLUMN vm_name TEXT NOT NULL DEFAULT ''")
if "last_update" not in _cols:
    x("ALTER TABLE servers ADD COLUMN last_update REAL")
if "snapshot" not in _cols:
    x("ALTER TABLE servers ADD COLUMN snapshot INTEGER NOT NULL DEFAULT 1")


def get_vmware() -> dict | None:
    rows = q("SELECT value FROM settings WHERE key='vmware'")
    return json.loads(dec(rows[0]["value"])) if rows else None


def set_vmware(cfg: dict | None) -> None:
    if cfg is None:
        x("DELETE FROM settings WHERE key='vmware'")
    else:
        x("INSERT OR REPLACE INTO settings (key, value) VALUES ('vmware', ?)", (enc(json.dumps(cfg)),))


_PBKDF2_ROUNDS = 600_000


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ROUNDS)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt_hex, _, _ = stored.partition("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt_hex)), stored)


def has_user() -> bool:
    return bool(q("SELECT 1 FROM users LIMIT 1"))


def create_first_user(username: str, password: str) -> bool:
    """Maakt het beheeraccount aan; lukt alleen als er nog geen account bestaat."""
    with _lock:
        if has_user():
            return False
        x("INSERT INTO users (username, pwhash) VALUES (?,?)", (username, hash_password(password)))
        return True


def check_login(username: str, password: str) -> bool:
    rows = q("SELECT pwhash FROM users WHERE username=?", (username,))
    if not rows:
        hash_password(password)  # zelfde rekentijd, zodat bestaande namen niet te raden zijn
        return False
    return verify_password(password, rows[0]["pwhash"])


def set_password(username: str, password: str) -> None:
    x("UPDATE users SET pwhash=? WHERE username=?", (hash_password(password), username))


def server(server_id: int) -> dict | None:
    """Eén server, met ontsleutelde geheimen. Alleen voor intern gebruik."""
    rows = q("SELECT * FROM servers WHERE id=?", (server_id,))
    if not rows:
        return None
    s = rows[0]
    s["password"] = dec(s["password"])
    s["private_key"] = dec(s["private_key"])
    s["status"] = json.loads(s["status"] or "{}")
    return s


def set_status(server_id: int, status: dict) -> None:
    x("UPDATE servers SET status=? WHERE id=?", (json.dumps(status), server_id))
