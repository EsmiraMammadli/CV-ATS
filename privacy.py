"""Namizədin hüquqları: silmə tələbi, talent pool razılığı və geri götürülməsi.

Silmə tələbi necə işləyir:
1. Namizəd email ünvanını yazır. Cavab həmişə eynidir (bu email bazada var, ya yox: bilinməsin).
2. Bazada həmin email varsa, ünvana təsdiq linki gedir. Link açılıb təsdiq düyməsi basılmayınca heç nə silinmir
   (mail skaneri linki "açsa" belə silinmir, çünki silmə POST ilə olur).
3. Təsdiqdən sonra həmin email-ə aid bütün namizəd qeydləri CV faylları ilə silinir.
Email göndərilə bilmirsə (SMTP yoxdur), tələb HR-ın siyahısına "əllə" düşür; HR şəxsiyyəti özü yoxlayıb icra edir.
"""
import hashlib
import os
import secrets

import db
import mailer

KINDS = ("delete", "withdraw_talent", "withdraw_ai", "access", "rectify", "object")
REQUEST_TTL_HOURS = 24
CONSENT_TTL_DAYS = 14


def talent_days() -> int:
    try:
        return max(1, int(os.getenv("TALENT_RETENTION_DAYS", "365")))
    except ValueError:
        return 365


def norm_email(e: str) -> str:
    return (e or "").strip().lower()


def _h(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


# ---------------------------------------------------------------- talent pool razılığı
def grant_talent(c, cid: int, actor: str = "namizəd") -> None:
    c.execute(
        "UPDATE candidates SET talent_consent_at=CURRENT_TIMESTAMP, talent_until=datetime('now', ?), "
        "consent_token_hash=NULL, consent_token_exp=NULL WHERE id=?",
        (f"+{talent_days()} days", cid),
    )
    db.log_event(c, cid, "consent", f"Talent pool razılığı verildi ({talent_days()} gün saxlanılır)", actor=actor)


def make_consent_link(c, cid: int) -> str:
    base = mailer.base_url()
    if not base:
        raise ValueError("PUBLIC_BASE_URL .env-də yazılmayıb: razılıq linki yaradıla bilmir")
    token = secrets.token_urlsafe(24)
    c.execute(
        "UPDATE candidates SET consent_token_hash=?, consent_token_exp=datetime('now', ?) WHERE id=?",
        (_h(token), f"+{CONSENT_TTL_DAYS} days", cid),
    )
    return f"{base}/my-data.html?consent={token}"


def _by_consent_token(c, token: str):
    if not token or len(token) > 200:
        return None
    return c.execute(
        "SELECT c.id, c.talent_consent_at, v.title AS vtitle FROM candidates c JOIN vacancies v ON v.id=c.vacancy_id "
        "WHERE c.consent_token_hash=? AND c.consent_token_exp > datetime('now')",
        (_h(token),),
    ).fetchone()


def consent_info(token: str) -> dict | None:
    with db.conn() as c:
        r = _by_consent_token(c, token)
    if not r:
        return None
    return {"vacancy": r["vtitle"], "days": talent_days(), "already": bool(r["talent_consent_at"])}


def accept_consent(token: str) -> bool:
    with db.conn() as c:
        r = _by_consent_token(c, token)
        if not r:
            return False
        grant_talent(c, r["id"])
        candidate_id = r["id"]
    # Candidate may already have completed analysis before granting consent.
    try:
        import semantic
        semantic.upsert_candidate_embedding(candidate_id)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Talent pool embedding could not be generated")
    return True


# ---------------------------------------------------------------- silmə / geri götürmə tələbi
def _matches(c, kind: str, email: str):
    q = "SELECT * FROM candidates WHERE lower(trim(email))=?"
    if kind == "withdraw_talent":
        q += " AND talent_consent_at IS NOT NULL"
    return c.execute(q, (email,)).fetchall()


def _trash_count(c, kind: str, email: str) -> int:
    """Səbətdəki (HR-ın sildiyi, hələ həmişəlik silinməmiş) surətlər də silinmə sorğusuna daxildir."""
    if kind != "delete":
        return 0
    return c.execute("SELECT COUNT(*) n FROM candidate_trash WHERE lower(trim(email))=?", (email,)).fetchone()["n"]


def _apply(c, kind: str, email: str) -> int:
    rows = _matches(c, kind, email)
    if kind == "delete":
        n = db.erase_candidates(c, rows)
        import trash
        n += trash.purge_email(c, email)   # səbətdəki surətlər də həmişəlik silinir
        c.execute("DELETE FROM outbox WHERE lower(to_email)=?", (email,))
        return n
    if kind == "withdraw_talent":
        for r in rows:
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (r["id"],))
            c.execute("UPDATE candidates SET talent_consent_at=NULL, talent_until=NULL WHERE id=?", (r["id"],))
            db.log_event(c, r["id"], "consent", "Talent pool razılığı namizəd tərəfindən geri götürüldü", actor="namizəd")
        return len(rows)
    if kind == "withdraw_ai":
        for r in rows:
            c.execute("DELETE FROM candidate_embeddings WHERE candidate_id=?", (r["id"],))
            c.execute("UPDATE candidates SET crossborder_consent_at=NULL, status=CASE "
                      "WHEN status IN ('queued','processing') THEN 'manual_review' ELSE status END WHERE id=?", (r["id"],))
            db.log_event(c, r["id"], "consent", "Xarici AI xidmətlərinə məlumat ötürülməsi razılığı geri götürüldü; sonrakı AI emalı dayandırıldı", actor="namizəd")
        return len(rows)
    return 0


def request_erasure(kind: str, email: str) -> str:
    """Həmişə eyni cavab verir. Qaytarır: 'sent' | 'manual' | 'none' (yalnız daxili istifadə/test üçün)."""
    email = norm_email(email)
    if kind not in KINDS or not mailer.valid_email(email):
        raise ValueError("Email ünvanı yanlışdır")
    with db.conn() as c:
        rows = _matches(c, kind, email)
        if not rows and not _trash_count(c, kind, email):
            return "none"
        c.execute("DELETE FROM erasure_requests WHERE lower(email)=? AND kind=? AND status IN ('pending','manual')", (email, kind))
        can_mail = mailer.configured() and bool(mailer.base_url())
        token = secrets.token_urlsafe(24)
        c.execute(
            "INSERT INTO erasure_requests(kind, email, token_hash, status) VALUES(?,?,?,?)",
            (kind, email, _h(token) if can_mail else None, "pending" if can_mail else "manual"),
        )
        lang = rows[0]["lang"] if "lang" in rows[0].keys() else None
    if not can_mail:
        return "manual"
    link = f"{mailer.base_url()}/my-data.html?confirm={token}"
    action_az = {"delete": "silinməsi", "withdraw_talent": "talent pool-dan çıxarılması",
                 "withdraw_ai": "xarici AI xidmətlərinə ötürülməsinin dayandırılması",
                 "access": "məlumatlara baxış/surət sorğusu", "rectify": "məlumatlarda düzəliş sorğusu",
                 "object": "məlumatların işlənməsinə etiraz"}[kind]
    action_en = {"delete": "delete your data", "withdraw_talent": "remove your data from the talent pool",
                 "withdraw_ai": "stop future transfers to external AI services",
                 "access": "access your data", "rectify": "rectify your data",
                 "object": "object to processing of your data"}[kind]
    res = mailer.send_system("erasure_confirm", email, {"link": link, "action_az": action_az, "action_en": action_en}, lang)
    if res != "sent":
        # məktub gedə bilmədi: tələb itməsin, HR-a əllə düşsün
        with db.conn() as c:
            c.execute("UPDATE erasure_requests SET status='manual', token_hash=NULL WHERE token_hash=?", (_h(token),))
        return "manual"
    return "sent"


def confirm_request(token: str) -> dict | None:
    """Təsdiq linkindən gələn POST. Etibarsız/vaxtı keçmiş/artıq istifadə olunmuş token: None."""
    if not token or len(token) > 200:
        return None
    with db.conn() as c:
        r = c.execute(
            "SELECT * FROM erasure_requests WHERE token_hash=? AND status='pending' "
            "AND created_at > datetime('now', ?)",
            (_h(token), f"-{REQUEST_TTL_HOURS} hours"),
        ).fetchone()
        if not r:
            return None
        if r["kind"] in ("access", "rectify", "object"):
            c.execute("UPDATE erasure_requests SET status='manual', token_hash=NULL WHERE id=?", (r["id"],))
            return {"kind": r["kind"], "removed": 0, "manual": True}
        n = _apply(c, r["kind"], r["email"])
        c.execute(
            "UPDATE erasure_requests SET status='done', done_at=CURRENT_TIMESTAMP, done_by='namizəd', "
            "removed=?, email=NULL, token_hash=NULL WHERE id=?",
            (n, r["id"]),
        )
    return {"kind": r["kind"], "removed": n}


# ---------------------------------------------------------------- HR tərəfi (əllə icra)
def list_requests(c) -> list[dict]:
    rows = c.execute(
        "SELECT id, kind, email, status, created_at, done_at, done_by, removed FROM erasure_requests "
        "WHERE status IN ('manual','pending') OR done_at > datetime('now', '-90 days') ORDER BY id DESC"
    ).fetchall()
    out = []
    for r in rows:
        d = {k: r[k] for k in r.keys()}
        d["matches"] = (len(_matches(c, r["kind"], r["email"])) + _trash_count(c, r["kind"], r["email"])) if r["email"] else 0
        out.append(d)
    return out


def execute_request(rid: int, actor: str) -> dict:
    """HR əllə icra edir (SMTP olmayanda). Şəxsiyyət yoxlaması HR-ın məsuliyyətidir."""
    with db.conn() as c:
        r = c.execute("SELECT * FROM erasure_requests WHERE id=? AND status IN ('manual','pending')", (rid,)).fetchone()
        if not r or not r["email"]:
            raise ValueError("Tələb tapılmadı və ya artıq icra olunub")
        if r["kind"] in ("access", "rectify", "object"):
            n = 0  # HR has handled the request outside the automated deletion workflow.
        else:
            n = _apply(c, r["kind"], r["email"])
        c.execute(
            "UPDATE erasure_requests SET status='done', done_at=CURRENT_TIMESTAMP, done_by=?, removed=?, "
            "email=NULL, token_hash=NULL WHERE id=?",
            (actor, n, rid),
        )
    return {"kind": r["kind"], "removed": n}


def dismiss_request(rid: int, actor: str) -> None:
    with db.conn() as c:
        cur = c.execute(
            "UPDATE erasure_requests SET status='dismissed', done_at=CURRENT_TIMESTAMP, done_by=?, email=NULL, token_hash=NULL "
            "WHERE id=? AND status IN ('manual','pending')",
            (actor, rid),
        )
        if cur.rowcount == 0:
            raise ValueError("Tələb tapılmadı")


def purge_old_requests(c) -> None:
    """Təsdiqlənməmiş (email-dən təsdiq gözləyən) tələblər 7 gündən sonra silinir. Əllə icra gözləyən tələblər
    HR icra edənə qədər qalır (silmə tələbi səssizcə itməməlidir). Tamamlananlarda email yoxdur, 1 ildən sonra silinir."""
    c.execute("DELETE FROM erasure_requests WHERE status='pending' AND created_at < datetime('now', '-7 days')")
    c.execute("DELETE FROM erasure_requests WHERE done_at < datetime('now', '-365 days')")
