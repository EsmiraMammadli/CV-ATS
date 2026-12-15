"""Email qutusundan CV idxalı (IMAP).

Qaydalar:
- Yalnız əlavə olunmuş faylları (pdf, docx, şəkil) götürür. Məktubun mətni oxunmur: oradakı təlimat CV-nin balına təsir edə bilməz.
- Hər fayl ZIP/forma ilə gələn CV ilə eyni yoldan keçir (`main.ingest_file`): format, ölçü, məzmun, təkrar yoxlaması.
- Məktub hansı vakansiyaya aiddir: mövzuda (subject) açıq vakansiyanın adı keçirsə, o. Keçmirsə IMAP_DEFAULT_VACANCY_ID.
  Heç biri yoxdursa məktub toxunulmaz qalır (oxunmamış), jurnalda "vakansiya tapılmadı" görünür.
- Eyni məktub (Message-ID) iki dəfə idxal olunmur. Qutuya yalnız oxu/"oxunub" işarəsi ilə toxunulur, məktub silinmir.
- Yalnız son IMAP_LOOKBACK_DAYS gün içindəki oxunmamış məktublara baxılır.
"""
import imaplib
import os
import re
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.utils import parseaddr

import db
from parser import ALLOWED_EXT, IMAGE_EXT

MAX_MSG_BYTES = 30 * 1024 * 1024   # bundan böyük məktub endirilmir
MAX_PER_POLL = 100                 # bir yoxlamada baxılan məktub sayı
MAX_ATTACH_PER_MSG = 10
MIN_IMAGE_BYTES = 30 * 1024        # imza loqoları kimi kiçik şəkillər CV sayılmır
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_lock = threading.Lock()
_last: dict = {"at": None, "result": None}


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def configured() -> bool:
    return bool(_env("IMAP_HOST") and _env("IMAP_USER") and _env("IMAP_PASSWORD"))


def poll_minutes() -> int:
    try:
        return max(0, int(_env("IMAP_POLL_MINUTES", "0")))
    except ValueError:
        return 0


def _lookback_days() -> int:
    try:
        return max(1, min(int(_env("IMAP_LOOKBACK_DAYS", "14")), 90))
    except ValueError:
        return 14


def _mark_seen() -> bool:
    return _env("IMAP_MARK_SEEN", "1") != "0"


def status() -> dict:
    return {
        "configured": configured(),
        "user": _env("IMAP_USER") if configured() else "",
        "folder": _env("IMAP_FOLDER", "INBOX"),
        "poll_minutes": poll_minutes(),
        "last_at": _last["at"],
        "last_result": _last["result"],
    }


# ---------------------------------------------------------------- IMAP bağlantısı
def _connect():
    security = _env("IMAP_SECURITY", "ssl").lower()  # ssl | starttls | none
    host = _env("IMAP_HOST")
    ctx = ssl.create_default_context()
    if security == "ssl":
        m = imaplib.IMAP4_SSL(host, int(_env("IMAP_PORT", "993")), ssl_context=ctx, timeout=30)
    else:
        m = imaplib.IMAP4(host, int(_env("IMAP_PORT", "143")), timeout=30)
        if security == "starttls":
            m.starttls(ssl_context=ctx)
    m.login(_env("IMAP_USER"), _env("IMAP_PASSWORD"))
    folder = _env("IMAP_FOLDER", "INBOX").replace("\\", "").replace('"', "")
    typ, _ = m.select(f'"{folder}"')
    if typ != "OK":
        raise RuntimeError(f"IMAP qovluğu açılmadı: {folder}")
    return m


def _imap_date(d: datetime) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def _fetch_header(m, uid: bytes):
    """(Message-ID, mövzu, göndərən, ölçü) qaytarır."""
    typ, data = m.uid("FETCH", uid, "(RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID SUBJECT FROM)])")
    if typ != "OK" or not data or not isinstance(data[0], tuple):
        return None
    size_m = re.search(rb"RFC822\.SIZE (\d+)", data[0][0])
    msg = message_from_bytes(data[0][1], policy=policy.default)
    return (
        str(msg.get("Message-ID") or "").strip()[:300],
        str(msg.get("Subject") or "").strip()[:300],
        parseaddr(str(msg.get("From") or ""))[1][:200],
        int(size_m.group(1)) if size_m else 0,
    )


def _fetch_full(m, uid: bytes):
    typ, data = m.uid("FETCH", uid, "(BODY.PEEK[])")
    if typ != "OK" or not data or not isinstance(data[0], tuple):
        return None
    return message_from_bytes(data[0][1], policy=policy.default)


# ---------------------------------------------------------------- vakansiya seçimi
def pick_vacancy(c, subject: str) -> int | None:
    subj = (subject or "").casefold()
    rows = c.execute("SELECT id, title FROM vacancies WHERE COALESCE(status,'open')='open'").fetchall()
    hits = [r for r in rows if r["title"] and r["title"].strip().casefold() in subj]
    if hits:
        return max(hits, key=lambda r: len(r["title"]))["id"]  # ən uzun ad: "Data Analyst" və "Senior Data Analyst" qarışmasın
    default = _env("IMAP_DEFAULT_VACANCY_ID")
    if default.isdigit():
        r = c.execute("SELECT id FROM vacancies WHERE id=? AND COALESCE(status,'open')='open'", (int(default),)).fetchone()
        if r:
            return r["id"]
    return None


# ---------------------------------------------------------------- əlavələr
def extract_attachments(msg) -> list[tuple[str, bytes]]:
    """CV ola biləcək əlavələr: [(fayl adı, məzmun)]. Məktubun mətni nəzərə alınmır."""
    docs, images = [], []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = os.path.basename((part.get_filename() or "").replace("\\", "/")).strip()
        ext = os.path.splitext(name)[1].lower()
        if not name or ext not in ALLOWED_EXT:
            continue
        data = part.get_payload(decode=True) or b""
        if ext in IMAGE_EXT:
            inline = str(part.get("Content-Disposition") or "").lower().startswith("inline") or part.get("Content-ID")
            if inline or len(data) < MIN_IMAGE_BYTES:
                continue
            images.append((name[:200], data))
        else:
            docs.append((name[:200], data))
    out = docs if docs else images  # pdf/docx varsa, yanındakı şəkillər (foto, imza) CV sayılmır
    return out[:MAX_ATTACH_PER_MSG]


# ---------------------------------------------------------------- jurnal
def _seen_before(c, message_id: str) -> bool:
    if not message_id:
        return False
    r = c.execute("SELECT result FROM mail_imports WHERE message_id=?", (message_id,)).fetchone()
    return bool(r) and r["result"] != "unmatched"


def _record(c, message_id: str, sender: str, subject: str, result: str, vid: int | None = None, queued: int = 0):
    c.execute(
        "INSERT INTO mail_imports(message_id, from_addr, subject, result, vacancy_id, queued, created_at) VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(message_id) DO UPDATE SET result=excluded.result, vacancy_id=excluded.vacancy_id, queued=excluded.queued, created_at=CURRENT_TIMESTAMP",
        (message_id, sender, subject, result, vid, queued),
    )


def recent_log(limit: int = 30) -> list[dict]:
    with db.conn() as c:
        rows = c.execute(
            "SELECT from_addr, subject, result, vacancy_id, queued, created_at FROM mail_imports ORDER BY created_at DESC, message_id DESC LIMIT ?",
            (max(1, min(limit, 100)),),
        ).fetchall()
    return [dict(r) for r in rows]


def purge_log(c, days: int = 30) -> None:
    """Göndərənin ünvanı və mövzu uzun saxlanmasın."""
    c.execute("DELETE FROM mail_imports WHERE created_at < datetime('now', ?)", (f"-{days} days",))


# ---------------------------------------------------------------- əsas iş
def poll(who: str = "email-idxal") -> dict:
    """Qutudakı yeni məktublardan CV-ləri idxal edir. Eyni anda yalnız bir yoxlama işləyir."""
    if not configured():
        return {"ok": False, "error": "Email qutusu qurulmayıb (IMAP_HOST, IMAP_USER, IMAP_PASSWORD)"}
    if not _lock.acquire(blocking=False):
        return {"ok": False, "error": "Yoxlama artıq gedir"}
    try:
        res = _poll(who)
    except (imaplib.IMAP4.error, OSError, RuntimeError, ssl.SSLError) as e:
        res = {"ok": False, "error": f"Email qutusuna qoşulmaq alınmadı: {str(e)[:150]}"}
    finally:
        _lock.release()
    _last["at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    _last["result"] = {k: res.get(k) for k in ("ok", "error", "messages", "queued", "skipped", "unmatched")}
    return res


def _poll(who: str) -> dict:
    import main  # gec import: dövrü asılılıq olmasın

    since = _imap_date(datetime.now(timezone.utc) - timedelta(days=_lookback_days()))
    out = {"ok": True, "messages": 0, "queued": 0, "manual_review": 0, "skipped": 0, "unmatched": 0, "items": []}
    m = _connect()
    try:
        typ, data = m.uid("SEARCH", None, "UNSEEN", "SINCE", since)
        if typ != "OK":
            raise RuntimeError("IMAP axtarışı alınmadı")
        uids = (data[0] or b"").split()[::-1][:MAX_PER_POLL]  # ən yenilər əvvəl
        for uid in uids:
            head = _fetch_header(m, uid)
            if not head:
                continue
            message_id, subject, sender, size = head
            message_id = message_id or f"{_env('IMAP_USER')}:uid:{uid.decode()}"
            with db.conn() as c:
                if _seen_before(c, message_id):
                    continue
                vid = pick_vacancy(c, subject)
                if vid is None:
                    _record(c, message_id, sender, subject, "unmatched")
                    out["unmatched"] += 1
                    continue
                if size > MAX_MSG_BYTES:
                    _record(c, message_id, sender, subject, "too_big", vid)
                    out["skipped"] += 1
                    continue
            msg = _fetch_full(m, uid)
            if msg is None:
                continue
            out["messages"] += 1
            atts = extract_attachments(msg)
            queued = 0
            for name, blob in atts:
                r = main.ingest_file(vid, name, blob, "email", who)
                if r["status"] == "queued":
                    queued += 1
                    with db.conn() as c:
                        db.log_event(c, r["id"], "email", f"Email qutusundan gəldi (göndərən: {sender or '?'})", actor="sistem")
                elif r["status"] == "manual_review":
                    out["manual_review"] += 1
                    with db.conn() as c:
                        db.log_event(c, r["id"], "email", f"Email qutusundan gəldi (göndərən: {sender or '?'}); AI emalı üçün razılıq gözlənilir", actor="sistem")
                else:
                    out["skipped"] += 1
                out["items"].append({"filename": name, "status": r["status"], "error": r.get("error", "")})
            out["queued"] += queued
            with db.conn() as c:
                _record(c, message_id, sender, subject, "imported" if atts else "no_attachment", vid, queued)
            if _mark_seen():
                m.uid("STORE", uid, "+FLAGS", "(\\Seen)")
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass
    return out


def poll_loop():
    """IMAP_POLL_MINUTES > 0 olanda arxa planda dövri yoxlama."""
    while True:
        mins = poll_minutes()
        if mins > 0 and configured():
            try:
                poll()
            except Exception:  # noqa: BLE001  (qutu əlçatmazdırsa server işləməyə davam etsin)
                pass
        time.sleep(max(mins, 1) * 60)
