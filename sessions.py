"""Sessiyalar, hesab kilidi, yeni cihaz bildirişi və fəaliyyət jurnalı."""
import re
import secrets
from datetime import datetime, timezone

import db
import mailer

LOCK_AFTER = 5          # ardıcıl uğursuz cəhd
LOCK_MIN = 15           # kilid müddəti (dəqiqə)
FAIL_WINDOW_MIN = 30    # bu müddət keçəndə sayğac sıfırlanır
SESSION_TTL_DAYS = 7
LOCK_MSG = "Çox cəhd edildi. 15 dəqiqə sonra yenidən yoxlayın"


def ua_label(ua: str) -> str:
    ua = ua or ""
    br = next((n for p, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if p in ua), "Brauzer")
    os_ = next((n for p, n in (("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Mac OS X", "macOS"), ("Linux", "Linux")) if p in ua), "naməlum sistem")
    return f"{br} / {os_}"


def log(c, event: str, user=None, username: str | None = None, detail: str = "", ip: str = "", ua: str = "") -> None:
    c.execute(
        "INSERT INTO activity(user_id, username, event, detail, ip, device) VALUES(?,?,?,?,?,?)",
        (user["id"] if user else None, (user["username"] if user else username or "")[:100], event, (detail or "")[:300], (ip or "")[:64], ua_label(ua) if ua else ""),
    )


# ---------------------------------------------------------------- sessiyalar
def create(c, uid: int, ip: str, ua: str) -> str:
    sid = secrets.token_urlsafe(16)
    c.execute(
        "INSERT INTO sessions(id, user_id, ip, user_agent, expires_at) VALUES(?,?,?,?, datetime('now', ?))",
        (sid, uid, ip[:64], ua[:300], f"+{SESSION_TTL_DAYS} days"),
    )
    return sid


def valid(c, sid: str, uid: int) -> bool:
    r = c.execute(
        "SELECT (last_seen < datetime('now','-5 minutes')) AS stale FROM sessions "
        "WHERE id=? AND user_id=? AND revoked_at IS NULL AND expires_at > datetime('now')", (sid, uid),
    ).fetchone()
    if not r:
        return False
    if r["stale"]:  # hər sorğuda yazmayaq
        c.execute("UPDATE sessions SET last_seen=CURRENT_TIMESTAMP WHERE id=?", (sid,))
    return True


def list_for(c, uid: int, current: str = "") -> list[dict]:
    rows = c.execute(
        "SELECT id, ip, user_agent, created_at, last_seen FROM sessions WHERE user_id=? AND revoked_at IS NULL AND expires_at > datetime('now') ORDER BY last_seen DESC",
        (uid,),
    ).fetchall()
    return [{"id": r["id"], "ip": r["ip"], "device": ua_label(r["user_agent"]), "created_at": r["created_at"], "last_seen": r["last_seen"], "current": r["id"] == current} for r in rows]


def revoke(c, uid: int, sid: str | None = None, keep: str | None = None) -> int:
    q, a = "UPDATE sessions SET revoked_at=CURRENT_TIMESTAMP WHERE user_id=? AND revoked_at IS NULL", [uid]
    if sid:
        q += " AND id=?"
        a.append(sid)
    if keep:
        q += " AND id<>?"
        a.append(keep)
    return c.execute(q, a).rowcount


def purge(c) -> None:
    c.execute("DELETE FROM sessions WHERE expires_at < datetime('now','-30 days') OR revoked_at < datetime('now','-30 days')")
    c.execute("DELETE FROM activity WHERE created_at < datetime('now','-365 days')")


# ---------------------------------------------------------------- kilid
def is_locked(c, uid: int) -> bool:
    r = c.execute("SELECT (locked_until IS NOT NULL AND locked_until > datetime('now')) AS l FROM users WHERE id=?", (uid,)).fetchone()
    return bool(r and r["l"])


def register_failure(c, uid: int) -> bool:
    """Uğursuz cəhdi sayır. Hesab indi kilidləndisə True."""
    c.execute(
        "UPDATE users SET failed_count = CASE WHEN last_fail_at IS NULL OR last_fail_at < datetime('now', ?) THEN 1 ELSE failed_count+1 END, "
        "last_fail_at=CURRENT_TIMESTAMP WHERE id=?", (f"-{FAIL_WINDOW_MIN} minutes", uid),
    )
    n = c.execute("SELECT failed_count FROM users WHERE id=?", (uid,)).fetchone()["failed_count"]
    if n >= LOCK_AFTER:
        c.execute("UPDATE users SET locked_until=datetime('now', ?), failed_count=0 WHERE id=?", (f"+{LOCK_MIN} minutes", uid))
        return True
    return False


def reset_failures(c, uid: int) -> None:
    c.execute("UPDATE users SET failed_count=0, locked_until=NULL, last_fail_at=NULL WHERE id=?", (uid,))


# ---------------------------------------------------------------- yeni cihaz
def check_device(c, uid: int, token: str):
    """(yeni_cihazdır_və_bildiriş_lazımdır, cihaz_tokeni). İlk giriş bildiriş yaratmır."""
    token = token if re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token or "") else secrets.token_urlsafe(24)
    h = __import__("hashlib").sha256(token.encode()).hexdigest()
    known = c.execute("SELECT 1 FROM known_devices WHERE user_id=? AND dev_hash=?", (uid, h)).fetchone()
    if known:
        c.execute("UPDATE known_devices SET last_seen=CURRENT_TIMESTAMP WHERE user_id=? AND dev_hash=?", (uid, h))
        return False, token
    had_any = c.execute("SELECT 1 FROM known_devices WHERE user_id=? LIMIT 1", (uid,)).fetchone() is not None
    c.execute("INSERT INTO known_devices(user_id, dev_hash) VALUES(?,?)", (uid, h))
    return had_any, token


def ip_seen(c, uid: int, ip: str) -> bool:
    """Eyni IP-dən son 30 gündə giriş olubsa, cookie silinsə də yeni cihaz bildirişi göndərilmir."""
    return bool(ip) and c.execute("SELECT 1 FROM sessions WHERE user_id=? AND ip=? AND created_at > datetime('now','-30 days') LIMIT 1", (uid, ip)).fetchone() is not None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def notify_new_device(u, ip: str, ua: str) -> None:
    if u["email"] and u["email_verified"] and mailer.configured():
        mailer.send_system("new_device", u["email"], {"name": u["display_name"] or u["username"], "ip": ip or "?", "device": ua_label(ua), "when": _now()})


def admin_emails(c) -> list[tuple[str, str]]:
    rows = c.execute("SELECT username, display_name, email FROM users WHERE role='admin' AND active=1 AND email_verified=1 AND email IS NOT NULL AND email<>''").fetchall()
    return [(r["display_name"] or r["username"], r["email"]) for r in rows]


def alert_lockout(admins, u, ip: str) -> None:
    if not mailer.configured():
        return
    for name, to in admins:
        mailer.send_system("lockout_alert", to, {"name": name, "username": u["username"], "ip": ip or "?", "minutes": str(LOCK_MIN), "when": _now()})
