"""Hesab təhlükəsizliyi: parol qaydası, parol dəyişmə və sıfırlama.

Qaydalar:
- Sıfırlama linki 1 saat etibarlıdır, bir dəfə işləyir, bazada yalnız hash saxlanır.
"""
import hashlib
import hmac
import os
import re
import secrets

import auth
import db
import mailer
import sessions

RESET_TTL_MIN = 60
_COMMON = {
    "password", "password1", "password123", "12345678", "123456789", "1234567890", "qwerty123", "qwertyuiop",
    "iloveyou", "admin123", "admin1234", "letmein123", "welcome1", "welcome123", "11111111", "00000000",
    "parol123", "parol1234", "azerbaijan", "baku1234",
}


def _h(s: str) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()


def weak_password(pw: str) -> str | None:
    """Zəifdirsə səbəbi (AZ), yaxşıdırsa None."""
    if len(pw or "") < 8:
        return "Parol ən azı 8 simvol olmalıdır"
    if len(pw) > 200:
        return "Parol çox uzundur"
    if pw.lower() in _COMMON:
        return "Bu parol çox yayılmışdır, başqasını seçin"
    if pw.isdigit():
        return "Parol yalnız rəqəmlərdən ibarət olmasın"
    if len(set(pw)) < 4:
        return "Parol çox sadədir"
    return None


# ---------------------------------------------------------------- parol dəyişmə / sıfırlama
def change_password(c, uid: int, current: str, new: str) -> str | None:
    """Uğurlu olsa None, xəta olsa mesaj."""
    u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if not u or not auth.verify_password(current or "", u["password_hash"]):
        return "Cari parol yanlışdır"
    weak = weak_password(new)
    if weak:
        return weak
    if auth.verify_password(new, u["password_hash"]):
        return "Yeni parol köhnədən fərqli olmalıdır"
    c.execute("UPDATE users SET password_hash=? WHERE id=?", (auth.hash_password(new), uid))
    return None


def _find_for_reset(c, identifier: str):
    ident = (identifier or "").strip().lower()
    if not ident or len(ident) > 200:
        return None
    return c.execute(
        "SELECT * FROM users WHERE active=1 AND email IS NOT NULL AND email<>'' "
        "AND (lower(username)=? OR lower(email)=?) ORDER BY id LIMIT 1",
        (ident, ident),
    ).fetchone()


def request_reset(identifier: str) -> str:
    """Həmişə eyni cavab verilsin deyə nəticə yalnız daxili üçündür: 'sent' | 'skipped' | 'none' | 'failed'."""
    if not (mailer.configured() and mailer.base_url()):
        return "skipped"
    with db.conn() as c:
        u = _find_for_reset(c, identifier)
        if not u or not mailer.valid_email(u["email"]):
            return "none"
        c.execute("UPDATE password_resets SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND used_at IS NULL", (u["id"],))
        token = secrets.token_urlsafe(32)
        c.execute(
            "INSERT INTO password_resets(user_id, token_hash, expires_at) VALUES(?,?, datetime('now', ?))",
            (u["id"], _h(token), f"+{RESET_TTL_MIN} minutes"),
        )
    link = f"{mailer.base_url()}/reset.html?token={token}"
    res = mailer.send_system("password_reset", u["email"], {"name": u["display_name"] or u["username"], "link": link})
    return "sent" if res == "sent" else "failed"


def reset_info(token: str) -> dict | None:
    """Səhifə açılanda: token etibarlıdırmı."""
    if not token or len(token) > 200:
        return None
    with db.conn() as c:
        r = c.execute(
            "SELECT p.user_id FROM password_resets p JOIN users u ON u.id=p.user_id "
            "WHERE p.token_hash=? AND p.used_at IS NULL AND p.expires_at > datetime('now') AND u.active=1",
            (_h(token),),
        ).fetchone()
    return {"ok": True} if r else None


def reset_password(token: str, new_password: str, ip: str = "") -> str | None:
    """Uğurlu olsa None, xəta olsa mesaj. Parol zəifdirsə token yanmır."""
    if not token or len(token) > 200:
        return "Link etibarsızdır və ya vaxtı keçib"
    with db.conn() as c:
        r = c.execute(
            "SELECT * FROM password_resets WHERE token_hash=? AND used_at IS NULL AND expires_at > datetime('now')",
            (_h(token),),
        ).fetchone()
        if not r:
            return "Link etibarsızdır və ya vaxtı keçib"
        u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (r["user_id"],)).fetchone()
        if not u:
            return "Link etibarsızdır və ya vaxtı keçib"
        weak = weak_password(new_password)
        if weak:
            return weak
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (auth.hash_password(new_password), u["id"]))
        c.execute("UPDATE password_resets SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND used_at IS NULL", (u["id"],))
        sessions.revoke(c, u["id"])
        sessions.reset_failures(c, u["id"])
        sessions.log(c, "password_reset", u, detail="parol sıfırlama linki ilə", ip=ip)
    return None


def purge_resets(c) -> None:
    c.execute("DELETE FROM password_resets WHERE created_at < datetime('now', '-7 days')")


# ---------------------------------------------------------------- email təsdiqli əməliyyatlar
USERNAME_RE = re.compile(r"[a-z0-9._-]{2,15}")
ACTION_TTL_MIN = {"activate": 48 * 60, "register": 48 * 60, "change_password": 60, "change_username": 60, "change_email": 60}
ACTION_AZ = {"change_password": "parol dəyişikliyi", "change_username": "istifadəçi adı dəyişikliyi", "change_email": "email dəyişikliyi"}
ACTION_EN = {"change_password": "change your password", "change_username": "change your username", "change_email": "change your email"}


def mail_ready() -> bool:
    return mailer.configured() and bool(mailer.base_url())


def new_action(c, uid: int, kind: str, payload: str = "") -> str:
    """Eyni növlü köhnə linkləri söndürüb yenisini yaradır. Bazada yalnız token hash-i saxlanır."""
    c.execute("UPDATE email_actions SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND kind=? AND used_at IS NULL", (uid, kind))
    token = secrets.token_urlsafe(32)
    c.execute(
        "INSERT INTO email_actions(user_id, kind, token_hash, payload, expires_at) VALUES(?,?,?,?, datetime('now', ?))",
        (uid, kind, _h(token), payload, f"+{ACTION_TTL_MIN[kind]} minutes"),
    )
    return token


def get_action(c, token: str, kinds):
    if not token or len(token) > 200:
        return None
    r = c.execute(
        "SELECT * FROM email_actions WHERE token_hash=? AND used_at IS NULL AND expires_at > datetime('now')", (_h(token),)
    ).fetchone()
    return r if r and r["kind"] in kinds else None


def send_activation(c, u) -> str:
    """Hesab təsdiqi məktubu. Qaytarır: link (SMTP yoxdursa admin əllə göndərə bilsin)."""
    token = new_action(c, u["id"], "activate")
    link = f"{mailer.base_url() or ''}/verify.html?token={token}"
    return link


def mail_activation(u, link: str) -> str:
    if not mail_ready():
        return "skipped"
    return mailer.send_system("verify_account", u["email"], {"name": u["display_name"] or u["username"], "username": u["username"], "link": link})


def request_change(c, u, kind: str, payload: str) -> str:
    """Tokeni yaradır (tranzaksiya daxilində). Məktubu `send_change_mail` ilə tranzaksiyadan SONRA göndərin: SQLite kilidlənməsin."""
    return new_action(c, u["id"], kind, payload)


def send_change_mail(u, kind: str, token: str, to_email: str) -> str:
    link = f"{mailer.base_url()}/confirm.html?token={token}"
    return mailer.send_system("confirm_action", to_email, {"name": u["display_name"] or u["username"], "action_az": ACTION_AZ[kind], "action_en": ACTION_EN[kind], "link": link})


def email_taken(c, email: str, exclude_uid: int | None = None) -> bool:
    q, a = "SELECT 1 FROM users WHERE lower(email)=?", [email.strip().lower()]
    if exclude_uid is not None:
        q += " AND id<>?"
        a.append(exclude_uid)
    return c.execute(q, a).fetchone() is not None


def activate(token: str, password: str, ip: str = "") -> str | None:
    """Təsdiq linki: istifadəçi öz parolunu təyin edir, hesab təsdiqlənir. Müvəqqəti (admin) parol ləğv olunur."""
    with db.conn() as c:
        a = get_action(c, token, ("activate",))
        if not a:
            return "Link etibarsızdır və ya vaxtı keçib"
        weak = weak_password(password)
        if weak:
            return weak
        c.execute("UPDATE users SET password_hash=?, email_verified=1 WHERE id=? AND active=1", (auth.hash_password(password), a["user_id"]))
        sessions.revoke(c, a["user_id"])
        sessions.log(c, "account_verified", c.execute("SELECT id, username FROM users WHERE id=?", (a["user_id"],)).fetchone(), detail="email təsdiqləndi, parol təyin olundu", ip=ip)
        c.execute("UPDATE email_actions SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND kind='activate' AND used_at IS NULL", (a["user_id"],))
    return None


def apply_change(token: str, ip: str = "") -> tuple[str | None, str]:
    """Təsdiq linki ilə parol/istifadəçi adı/email dəyişikliyini icra edir. Qaytarır: (xəta, növ)."""
    with db.conn() as c:
        a = get_action(c, token, ("change_password", "change_username", "change_email"))
        if not a:
            return "Link etibarsızdır və ya vaxtı keçib", ""
        u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (a["user_id"],)).fetchone()
        if not u:
            return "Link etibarsızdır və ya vaxtı keçib", ""
        kind, val, old_email = a["kind"], a["payload"] or "", u["email"]
        if kind == "change_password":
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (val, u["id"]))
        elif kind == "change_username":
            if c.execute("SELECT 1 FROM users WHERE lower(username)=? AND id<>?", (val, u["id"])).fetchone():
                return "Bu istifadəçi adı artıq tutulub", kind
            c.execute("UPDATE users SET username=? WHERE id=?", (val, u["id"]))
        else:
            if email_taken(c, val, u["id"]):
                return "Bu email başqa hesabda istifadə olunur", kind
            c.execute("UPDATE users SET email=?, email_verified=1 WHERE id=?", (val, u["id"]))
        c.execute("UPDATE email_actions SET used_at=CURRENT_TIMESTAMP WHERE id=?", (a["id"],))
        if kind == "change_password":
            sessions.revoke(c, u["id"])
        sessions.log(c, {"change_password": "password_changed", "change_username": "username_changed", "change_email": "email_changed"}[kind], u,
                     detail=val if kind != "change_password" else "", ip=ip)
    # köhnə ünvana xəbərdarlıq (email dəyişəndə)
    if mail_ready():
        notice = {
            "change_email": (old_email, f"email {val} ilə əvəz olundu", f"email changed to {val}"),
            "change_password": (old_email, "parolunuz dəyişdirildi", "your password was changed"),
            "change_username": (old_email, f"istifadəçi adınız \"{val}\" oldu", f"your username changed to \"{val}\""),
        }[kind]
        if notice[0]:
            mailer.send_system("account_changed", notice[0], {"name": u["display_name"] or u["username"], "action_az": notice[1], "action_en": notice[2]})
    return None, kind


def purge_actions(c) -> None:
    c.execute("DELETE FROM email_actions WHERE created_at < datetime('now', '-7 days')")


# ---------------------------------------------------------------- açıq qeydiyyat (admin təsdiqi ilə)
# Axın: ad/istifadəçi adı/email yazılır -> emailə link -> istifadəçi linkdə ÖZ parolunu təyin edir (emailin sahibi olduğunu sübut edir,
# başqasının emailini yazan adam parolu bilmir) -> admin "İstifadəçilər"dən rolu seçib təsdiqləyir. Təsdiqə qədər giriş yoxdur.
def registration_code() -> str:
    return os.getenv("REGISTRATION_CODE", "").strip()


def registration_open() -> bool:
    """Açıq qeydiyyat: OPEN_REGISTRATION=1, SMTP hazır və admin qeydiyyat kodu (ən azı 8 simvol) təyin edib."""
    return os.getenv("OPEN_REGISTRATION", "0").strip() == "1" and mail_ready() and len(registration_code()) >= 8


def registration_code_ok(code: str) -> bool:
    real = registration_code()
    return bool(real) and hmac.compare_digest(str(code or "").strip().encode(), real.encode())


def start_registration(c, username: str, display_name: str, email: str, password: str):
    """Qaytarır: (xəta, istifadəçi sətri, token). Email artıq varsa: təsdiqlənməmiş sorğu üçün link təkrar göndərilir, qalanlar üçün heç nə
    (cavab hər halda eynidir, email qeydiyyatda olub-olmamasını bildirmirik)."""
    if c.execute("SELECT 1 FROM users WHERE lower(username)=?", (username,)).fetchone():
        return "Bu istifadəçi adı tutulub", None, None
    existing = c.execute("SELECT * FROM users WHERE lower(email)=?", (email.lower(),)).fetchone()
    if existing:
        if existing["approval"] == "pending" and not existing["email_verified"]:
            return None, existing, new_action(c, existing["id"], "register")
        return None, None, None
    weak = weak_password(password)
    if weak:
        return weak, None, None
    cur = c.execute(
        "INSERT INTO users(username, display_name, password_hash, role, active, email, email_verified, approval, pw_set) VALUES(?,?,?,'viewer',0,?,0,'pending',1)",
        (username, display_name or username, auth.hash_password(password), email),  # öz parolu; hesab email + admin təsdiqinə qədər qeyri-aktivdir
    )
    row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return None, row, new_action(c, row["id"], "register")


def mail_registration(u, token: str) -> str:
    link = f"{mailer.base_url()}/register.html?token={token}"
    return mailer.send_system("verify_registration", u["email"], {"name": u["display_name"] or u["username"], "username": u["username"], "link": link})


def registration_info(token: str) -> str | None:
    with db.conn() as c:
        a = get_action(c, token, ("register",))
        u = c.execute("SELECT username FROM users WHERE id=? AND approval='pending'", (a["user_id"],)).fetchone() if a else None
    return u["username"] if u else None


def registration_has_password(token: str) -> bool:
    with db.conn() as c:
        a = get_action(c, token, ("register",))
        u = c.execute("SELECT pw_set FROM users WHERE id=? AND approval='pending'", (a["user_id"],)).fetchone() if a else None
    return bool(u and u["pw_set"])


def complete_registration(token: str, password: str, ip: str = ""):
    """Link basılır, istifadəçi parolunu təyin edir. Qaytarır: (xəta, istifadəçi sətri). Hesab hələ aktiv deyil: admin təsdiqi gözlənilir."""
    with db.conn() as c:
        a = get_action(c, token, ("register",))
        u = c.execute("SELECT * FROM users WHERE id=? AND approval='pending'", (a["user_id"],)).fetchone() if a else None
        if not u:
            return "Link etibarsızdır və ya vaxtı keçib", None
        if u["pw_set"]:  # parol qeydiyyat formasında yazılıb: link yalnız emaili təsdiqləyir
            c.execute("UPDATE users SET email_verified=1 WHERE id=?", (u["id"],))
        else:
            weak = weak_password(password)
            if weak:
                return weak, None
            c.execute("UPDATE users SET password_hash=?, email_verified=1 WHERE id=?", (auth.hash_password(password), u["id"]))
        c.execute("UPDATE email_actions SET used_at=CURRENT_TIMESTAMP WHERE user_id=? AND kind='register' AND used_at IS NULL", (u["id"],))
        sessions.log(c, "register_verified", u, detail="email təsdiqləndi, admin təsdiqi gözlənilir", ip=ip)
        admins = sessions.admin_emails(c)
    for name, to in admins:
        mailer.send_system("new_registration", to, {"name": name, "applicant": u["display_name"] or u["username"], "username": u["username"], "email": u["email"], "link": mailer.base_url()})
    return None, u


def approve_registration(c, uid: int, role: str):
    """Admin təsdiqi. Qaytarır: (xəta, istifadəçi sətri). Emaili təsdiqlənməmiş sorğu təsdiqlənmir."""
    u = c.execute("SELECT * FROM users WHERE id=? AND approval='pending'", (uid,)).fetchone()
    if not u:
        return "Gözləyən sorğu tapılmadı", None
    if not u["email_verified"]:
        return "İstifadəçi emailini hələ təsdiqləməyib", None
    c.execute("UPDATE users SET active=1, approval='approved', role=? WHERE id=?", (role, uid))
    return None, u


def reject_registration(c, uid: int):
    u = c.execute("SELECT * FROM users WHERE id=? AND approval='pending'", (uid,)).fetchone()
    if not u:
        return "Gözləyən sorğu tapılmadı", None
    c.execute("DELETE FROM email_actions WHERE user_id=?", (uid,))
    c.execute("DELETE FROM users WHERE id=?", (uid,))
    return None, u


def purge_pending(c) -> None:
    """Emailini 7 gün ərzində təsdiqləməyən qeydiyyat sorğuları silinir (spam yığılmasın)."""
    ids = [r["id"] for r in c.execute("SELECT id FROM users WHERE approval='pending' AND email_verified=0 AND created_at < datetime('now','-7 days')")]
    for uid in ids:
        c.execute("DELETE FROM email_actions WHERE user_id=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
