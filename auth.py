"""Giriş təhlükəsizliyi: parol hash-i, imzalı sessiya tokeni, SECRET_KEY, rate limit."""
import base64
import hashlib
import hmac
import os
import secrets
import time

_PLACEHOLDERS = {"", "change-me", "bura-uzun-təsadüfi-mətn-yaz", "bura-uzun-tesadufi-metn-yaz"}


def load_secret(db_path: str) -> str:
    """SECRET_KEY .env-də varsa onu götürür. Yoxdursa bir dəfə yaradıb bazanın yanında saxlayır."""
    env = os.getenv("SECRET_KEY", "").strip()
    if env not in _PLACEHOLDERS:
        return env
    path = os.path.join(os.path.dirname(os.path.abspath(db_path)), ".secret_key")
    try:
        with open(path, encoding="utf-8") as f:
            val = f.read().strip()
            if val:
                return val
    except FileNotFoundError:
        pass
    val = secrets.token_hex(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(val)
    return val


# ---------------------------------------------------------------- parol
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, h_hex = stored.split("$")
        h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), h_hex)
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- sessiya tokeni
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(secret: str, user_id: int, password_hash: str, ttl: int = 7 * 24 * 3600, sid: str = "") -> str:
    # parol dəyişəndə köhnə sessiyalar etibarsız olsun deyə hash-in bir hissəsi də imzaya girir
    pwv = hashlib.sha256(password_hash.encode()).hexdigest()[:10]
    payload = f"{user_id}:{int(time.time()) + ttl}:{pwv}:{sid}".encode()
    sig = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    return f"{_b64(payload)}.{_b64(sig)}"


def parse_token_full(secret: str, token: str):
    """(user_id, pwv, sid) qaytarır, etibarsızdırsa None."""
    try:
        p64, s64 = token.split(".")
        payload, sig = _unb64(p64), _unb64(s64)
        good = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, good):
            return None
        parts = payload.decode().split(":")
        uid, exp, pwv = parts[0], parts[1], parts[2]
        sid = parts[3] if len(parts) > 3 else ""
        if int(exp) < time.time():
            return None
        return int(uid), pwv, sid
    except Exception:  # noqa: BLE001
        return None


def parse_token(secret: str, token: str):
    """(user_id, pwv) qaytarır, etibarsızdırsa None."""
    p = parse_token_full(secret, token)
    return (p[0], p[1]) if p else None


def pw_version(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()[:10]


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """SQLite əsaslı sürüşən pəncərə; restart və eyni DB-ni paylaşan worker-lər arasında qalır."""

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path

    def _path(self):
        if self.db_path:
            return self.db_path
        # db.DB_PATH test/deployment konfiqurasiyası runtime-da dəyişə bilər.
        try:
            import db
            return db.DB_PATH
        except Exception:
            return os.getenv("DB_PATH", "ats.db")

    @staticmethod
    def _key(key: str) -> str:
        # IP/email kimi identifikatorları açıq formada rate-limit cədvəlində saxlamırıq.
        return hashlib.sha256(str(key).encode("utf-8")).hexdigest()

    from contextlib import contextmanager as _contextmanager

    @_contextmanager
    def _connection(self):
        import db
        if db.using_postgres():
            with db.conn() as c:
                yield c
            return
        import sqlite3
        c = sqlite3.connect(self._path(), timeout=30)
        try:
            c.execute("PRAGMA busy_timeout=30000")
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def hit(self, key: str, limit: int, window: int) -> bool:
        now = time.time()
        kh = self._key(key)
        import db
        with self._connection() as c:
            if not db.using_postgres():
                c.execute("BEGIN IMMEDIATE")
            else:
                c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (kh,))
            c.execute("DELETE FROM rate_limit_hits WHERE hit_at <= ?", (now - max(window, 86400),))
            count = c.execute("SELECT COUNT(*) FROM rate_limit_hits WHERE key_hash=? AND hit_at > ?", (kh, now-window)).fetchone()[0]
            if count >= limit:
                return False
            c.execute("INSERT INTO rate_limit_hits(key_hash, hit_at) VALUES(?,?)", (kh, now))
            return True

    def refund(self, key: str):
        kh = self._key(key)
        with self._connection() as c:
            c.execute("DELETE FROM rate_limit_hits WHERE id=(SELECT id FROM rate_limit_hits WHERE key_hash=? ORDER BY hit_at DESC, id DESC LIMIT 1)", (kh,))

    def reset(self, key: str):
        with self._connection() as c:
            c.execute("DELETE FROM rate_limit_hits WHERE key_hash=?", (self._key(key),))

    def clear(self):
        """Test/maintenance üçün bütün rate-limit qeydlərini təmizlə."""
        with self._connection() as c:
            c.execute("DELETE FROM rate_limit_hits")

