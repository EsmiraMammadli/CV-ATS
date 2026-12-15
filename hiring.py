"""İşə qəbul axını: müsahibə vaxtı seçmə, scorecard, status izləmə, təsdiq sorğuları, şablonlar, köçürmə, ZIP idxal.

Bütün insan qərarları insanda qalır: sistem heç vaxt namizədi avtomatik rədd etmir. Müsahibə dəvətləri və aralıq status məktubları qaralama kimi yaranır; HR Offer və Rejected qərarı verdikdə nəticə məktubu avtomatik göndərilir.
"""
import logging
import hashlib
import io
import json
import os
import secrets
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

import calsync
import db
import durable
import mailer

router = APIRouter()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

TZ_OFFSET = int(os.getenv("INTERVIEW_UTC_OFFSET", "4"))  # şirkət vaxtı = UTC + bu qədər saat (Bakı: 4)
TZ_LABEL = os.getenv("INTERVIEW_TZ_LABEL", f"UTC{TZ_OFFSET:+d}")
MAX_ZIP_MB = int(os.getenv("MAX_ZIP_MB", "60"))
SOFT_CRITERIA = ["Kommunikasiya", "Komanda uyğunluğu"]
REC = {"strong_yes": "Güclü bəli", "yes": "Bəli", "no": "Xeyr", "strong_no": "Qətiyyən xeyr"}
APPR_KINDS = {"shortlist": "Shortlist", "offer": "Təklif", "hire": "İşə qəbul", "general": "Ümumi"}  # köhnə qeydlərin adları
NEW_APPR_KINDS = {"offer": "Təklif", "hire": "İşə qəbul"}  # R3: yeni sorğular yalnız təklif və işə qəbul üçün
STEPS = [("New", "Müraciət alındı"), ("Shortlisted", "Nəzərdən keçirilir"), ("Interview", "Müsahibə"), ("Offer", "Təklif mərhələsi"), ("Accepted", "Təklif qəbul edildi")]
STAGE_TEXT = {
    "Shortlisted": "müraciətiniz növbəti mərhələyə keçdi",
    "Interview": "müsahibə mərhələsinə keçdiniz, vaxt barədə ayrıca məlumat veriləcək",
    "Rejected": "seçim prosesi başa çatdı",
}


def _m():
    import main  # gec import: dövrü asılılıq olmasın

    return main


def _staff(request: Request):
    _m().require_staff(request)


def _base(request: Request) -> str:
    return mailer.base_url() or str(request.base_url).rstrip("/")


def _utc_to_local(s: str) -> str:
    return (datetime.strptime(s, "%Y-%m-%d %H:%M") + timedelta(hours=TZ_OFFSET)).strftime("%Y-%m-%d %H:%M")


def _lim(request: Request, tag: str, n: int = 40, window: int = 3600):
    m = _m()
    if not m.limiter.hit(f"{tag}:{m.client_ip(request)}", n, window):
        raise HTTPException(429, "Çox cəhd edildi. Bir az sonra yenidən yoxlayın")


def _vac_title(c, vid: int) -> str:
    r = c.execute("SELECT title FROM vacancies WHERE id=?", (vid,)).fetchone()
    return r["title"] if r else ""


def _user_mail(c, uid):
    r = c.execute("SELECT username, display_name, email FROM users WHERE id=? AND active=1 AND email_verified=1", (uid,)).fetchone()
    return (r["display_name"] or r["username"], r["email"]) if r and r["email"] else None


def _send(kind: str, to: str, ctx: dict, candidate_id=None) -> None:
    try:
        if mailer.configured():
            mailer.send_system(kind, to, {"company": mailer.company(), **ctx}, candidate_id=candidate_id)
    except Exception:  # noqa: BLE001  bildiriş alınmasa da əsas əməliyyat pozulmasın
        pass


# ================================================================ müsahibə vaxtı seçmə
class ScheduleIn(BaseModel):
    slots: list[str]
    duration_min: int = int(os.getenv("INTERVIEW_DURATION_MIN", "45"))
    location: str = ""
    note: str = ""
    lang: str = ""
    replace: bool = False  # aktiv dəvət varsa, HR bilərəkdən əvəz etdiyini təsdiqləyir
    interviewers: list[int] = []  # R5.3 panel: müsahibəçilər (istifadəçi ID-ləri); boşdursa dəvəti yaradan HR


MAX_PANEL = 6


def staff_users(c) -> list[dict]:
    return [dict(r) for r in c.execute("SELECT id, username, display_name, email FROM users WHERE active=1 AND role IN ('admin','hr') "
                                       "AND COALESCE(approval,'approved')='approved' ORDER BY lower(COALESCE(display_name, username))")]


def resolve_interviewers(c, ids, creator_id) -> list[int]:
    """Panel siyahısını yoxlayır: yalnız aktiv HR/admin; boşdursa dəvəti yaradan."""
    ids = list(dict.fromkeys(int(i) for i in (ids or []) if isinstance(i, int)))
    if not ids:
        return [creator_id] if creator_id else []
    if len(ids) > MAX_PANEL:
        raise HTTPException(400, f"Bir müsahibədə ən çox {MAX_PANEL} müsahibəçi ola bilər")
    ok = {u["id"] for u in staff_users(c)}
    bad = [i for i in ids if i not in ok]
    if bad:
        raise HTTPException(400, "Müsahibəçi aktiv HR və ya admin olmalıdır")
    return ids


def panel_names(c, schedule_id, created_by_id) -> list[str]:
    ids = calsync.interviewer_ids(c, schedule_id, created_by_id)
    if not ids:
        return []
    rows = {r["id"]: (r["display_name"] or r["username"]) for r in c.execute(
        f"SELECT id, username, display_name FROM users WHERE id IN ({','.join('?' for _ in ids)})", tuple(ids))}
    return [rows[i] for i in ids if i in rows]


def held_conflicts(c, uids, start_utc: str, minutes: int, exclude_candidate=None, exclude_schedule=None) -> list[int]:
    """Bu müsahibəçilərdən hansının həmin vaxtda başqa (açıq və ya təsdiqlənmiş) müsahibəsi var (bazaya görə)."""
    start = datetime.strptime(start_utc, "%Y-%m-%d %H:%M")
    end = start + timedelta(minutes=minutes)
    busy = []
    for uid in uids:
        rows = c.execute(
            "SELECT s.id, s.candidate_id, s.status, s.chosen_at, s.slots_json, s.duration_min FROM schedules s "
            "WHERE (s.status='booked' OR (s.status='open' AND s.expires_at>datetime('now'))) AND ("
            "EXISTS(SELECT 1 FROM schedule_interviewers si WHERE si.schedule_id=s.id AND si.user_id=?) OR "
            "(s.created_by_id=? AND NOT EXISTS(SELECT 1 FROM schedule_interviewers sj WHERE sj.schedule_id=s.id)))", (uid, uid)).fetchall()
        for r in rows:
            if r["candidate_id"] == exclude_candidate or r["id"] == exclude_schedule:
                continue
            when = r["chosen_at"] or (json.loads(r["slots_json"] or "[]") or [None])[0]
            if not when:
                continue
            a = datetime.strptime(when, "%Y-%m-%d %H:%M")
            if a < end and start < a + timedelta(minutes=r["duration_min"]):
                busy.append(uid)
                break
    return busy


def link_days() -> int:
    """Namizədin müsahibə təsdiq linkinin etibarlılıq müddəti (gün). Standart: 2."""
    try:
        return max(1, min(int(os.getenv("SCHEDULE_LINK_DAYS", "2")), 30))
    except ValueError:
        return 2


def _supersede_schedule_invites(c, cid, token):
    c.execute(
        "UPDATE outbox SET status='superseded' "
        "WHERE candidate_id=? AND kind='invite' "
        "AND status IN ('draft','failed','sending') "
        "AND REPLACE(body, ?, '') <> body",
        (cid, "/schedule.html?token=" + token),
    )


@router.get("/api/interviewers")
def interviewers(request: Request):
    """Panel müsahibə üçün seçilə bilən müsahibəçilər (aktiv HR və admin)."""
    _staff(request)
    with db.conn() as c:
        users = staff_users(c)
    return {"users": [{"id": x["id"], "name": x["display_name"] or x["username"], "username": x["username"]} for x in users],
            "me": request.state.user["id"], "shared_calendar": calsync.shared_mode(), "max": MAX_PANEL}


@router.post("/api/candidates/{cid}/schedule")
def create_schedule(cid: int, b: ScheduleIn, request: Request):
    _staff(request)
    return _create_schedule(cid, b, request.state.user, _m().actor(request), _base(request), guard=True)


def _invite_guard(c, cid: int, b: "ScheduleIn", slot_utc: str) -> None:
    """Namizədə eyni dəvət iki dəfə getməsin.
    - Aktiv dəvət eyni vaxt üçündürsə: HƏMİŞƏ 409 "already_sent" (təkrar klik, ikiqat basma).
    - Başqa vaxt üçündürsə: replace=True (HR-ın açıq təsdiqi) olmadan 409 "active_invite"."""
    act = c.execute("SELECT id, status, slots_json, chosen_at FROM schedules WHERE candidate_id=? AND "
                    "(status='booked' OR (status='open' AND expires_at>datetime('now'))) ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    if not act:
        return
    when = act["chosen_at"] or (json.loads(act["slots_json"] or "[]") or [""])[0]
    shown = f"{_utc_to_local(when)} ({TZ_LABEL})" if when else ""
    if when == slot_utc:
        raise HTTPException(409, {"code": "already_sent", "status": act["status"], "when": shown,
                                  "message": "Bu vaxt üçün dəvət artıq göndərilib. Eyni məktub təkrar göndərilmir"})
    if not b.replace:
        raise HTTPException(409, {"code": "active_invite", "status": act["status"], "when": shown,
                                  "message": "Namizədə artıq aktiv müsahibə dəvəti göndərilib"})


def _create_schedule(cid: int, b: ScheduleIn, u: dict, who: str, base: str, guard: bool = False, send_invite: bool = True):
    """send_invite=False: sistem vaxtı özü dərhal bron edəcək (namizədə ayrıca təsdiq məktubu gedir), "təsdiqləyin" dəvəti GÖNDƏRİLMİR."""
    m = _m()
    r = m.get_candidate_row(cid)
    if len(b.slots) != 1:
        raise HTTPException(400, "Yalnız bir müsahibə vaxtı təklif edilə bilər")
    slots = []
    for s in b.slots[:1]:
        try:
            dt = datetime.strptime(s.strip()[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            raise HTTPException(400, "Vaxt formatı yanlışdır")
        from workhours import validate
        validate(dt, max(15, min(b.duration_min, 240)))
        utc = dt - timedelta(hours=TZ_OFFSET)
        if utc <= _utcnow():
            raise HTTPException(400, "Keçmiş vaxt seçmək olmaz")
        slots.append(utc.strftime("%Y-%m-%d %H:%M"))
    slots = sorted(set(slots))
    if not slots:
        raise HTTPException(400, "Müsahibə vaxtını seçin")
    if guard:
        with db.conn() as c:
            _invite_guard(c, cid, b, slots[0])
    minutes = max(15, min(b.duration_min, 240))
    with db.conn() as c:
        panel = resolve_interviewers(c, b.interviewers, u.get("id"))
        names = {x["id"]: (x["display_name"] or x["username"]) for x in staff_users(c)}
        if b.interviewers:  # panel/əl ilə seçilmiş müsahibəçilər: bazada başqa müsahibəsi olan varsa, bildir
            clash = held_conflicts(c, panel, slots[0], minutes, exclude_candidate=cid)
            if clash:
                raise HTTPException(409, "Bu vaxtda başqa müsahibəsi var: " + ", ".join(names.get(i, f"#{i}") for i in clash))
    if os.getenv("CHECK_INTERVIEW_CALENDAR", "1") == "1" and u.get("id"):
        try:
            for uid in (panel or [u["id"]]):
                if calsync.busy_for(uid, datetime.strptime(slots[0], "%Y-%m-%d %H:%M"), minutes):
                    who_busy = "" if len(panel) <= 1 else f" ({names.get(uid, uid)})"
                    raise HTTPException(409, "Təqvimdə bu vaxt məşğuldur" + who_busy)
        except calsync.CalendarError as exc:
            raise HTTPException(503, str(exc)) from exc
    token = secrets.token_urlsafe(24)
    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")

        sql = "SELECT * FROM candidates WHERE id=?"
        if db.using_postgres():
            sql += " FOR UPDATE"

        r = c.execute(sql, (cid,)).fetchone()
        if not r:
            raise HTTPException(404, "Namizəd tapılmadı")
        if guard:  # namizəd sətri kilidlidir: eyni anda iki klik iki dəvət yarada bilməz
            _invite_guard(c, cid, b, slots[0])

        old_links = c.execute(
            "SELECT id, token, cal_json FROM schedules WHERE candidate_id=? AND status IN ('open','booked')",
            (cid,),
        ).fetchall()

        c.execute("UPDATE schedules SET status='cancelled', cancel_reason=COALESCE(cancel_reason,'replaced') "
                  "WHERE candidate_id=? AND status IN ('open','booked')", (cid,))
        # Namizəd vaxtı bir dəfə dəyişib/uyğun olmadığını bildiribsə, bu təklif SON təklifdir: yalnız Uyğundur/Uyğun deyil.
        final = 1 if c.execute("SELECT 1 FROM schedules WHERE candidate_id=? AND cancel_reason IN "
                               "('candidate_unavailable','calendar_busy','candidate_rescheduled')", (cid,)).fetchone() else 0

        for old_link in old_links:
            _supersede_schedule_invites(c, cid, old_link["token"])
            if old_link["cal_json"]:
                durable.queue_calendar(c, calsync.unsync_booking, old_link["id"])
        sid = c.execute(
            "INSERT INTO schedules(candidate_id, token, location, note, duration_min, slots_json, created_by, created_by_id, expires_at, final, lang) "
            "VALUES(?,?,?,?,?,?,?,?, datetime('now', ?), ?, ?)",
            (cid, token, mailer.clean_line(b.location, 300), b.note.strip()[:500], max(15, min(b.duration_min, 240)), json.dumps(slots), who, u["id"],
             f"+{link_days()} days", final, "en" if b.lang.lower().startswith("en") else "az"),
        ).lastrowid
        if b.interviewers:
            for uid in panel:
                c.execute("INSERT INTO schedule_interviewers(schedule_id, user_id, candidate_id) VALUES(?,?,?)", (sid, uid, cid))
        db.log_event(c, cid, "interview", "Tək müsahibə vaxtı üçün təsdiq linki yaradıldı"
                     + (f" (müsahibəçi: {', '.join(names.get(i, str(i)) for i in panel)})" if b.interviewers else ""), actor=who)
        vt = _vac_title(c, r["vacancy_id"])
    if old_links:
        durable.kick()
    link = f"{base}/schedule.html?token={token}"
    draft = None
    if r["email"]:
        en = b.lang.lower().startswith("en")
        name = (r["name"] or "").strip()
        note = f"\n{b.note.strip()[:500]}\n" if b.note.strip() else ""
        if en:
            subject = f"{vt}: confirm your interview time"
            body = f"Hello{' ' + name if name else ''},\n\nWe would like to invite you to an interview for \"{vt}\". Please open the link below and indicate whether the proposed interview time is suitable for you (link valid for {link_days()} days):\n{link}\n{note}\nBest regards,\n{mailer.company()} HR team"
        else:
            subject = f"{vt}: müsahibə vaxtını təsdiqləyin"
            body = f"Salam{' ' + name if name else ''},\n\n\"{vt}\" vakansiyası üzrə sizi müsahibəyə dəvət edirik. Aşağıdakı linkə daxil olaraq təklif edilən müsahibə vaxtının sizə uyğun olub-olmadığını bildirin (link {link_days()} gün etibarlıdır):\n{link}\n{note}\nHörmətlə,\n{mailer.company()} HR komandası"
        try:
            with db.conn() as c:
                if not db.using_postgres():
                    c.execute("BEGIN IMMEDIATE")

                sql = "SELECT status FROM schedules WHERE id=?"
                if db.using_postgres():
                    sql += " FOR UPDATE"

                current = c.execute(sql, (sid,)).fetchone()
                if current and current["status"] == "open":
                    draft = mailer.create_draft(c, cid, "invite", r["email"], subject, body, who)
        except mailer.MailError:
            draft = None
    mail_status = "draft" if draft else "skipped"
    if draft and send_invite and os.getenv("AUTO_INTERVIEW_MAIL", "0") == "1":
        try:
            mailer.send_draft(draft, who)
            mail_status = "sent"
        except mailer.MailError:
            mail_status = "failed"
    return {"id": sid, "link": link, "draft_id": draft, "mail_status": mail_status}


class CancelIn(BaseModel):
    notify: bool = True
    reason: str = ""


CANCEL_REASON_AZ = {
    "hr_cancelled": "HR ləğv etdi", "replaced": "Yeni vaxt təklif olundu", "candidate_declined": "Namizəd son təklifə \"uyğun deyil\" dedi",
    "candidate_unavailable": "Namizəd vaxtın uyğun olmadığını bildirdi", "calendar_busy": "Namizədin istədiyi vaxtda HR təqvimi dolu idi",
    "candidate_rescheduled": "Namizəd vaxtı dəyişdi", "expired": "Linkin vaxtı bitdi",
    "no_overlap": "Namizədin boş vaxtı HR təqvimi ilə üst-üstə düşmədi",
    "calendar_deleted": "Hadisə təqvimdən əl ilə silindi", "trashed": "Namizəd Səbətə atıldı",
}


def notify_interview_cancelled(cid: int, when_utc: str | None, lang: str | None, reason_text: str = "") -> None:
    """Namizədə nəzakətli ləğv məktubu (portal linki ilə)."""
    with db.conn() as c:
        r = c.execute("SELECT name, email, vacancy_id FROM candidates WHERE id=?", (cid,)).fetchone()
        if not r or not mailer.valid_email(r["email"] or ""):
            return
        vt = _vac_title(c, r["vacancy_id"])
    when = f"{_utc_to_local(when_utc)} ({TZ_LABEL})" if when_utc else "-"
    try:
        mailer.send_system("interview_cancelled", r["email"],
                           {"name": r["name"] or "", "vacancy": vt, "when": when, "reason_text": (reason_text.strip() + "\n\n") if reason_text.strip() else ""},
                           lang=lang, candidate_id=cid)
    except Exception:  # noqa: BLE001
        logging.getLogger("cvats").warning("interview_cancelled_mail_failed candidate=%s", cid)


@router.post("/api/schedules/{sid}/cancel")
def cancel_schedule(sid: int, request: Request, b: CancelIn | None = None):
    _staff(request)
    b = b or CancelIn()
    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")

        sql = "SELECT candidate_id, cal_json, token, chosen_at, slots_json, lang FROM schedules WHERE id=? AND status IN ('open','booked')"
        if db.using_postgres():
            sql += " FOR UPDATE"

        row = c.execute(sql, (sid,)).fetchone()
        if not row:
            raise HTTPException(404, "Tapılmadı")
        c.execute("UPDATE schedules SET status='cancelled', cancel_reason='hr_cancelled' WHERE id=?", (sid,))
        _supersede_schedule_invites(c, row["candidate_id"], row["token"])
        if row["cal_json"]:
            durable.queue_calendar(c, calsync.unsync_booking, sid)
        reason = mailer.clean_line(b.reason, 300)
        db.log_event(c, row["candidate_id"], "interview", "Müsahibə ləğv edildi (HR)" + (f": {reason}" if reason else ""), actor=_m().actor(request))
    if row["cal_json"]:  # təqvimə yazılmış hadisəni də sil (arxa planda)
        durable.kick()
    if b.notify:
        notify_interview_cancelled(row["candidate_id"], row["chosen_at"] or (json.loads(row["slots_json"] or "[]") or [None])[0], row["lang"], reason)
    return {"ok": True, "notified": b.notify}


def _sched_public(c, token: str, lock: bool = False):
    sql = (
        "SELECT s.*, ca.vacancy_id, (s.expires_at < datetime('now')) AS expired "
        "FROM schedules s JOIN candidates ca ON ca.id=s.candidate_id WHERE s.token=?"
    )
    if lock and db.using_postgres():
        sql += " FOR UPDATE OF s"
    return c.execute(sql, (token[:100],)).fetchone()


def _slot_taken(c, s, slot: str) -> bool:
    """Bu dəvətin müsahibəçilərindən birinin həmin vaxtda təsdiqlənmiş başqa müsahibəsi varmı (panel nəzərə alınır)."""
    start = datetime.strptime(slot, "%Y-%m-%d %H:%M")
    end = start + timedelta(minutes=s["duration_min"])
    for uid in calsync.interviewer_ids(c, s["id"], s["created_by_id"]):
        rows = c.execute(
            "SELECT x.chosen_at, x.duration_min FROM schedules x WHERE x.status='booked' AND x.id<>? AND x.chosen_at<? AND ("
            "EXISTS(SELECT 1 FROM schedule_interviewers si WHERE si.schedule_id=x.id AND si.user_id=?) OR "
            "(x.created_by_id=? AND NOT EXISTS(SELECT 1 FROM schedule_interviewers sj WHERE sj.schedule_id=x.id)))",
            (s["id"], end.strftime("%Y-%m-%d %H:%M"), uid, uid))
        if any(datetime.strptime(row["chosen_at"], "%Y-%m-%d %H:%M") + timedelta(minutes=row["duration_min"]) > start for row in rows):
            return True
    return False


@router.get("/api/public/schedule/{token}")
def public_schedule(token: str, request: Request):
    _lim(request, "sched-get")
    with db.conn() as c:
        s = _sched_public(c, token)
        if not s:
            raise HTTPException(404, "Link etibarsızdır")
        slots = json.loads(s["slots_json"])
        now = _utcnow().strftime("%Y-%m-%d %H:%M")
        status = "expired" if (s["expired"] and s["status"] == "open") else s["status"]
        out = {
            "status": status, "vacancy": _vac_title(c, s["vacancy_id"]), "location": s["location"] or "", "note": s["note"] or "",
            "duration_min": s["duration_min"], "tz": TZ_LABEL, "tz_offset_hours": TZ_OFFSET,
            "work": {"days": sorted({int(x) for x in os.getenv("HR_WORK_DAYS", "0,1,2,3,4").split(",") if x.strip().isdigit()}),
                     "start": os.getenv("HR_WORK_START", "09:00"), "end": os.getenv("HR_WORK_END", "18:00"),
                     "lunch": [x.strip() for x in (os.getenv("HR_LUNCH_START", "12:00"), os.getenv("HR_LUNCH_END", "13:00"))] if os.getenv("HR_LUNCH_START", "12:00").strip() and os.getenv("HR_LUNCH_END", "13:00").strip() else None},
            "slots": [{"i": i, "local": _utc_to_local(x), "available": x > now and not _slot_taken(c, s, x)} for i, x in enumerate(slots)],
            "chosen": _utc_to_local(s["chosen_at"]) if s["chosen_at"] else None,
            "final": bool(s["final"]),
            "can_reschedule": status == "open" and not s["final"],
            "reason": s["cancel_reason"] if status in ("declined", "cancelled") else None,
            "lang": s["lang"] or "az",
            "moved_to": None,
        }
        if status in ("declined", "cancelled"):
            newer = c.execute("SELECT token FROM schedules WHERE candidate_id=? AND id>? AND status IN ('open','booked') ORDER BY id DESC LIMIT 1",
                              (s["candidate_id"], s["id"])).fetchone()
            out["moved_to"] = newer["token"] if newer else None
        if s["chosen_at"]:
            out["calendar"] = _cal_links(out["vacancy"], s["chosen_at"], s["duration_min"], s["location"] or "")
    return out


class BookIn(BaseModel):
    slot: int


class ScheduleResponseIn(BaseModel):
    response: str


@router.post("/api/public/schedule/{token}/respond")
def public_schedule_respond(token: str, b: ScheduleResponseIn, request: Request):
    _lim(request, "sched-respond", 10)
    answer = (b.response or "").strip().casefold()
    yes_values = {"yes", "uyğundur", "uygun", "suitable"}
    no_values = {"no", "uyğun deyil", "uygun deyil", "not suitable"}
    if answer not in yes_values | no_values:
        raise HTTPException(400, "Cavab tanınmadı")
    yes = answer in yes_values
    notify = None
    sched_id = None
    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")
        s = _sched_public(c, token, lock=True)
        if not s or s["status"] != "open" or s["expired"]:
            raise HTTPException(409, "Bu link artıq aktiv deyil")
        slots = json.loads(s["slots_json"])
        if len(slots) != 1:
            raise HTTPException(409, "Müsahibə vaxtı etibarlı deyil")
        sched_id = s["id"]
        cand = c.execute("SELECT name FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
        to = _user_mail(c, s["created_by_id"])
        if yes:
            chosen = slots[0]
            if db.using_postgres():
                c.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(?))",
                    ("cvats-interview:" + str(s["created_by_id"]),),
                )
            if chosen <= _utcnow().strftime("%Y-%m-%d %H:%M") or _slot_taken(c, s, chosen):
                raise HTTPException(409, "Bu vaxt artıq mövcud deyil. HR ilə əlaqə saxlayın")
            c.execute("UPDATE schedules SET status='booked', chosen_at=?, booked_at=CURRENT_TIMESTAMP WHERE id=?", (chosen, sched_id))
            durable.queue_calendar(c, calsync.sync_booking, sched_id)
            db.log_event(c, s["candidate_id"], "interview", f"Namizəd müsahibə vaxtını təsdiqlədi: {_utc_to_local(chosen)} ({TZ_LABEL})", actor="namizəd")
            if to:
                notify = ("slot_booked", to[1], {"name": to[0], "vacancy": _vac_title(c, s["vacancy_id"]), "candidate": cand["name"] or f"#{s['candidate_id']}", "when": f"{_utc_to_local(chosen)} ({TZ_LABEL})", "location": s["location"] or "-"})
        elif s["final"]:
            # Son təklifə "uyğun deyil": müsahibə ləğv olunur, namizədə nəzakətli məktub gedir, mərhələ qərarı HR-dadır.
            c.execute("UPDATE schedules SET status='cancelled', cancel_reason='candidate_declined' WHERE id=?", (sched_id,))
            _supersede_schedule_invites(c, s["candidate_id"], token)
            db.log_event(c, s["candidate_id"], "interview", "Namizəd son təklif olunan vaxta \"uyğun deyil\" dedi; müsahibə ləğv edildi. Növbəti addım HR-dadır", actor="namizəd")
            if to:
                notify = ("slot_declined", to[1], {"name": to[0], "vacancy": _vac_title(c, s["vacancy_id"]), "candidate": cand["name"] or f"#{s['candidate_id']}",
                                                   "when": f"{_utc_to_local(slots[0])} ({TZ_LABEL})", "location": s["location"] or "-",
                                                   "request": "Bu SON təklif idi; müsahibə ləğv edildi və namizədə məlumat məktubu göndərildi.\n"})
        else:
            c.execute("UPDATE schedules SET status='declined', cancel_reason='candidate_unavailable' WHERE id=?", (sched_id,))
            db.log_event(c, s["candidate_id"], "interview", "Namizəd təklif olunan müsahibə vaxtının uyğun olmadığını bildirdi; HR-dan son vaxt gözlənilir", actor="namizəd")
            if to:
                notify = ("slot_declined", to[1], {"name": to[0], "vacancy": _vac_title(c, s["vacancy_id"]), "candidate": cand["name"] or f"#{s['candidate_id']}", "when": f"{_utc_to_local(slots[0])} ({TZ_LABEL})", "location": s["location"] or "-"})
    if notify:
        _send(notify[0], notify[1], notify[2], s["candidate_id"])
    if not yes and s["final"]:
        notify_interview_cancelled(s["candidate_id"], slots[0], s["lang"])
    if yes:
        durable.kick()
    return {"ok": True, "response": "yes" if yes else "no"}


@router.post("/api/public/schedule/{token}/book")
def public_book(token: str, b: BookIn, request: Request):
    _lim(request, "sched-book", 15)
    notify = None
    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")  # SQLite-də rezervasiya yazısını seriallaşdır
        s = _sched_public(c, token, lock=True)
        if not s or s["status"] != "open" or s["expired"]:
            raise HTTPException(409, "Bu linkin vaxtı bitib və ya vaxt artıq seçilib")
        slots = json.loads(s["slots_json"])
        if not (0 <= b.slot < len(slots)):
            raise HTTPException(400, "Yanlış seçim")
        chosen = slots[b.slot]
        if db.using_postgres():
            # Eyni slotu fərqli namizədlərdən paralel seçməyə mane olur.
            c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", ("cvats-interview:" + str(s["created_by_id"]),))
        if chosen <= _utcnow().strftime("%Y-%m-%d %H:%M") or _slot_taken(c, s, chosen):
            raise HTTPException(409, "Bu vaxt artıq mövcud deyil. Başqa vaxt seçin və ya HR ilə əlaqə saxlayın")
        sched_id = s["id"]
        c.execute("UPDATE schedules SET status='booked', chosen_at=?, booked_at=CURRENT_TIMESTAMP WHERE id=?", (chosen, s["id"]))
        durable.queue_calendar(c, calsync.sync_booking, sched_id)
        db.log_event(c, s["candidate_id"], "interview", f"Namizəd müsahibə vaxtı seçdi: {_utc_to_local(chosen)} ({TZ_LABEL})", actor="namizəd")
        cand = c.execute("SELECT name FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
        to = _user_mail(c, s["created_by_id"])
        vt = _vac_title(c, s["vacancy_id"])
        if to:
            notify = (to, {"name": to[0], "vacancy": vt, "candidate": (cand["name"] or f"#{s['candidate_id']}"), "when": f"{_utc_to_local(chosen)} ({TZ_LABEL})", "location": s["location"] or "-"})
    if notify:
        _send("slot_booked", notify[0][1], notify[1], s["candidate_id"])
    durable.kick()  # müsahibəçinin qoşulmuş təqvimlərinə hadisə yaz
    return {"ok": True}


def _ics_esc(t: str) -> str:
    return str(t).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _cal_links(title: str, start_utc: str, dur: int, place: str) -> dict:
    from urllib.parse import quote

    st = datetime.strptime(start_utc, "%Y-%m-%d %H:%M")
    en = st + timedelta(minutes=dur)
    f = lambda d: d.strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    g = f"https://calendar.google.com/calendar/render?action=TEMPLATE&text={quote('Müsahibə: ' + title)}&dates={f(st)}/{f(en)}&location={quote(place)}"
    o = (f"https://outlook.live.com/calendar/0/deeplink/compose?subject={quote('Müsahibə: ' + title)}"
         f"&startdt={st.strftime('%Y-%m-%dT%H:%M:%SZ')}&enddt={en.strftime('%Y-%m-%dT%H:%M:%SZ')}&location={quote(place)}")
    return {"google": g, "outlook": o}


@router.get("/api/public/schedule/{token}/ics")
def public_ics(token: str, request: Request):
    _lim(request, "sched-ics")
    with db.conn() as c:
        s = _sched_public(c, token)
        if not s or s["status"] != "booked" or not s["chosen_at"]:
            raise HTTPException(404, "Təsdiqlənmiş müsahibə yoxdur")
        vt = _vac_title(c, s["vacancy_id"])
    st = datetime.strptime(s["chosen_at"], "%Y-%m-%d %H:%M")
    en = st + timedelta(minutes=s["duration_min"])
    f = lambda d: d.strftime("%Y%m%dT%H%M%SZ")  # noqa: E731
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CV ATS//AZ", "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{s['token'][:20]}@cv-ats", f"DTSTAMP:{f(_utcnow())}", f"DTSTART:{f(st)}", f"DTEND:{f(en)}",
             f"SUMMARY:{_ics_esc('Müsahibə: ' + vt)}", f"LOCATION:{_ics_esc(s['location'] or '')}",
             f"DESCRIPTION:{_ics_esc(s['note'] or '')}", "END:VEVENT", "END:VCALENDAR"]
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="interview.ics"'})


# ================================================================ scorecard
def criteria_names(c, vid: int) -> list[str]:
    v = c.execute("SELECT criteria_json FROM vacancies WHERE id=?", (vid,)).fetchone()
    names = []
    if v:
        cr = json.loads(v["criteria_json"] or "{}")
        names = [x["name"] for x in cr.get("must_have", []) if x.get("name")] + [x["name"] for x in cr.get("scored", []) if x.get("name")]
    return list(dict.fromkeys(names + SOFT_CRITERIA))


def _cards(c, cid: int) -> list[dict]:
    out = []
    for r in c.execute("SELECT * FROM scorecards WHERE candidate_id=? ORDER BY id", (cid,)):
        sc = json.loads(r["scores_json"])
        vals = list(sc.values())
        out.append({"id": r["id"], "user_id": r["user_id"], "username": r["username"], "scores": sc, "recommendation": r["recommendation"],
                    "comment": r["comment"] or "", "notes": json.loads(r["notes_json"] or "{}"),
                    "avg": round(sum(vals) / len(vals), 2) if vals else None, "updated_at": r["updated_at"]})
    return out


def _summary(cards: list[dict]) -> dict:
    per: dict[str, list[int]] = {}
    for cd in cards:
        for k, v in cd["scores"].items():
            per.setdefault(k, []).append(v)
    allv = [v for vs in per.values() for v in vs]
    return {"per": {k: round(sum(v) / len(v), 2) for k, v in per.items()}, "overall": round(sum(allv) / len(allv), 2) if allv else None,
            "recs": dict(Counter(cd["recommendation"] for cd in cards)), "count": len(cards)}


class ScoreIn(BaseModel):
    scores: dict[str, int]
    recommendation: str
    comment: str = ""
    notes: dict[str, str] = {}  # R3: hər meyar altında "niyə belə qiymət verdim" qeydi


@router.put("/api/candidates/{cid}/scorecard")
def put_scorecard(cid: int, b: ScoreIn, request: Request):
    m = _m()
    r, u = m.get_candidate_row(cid), request.state.user
    if b.recommendation not in REC:
        raise HTTPException(400, "Tövsiyə seçin")
    with db.conn() as c:
        names = criteria_names(c, r["vacancy_id"])
        if not b.scores or any(k not in names or not (1 <= v <= 5) for k, v in b.scores.items()):
            raise HTTPException(400, "Ən azı bir meyar üzrə 1-5 bal verin (yalnız siyahıdakı meyarlar)")
        vals = list(b.scores.values())
        if any(k not in names for k in b.notes):
            raise HTTPException(400, "Qeyd yalnız siyahıdakı meyarlar üçün yazıla bilər")
        notes = {k: " ".join(str(v).split())[:1000] for k, v in b.notes.items() if str(v).strip()}
        c.execute(
            "INSERT INTO scorecards(candidate_id, user_id, username, scores_json, recommendation, comment, notes_json) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(candidate_id, user_id) DO UPDATE SET scores_json=excluded.scores_json, recommendation=excluded.recommendation, "
            "comment=excluded.comment, notes_json=excluded.notes_json, username=excluded.username, updated_at=CURRENT_TIMESTAMP",
            (cid, u["id"], u["username"], json.dumps(b.scores, ensure_ascii=False), b.recommendation, b.comment.strip()[:2000],
             json.dumps(notes, ensure_ascii=False)),
        )
        db.log_event(c, cid, "interview", f"Scorecard: orta {sum(vals) / len(vals):.1f}, tövsiyə: {REC[b.recommendation]}", actor=m.actor(request))
    return {"ok": True}


# ================================================================ status izləmə
def ensure_track(c, cid: int) -> str:
    r = c.execute("SELECT track_token FROM candidates WHERE id=?", (cid,)).fetchone()
    if r and r["track_token"]:
        return r["track_token"]
    t = secrets.token_urlsafe(18)
    c.execute("UPDATE candidates SET track_token=? WHERE id=?", (t, cid))
    return t


@router.get("/api/public/status/{token}")
def public_status(token: str, request: Request):
    _lim(request, "status-get", 60)
    with db.conn() as c:
        r = c.execute("SELECT id, vacancy_id, stage, created_at FROM candidates WHERE track_token=? AND track_token<>''", (token[:100],)).fetchone()
        if not r:
            raise HTTPException(404, "Link etibarsızdır")
        sch = c.execute("SELECT token, status, chosen_at, location FROM schedules WHERE candidate_id=? AND status IN ('open','booked') ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        last = c.execute("SELECT created_at FROM history WHERE candidate_id=? AND event='stage' ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        vt = _vac_title(c, r["vacancy_id"])
    closed = r["stage"] in ("Rejected", "Withdrawn")
    idx = next((i for i, (k, _) in enumerate(STEPS) if k == r["stage"]), 0)
    out = {"vacancy": vt, "closed": closed, "steps": [{"label": lb, "state": "done" if i < idx else ("current" if i == idx and not closed else "todo")} for i, (_, lb) in enumerate(STEPS)],
           "updated": (last["created_at"] if last else r["created_at"])[:10]}
    if sch and not closed:
        out["schedule"] = {"status": sch["status"], "link": f"/schedule.html?token={sch['token']}"} if sch["status"] == "open" else {"status": "booked", "when": _utc_to_local(sch["chosen_at"]) + f" ({TZ_LABEL})", "location": sch["location"] or ""}
    return out


# ================================================================ iş təklifi cavabı
class OfferResponseIn(BaseModel):
    response: str


def _offer_public(c, token: str, lock: bool = False):
    token_hash = hashlib.sha256(token[:200].encode("utf-8")).hexdigest()
    sql = (
        "SELECT o.*, ca.vacancy_id, ca.name AS candidate_name "
        "FROM offer_responses o JOIN candidates ca ON ca.id=o.candidate_id "
        "WHERE o.token_hash=?"
    )
    if lock and db.using_postgres():
        sql += " FOR UPDATE OF o"
    return c.execute(sql, (token_hash,)).fetchone()


@router.get("/api/public/offer/{token}")
def public_offer(token: str, request: Request):
    _lim(request, "offer-get", 30)
    with db.conn() as c:
        row = _offer_public(c, token)
        if not row:
            raise HTTPException(404, "Link etibarsızdır")

        status = row["status"]
        deadline = datetime.strptime(row["deadline_at"], "%Y-%m-%d %H:%M:%S")
        if status == "pending" and deadline <= _utcnow():
            c.execute(
                "UPDATE offer_responses SET status='expired' "
                "WHERE id=? AND status='pending'",
                (row["id"],),
            )
            status = "expired"

        return {
            "status": status,
            "lang": row["lang"],
            "vacancy": _vac_title(c, row["vacancy_id"]),
            "offer_when": row["offer_when"],
            "offer_location": row["offer_location"],
            "deadline_at": (
                deadline + timedelta(hours=TZ_OFFSET)
            ).strftime("%Y-%m-%d %H:%M"),
        }


@router.post("/api/public/offer/{token}/respond")
def public_offer_respond(token: str, b: OfferResponseIn, request: Request):
    _lim(request, "offer-respond", 10)
    answer = (b.response or "").strip().casefold()
    if answer not in {"accept", "decline"}:
        raise HTTPException(400, "Cavab tanınmadı")

    notify = None
    expired = False
    new_status = None

    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")

        row = _offer_public(c, token, lock=True)
        if not row or row["status"] != "pending":
            raise HTTPException(409, "Bu təklif linki artıq aktiv deyil")

        deadline = datetime.strptime(row["deadline_at"], "%Y-%m-%d %H:%M:%S")

        if deadline <= _utcnow():
            c.execute(
                "UPDATE offer_responses SET status='expired' "
                "WHERE id=? AND status='pending'",
                (row["id"],),
            )
            expired = True
        else:
            new_status = "accepted" if answer == "accept" else "declined"
            cur = c.execute(
                "UPDATE offer_responses SET status=?, responded_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='pending'",
                (new_status, row["id"]),
            )
            if cur.rowcount != 1:
                raise HTTPException(409, "Bu təklif artıq cavablandırılıb")

            db.log_event(
                c,
                row["candidate_id"],
                "offer_response",
                "Namizəd iş təklifinə cavab verdi: "
                + ("qəbul" if answer == "accept" else "imtina"),
                actor="namizəd",
            )

            if answer == "accept":
                c.execute("UPDATE candidates SET stage='Accepted' WHERE id=? AND stage='Offer'", (row["candidate_id"],))
                db.log_event(c, row["candidate_id"], "stage", "Offer → Accepted", actor="namizəd")
            hr = _user_mail(c, row["created_by_id"])
            if hr:
                notify = (
                    "offer_response_accepted" if answer == "accept"
                    else "offer_response_declined",
                    hr[1],
                    {
                        "name": hr[0],
                        "candidate": row["candidate_name"] or f"#{row['candidate_id']}",
                        "vacancy": _vac_title(c, row["vacancy_id"]),
                        "decision": (
                            "təklifi qəbul etdi" if answer == "accept"
                            else "təklifdən imtina etdi"
                        ),
                        "when": row["offer_when"],
                        "location": row["offer_location"],
                    },
                )

    if expired:
        raise HTTPException(409, "Cavab müddəti bitib")

    if notify:
        _send(notify[0], notify[1], notify[2], row["candidate_id"])

    return {"ok": True, "status": new_status}


def _current_stage_event(c, cid: int, stage: str, event_id):
    """Namizədi kilidləyir və əməliyyatın aktuallığını yoxlayır."""
    if not db.using_postgres():
        c.execute("BEGIN IMMEDIATE")

    sql = "SELECT * FROM candidates WHERE id=?"
    if db.using_postgres():
        sql += " FOR UPDATE"

    row = c.execute(sql, (cid,)).fetchone()
    if not row or row["stage"] != stage:
        return None

    latest = c.execute(
        "SELECT id FROM history WHERE candidate_id=? "
        "AND event='stage' ORDER BY id DESC LIMIT 1",
        (cid,),
    ).fetchone()

    if not latest or latest["id"] != event_id:
        return None

    return row


MAIL_REASONS = {"skipped": "göndərilmədi", "invalid_email": "email ünvanı yoxdur/yanlışdır", "limited": "göndəriş limiti", "failed": "xəta"}


def on_stage_change(cid: int, new: str, who: str, base: str, offer: dict | None = None) -> str:
    """Qaytarılan sətir `.detail` atributu ilə real səbəbi daşıyır və sənədləşir (namizəd tarixçəsi)."""
    res = _on_stage_change(cid, new, who, base, offer)
    detail = getattr(res, "detail", "")
    if new in ("Offer", "Rejected") and res != "sent":
        try:
            with db.conn() as c:
                db.log_event(c, cid, "email", f"{new} məktubu GÖNDƏRİLMƏDİ ({res}): {detail or MAIL_REASONS.get(str(res), '')}"[:300], actor="sistem")
        except Exception:
            logging.exception("mail reason log")
    return res


def _on_stage_change(cid: int, new: str, who: str, base: str, offer: dict | None = None) -> str:
    """Nəticə mərhələlərində məktub göndərir; digər mərhələlərdə status qaralaması yaradır."""
    event_id = (offer or {}).get("stage_event_id")
    try:
        with db.conn() as c:
            r = _current_stage_event(c, cid, new, event_id)
            if not r:
                return "skipped"
            if not mailer.valid_email(r["email"] or ""):
                return mailer.Outcome("invalid_email", mailer.SKIP_REASONS["bad_email"])
            name = r["name"] or ""
            vacancy = _vac_title(c, r["vacancy_id"])

        if new == "Withdrawn" or (offer or {}).get("suppress_mail"):
            return "skipped"  # namizədə ayrıca "interview_no_overlap" məktubu gedir; əlavə status qaralaması yaranmır

        if new == "Rejected":
            return mailer.send_system(
                "candidate_rejected", r["email"],
                {"name": name, "vacancy": vacancy},
                lang=(offer or {}).get("lang"), candidate_id=cid,
            )

        if new == "Offer":
            offer = offer or {}
            when = str(offer.get("offer_when") or "").strip()
            location = mailer.clean_line(offer.get("offer_location") or "", 300)
            deadline = str(offer.get("offer_deadline") or "").strip()

            if not (when and location and deadline):
                return mailer.Outcome("skipped", "Təklif tarixi, ünvan və ya cavab müddəti boşdur")

            try:
                datetime.strptime(when, "%Y-%m-%d %H:%M")
                deadline_local = datetime.strptime(deadline, "%Y-%m-%d %H:%M")
            except ValueError:
                return mailer.Outcome("skipped", "Tarix formatı YYYY-MM-DD HH:MM deyil")

            deadline_utc = deadline_local - timedelta(hours=TZ_OFFSET)
            if deadline_utc <= _utcnow():
                return mailer.Outcome("skipped", "Cavab müddəti artıq keçib")

            lang = "en" if str(offer.get("lang") or "").lower().startswith("en") else "az"
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

            with db.conn() as c:
                if not _current_stage_event(c, cid, new, event_id):
                    return mailer.Outcome("skipped", "Mərhələ bu arada dəyişib")

                c.execute(
                    "UPDATE offer_responses SET status='superseded' "
                    "WHERE candidate_id=? AND status='pending'",
                    (cid,),
                )
                c.execute(
                    "INSERT INTO offer_responses "
                    "(candidate_id, token_hash, status, lang, offer_when, "
                    "offer_location, deadline_at, created_by_id) "
                    "VALUES(?, ?, 'pending', ?, ?, ?, ?, ?)",
                    (
                        cid, token_hash, lang, when, location,
                        deadline_utc.strftime("%Y-%m-%d %H:%M:%S"),
                        offer.get("created_by_id"),
                    ),
                )

            link = f"{base.rstrip('/')}/offer.html?token={raw_token}"

            if lang == "en":
                subject = f"{vacancy}: congratulations — job offer"
                body = (
                    f"Hello {name},\n\n"
                    "Congratulations! You have successfully passed the interview "
                    "and we are pleased to make you an offer.\n"
                    f"Date/time: {when} ({TZ_LABEL})\n"
                    f"Location: {location}\n"
                    f"Please respond by {deadline} ({TZ_LABEL}):\n"
                    f"Please open this link to accept or decline the offer: {link}\n\n"
                    f"Best regards,\n{mailer.company()} HR team"
                )
            else:
                subject = f"{vacancy}: müsahibədən uğurla keçdiniz — iş təklifi"
                body = (
                    f"Salam {name},\n\n"
                    "Müsahibədən uğurla keçdiniz, təbrik edirik! "
                    "Sizə iş təklifi etməkdən məmnunuq.\n"
                    f"Tarix/saat: {when} ({TZ_LABEL})\n"
                    f"Ünvan: {location}\n"
                    f"Xahiş edirik {deadline} ({TZ_LABEL}) tarixinədək cavab verin:\n"
                    f"Təklifi qəbul etmək və ya imtina etmək üçün bu linki açın: {link}\n\n"
                    f"Hörmətlə,\n{mailer.company()} HR komandası"
                )

            return mailer.send_custom_system(
                "candidate_offer", r["email"], subject, body, candidate_id=cid
            )

        if os.getenv("AUTO_STATUS_DRAFTS", "1") == "0" or new not in STAGE_TEXT:
            return "skipped"

        with db.conn() as c:
            if not _current_stage_event(c, cid, new, event_id):
                return "skipped"

            link = f"{base}/status.html?token={ensure_track(c, cid)}"
            c.execute(
                "DELETE FROM outbox WHERE candidate_id=? "
                "AND kind='status_update' AND status='draft'",
                (cid,),
            )
            subject, body = mailer.render(
                "status_update", None,
                {
                    "name": name, "vacancy": vacancy,
                    "stage_text": STAGE_TEXT[new],
                    "link": link, "company": mailer.company(),
                },
            )
            mailer.create_draft(c, cid, "status_update", r["email"], subject, body, who)
        return "draft"

    except Exception as exc:
        # Bildiriş xətası namizədin mərhələ dəyişikliyini geri çevirməməlidir, amma səbəb itməsin.
        logging.exception("on_stage_change %s %s", cid, new)
        return mailer.Outcome("failed", f"Daxili xəta: {type(exc).__name__}: {mailer.clean_line(exc, 150)}")


class ResendIn(BaseModel):
    offer_deadline: str = ""   # YYYY-MM-DD HH:MM (şirkət vaxtı); köhnəsi keçibsə yenisi lazımdır


@router.post("/api/candidates/{cid}/resend-result-email")
def resend_result_email(cid: int, b: ResendIn, request: Request):
    """Offer/Rejected məktubu getməyibsə, mərhələni dəyişmədən yenidən göndərir.
    Offer üçün yeni birdəfəlik link yaranır, köhnə link ləğv olunur."""
    _staff(request)
    m = _m()
    who = m.actor(request)
    row = m.get_candidate_row(cid)
    if row["stage"] not in ("Offer", "Rejected"):
        raise HTTPException(400, "Yalnız Offer və ya Rejected mərhələsindəki namizəd üçün")
    with db.conn() as c:
        ev = c.execute("SELECT id FROM history WHERE candidate_id=? AND event='stage' ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        if c.execute("SELECT 1 FROM outbox WHERE candidate_id=? AND status='sending' AND COALESCE(state_at,0) > ?", (cid, __import__("time").time() - 600)).fetchone():
            raise HTTPException(409, "Məktub hazırda göndərilir, bir az gözləyin")
        offer = {"stage_event_id": ev["id"] if ev else None, "created_by_id": request.state.user.get("id")}
        if row["stage"] == "Offer":
            o = c.execute("SELECT * FROM offer_responses WHERE candidate_id=? AND status IN ('pending','superseded') ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
            if not o:
                raise HTTPException(400, "Təklif məlumatı tapılmadı: mərhələni yenidən Offer edin")
            deadline = b.offer_deadline.strip() or _utc_to_local(o["deadline_at"][:16])
            try:
                dl = datetime.strptime(deadline, "%Y-%m-%d %H:%M")
            except ValueError:
                raise HTTPException(400, "Tarix formatı YYYY-MM-DD HH:MM olmalıdır")
            if dl - timedelta(hours=TZ_OFFSET) <= _utcnow():
                raise HTTPException(400, "Cavab müddəti keçib: yeni son tarix yazın (offer_deadline)")
            offer.update(offer_when=o["offer_when"], offer_location=o["offer_location"], offer_deadline=deadline, lang=o["lang"])
    res = on_stage_change(cid, row["stage"], who, _base(request), offer)
    with db.conn() as c:
        db.log_event(c, cid, "email", f"Nəticə məktubu əl ilə təkrar göndərildi: {res}", actor=who)
    return {"ok": res == "sent", "mail_status": str(res), "mail_detail": getattr(res, "detail", "")}


# ================================================================ təsdiq sorğuları (hiring manager)
class ApprIn(BaseModel):
    assignee_id: int
    kind: str = "general"
    note: str = ""


class DecideIn(BaseModel):
    decision: str
    comment: str = ""


@router.get("/api/approvers")
def approvers(request: Request):
    _staff(request)
    with db.conn() as c:
        return [{"id": r["id"], "name": r["display_name"] or r["username"], "role": r["role"]} for r in c.execute("SELECT id, username, display_name, role FROM users WHERE active=1 ORDER BY username")]


@router.post("/api/candidates/{cid}/approvals")
def request_approval(cid: int, b: ApprIn, request: Request):
    _staff(request)
    m = _m()
    r, u = m.get_candidate_row(cid), request.state.user
    if b.kind not in NEW_APPR_KINDS:
        raise HTTPException(400, "Yanlış növ")
    who = m.actor(request)
    with db.conn() as c:
        a = c.execute("SELECT id, username, display_name FROM users WHERE id=? AND active=1", (b.assignee_id,)).fetchone()
        if not a:
            raise HTTPException(400, "İstifadəçi tapılmadı")
        if c.execute("SELECT 1 FROM approvals WHERE candidate_id=? AND assignee_id=? AND kind=? AND status='pending'", (cid, a["id"], b.kind)).fetchone():
            raise HTTPException(400, "Bu istifadəçidən eyni növ təsdiq artıq gözlənilir")
        c.execute(
            "INSERT INTO approvals(candidate_id, vacancy_id, requested_by, requested_by_id, assignee_id, assignee_name, kind, note) VALUES(?,?,?,?,?,?,?,?)",
            (cid, r["vacancy_id"], who, u["id"], a["id"], a["display_name"] or a["username"], b.kind, b.note.strip()[:500]),
        )
        db.log_event(c, cid, "approval", f"Təsdiq istənildi: {a['display_name'] or a['username']} ({APPR_KINDS[b.kind]})", actor=who)
        to, vt = _user_mail(c, a["id"]), _vac_title(c, r["vacancy_id"])
    if to:
        _send("approval_request", to[1], {"name": to[0], "requester": who, "vacancy": vt, "candidate": r["name"] or f"#{cid}", "kind": APPR_KINDS[b.kind],
                                           "note": (b.note.strip()[:500] + "\n\n") if b.note.strip() else "", "link": _base(request)})
    return {"ok": True}


@router.get("/api/approvals/mine")
def my_approvals(request: Request, status: str = "pending"):
    u = request.state.user
    q = ("SELECT a.*, ca.name AS cname, ca.total, v.title AS vtitle FROM approvals a JOIN candidates ca ON ca.id=a.candidate_id "
         "JOIN vacancies v ON v.id=a.vacancy_id WHERE a.assignee_id=?")
    args = [u["id"]]
    if status in ("pending", "approved", "rejected"):
        q += " AND a.status=?"
        args.append(status)
    with db.conn() as c:
        rows = c.execute(q + " ORDER BY a.id DESC LIMIT 100", args).fetchall()
    return [{**{k: r[k] for k in ("id", "candidate_id", "vacancy_id", "requested_by", "kind", "note", "status", "comment", "created_at", "decided_at", "cname", "total", "vtitle")}, "kind_az": APPR_KINDS.get(r["kind"], r["kind"])} for r in rows]


@router.get("/api/approvals/count")
def approvals_count(request: Request):
    with db.conn() as c:
        return {"pending": c.execute("SELECT COUNT(*) n FROM approvals WHERE assignee_id=? AND status='pending'", (request.state.user["id"],)).fetchone()["n"]}


@router.post("/api/approvals/{aid}/decide")
def decide(aid: int, b: DecideIn, request: Request):
    if b.decision not in ("approved", "rejected"):
        raise HTTPException(400, "Qərar yanlışdır")
    u, who = request.state.user, _m().actor(request)
    with db.conn() as c:
        a = c.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        if not a or (a["assignee_id"] != u["id"] and u["role"] != "admin"):
            raise HTTPException(404, "Sorğu tapılmadı")
        cur = c.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=CURRENT_TIMESTAMP, comment=? WHERE id=? AND status='pending'", (b.decision, who, b.comment.strip()[:500], aid))
        if not cur.rowcount:
            raise HTTPException(409, "Bu sorğuya artıq cavab verilib")
        res = "təsdiqləndi" if b.decision == "approved" else "rədd edildi"
        db.log_event(c, a["candidate_id"], "approval", f"{APPR_KINDS.get(a['kind'], a['kind'])}: {res}" + (f" ({b.comment.strip()[:120]})" if b.comment.strip() else ""), actor=who)
        cand = c.execute("SELECT name FROM candidates WHERE id=?", (a["candidate_id"],)).fetchone()
        to, vt = _user_mail(c, a["requested_by_id"]), _vac_title(c, a["vacancy_id"])
    if to:
        _send("approval_result", to[1], {"name": to[0], "decider": who, "vacancy": vt, "candidate": (cand["name"] if cand and cand["name"] else f"#{a['candidate_id']}"), "decision": res,
                                          "note": b.comment.strip()[:500]})
    return {"ok": True}


def _evaluation(c, cid: int, cards: list[dict]) -> dict:
    """Müsahibənin ümumi qiyməti: scorecard ortalaması (1–5 → 0–100) və sual balları (0–100) bərabər çəki ilə.
    Yalnız mövcud hissələr hesablanır; heç biri yoxdursa ümumi bal yoxdur. Qərarı HR verir."""
    sc = [x["avg"] for x in cards if x.get("avg") is not None]
    sc_pct = round(sum(sc) / len(sc) * 20, 1) if sc else None
    r = c.execute("SELECT interview_result_json, interview_json FROM candidates WHERE id=?", (cid,)).fetchone()
    res = json.loads((r["interview_result_json"] if r else None) or "{}")
    q_pct = res.get("total") if isinstance(res.get("total"), (int, float)) else None
    if q_pct is None and r:
        # rəsmi hesablama hələ aparılmayıb: HR-ın suallara yazdığı balların çəkili ortası
        qs = [q for q in json.loads(r["interview_json"] or "[]") if isinstance(q.get("score"), int)]
        if qs:
            w = sum(max(1, int(q.get("weight") or 1)) for q in qs)
            q_pct = round(sum(q["score"] * max(1, int(q.get("weight") or 1)) for q in qs) / w, 1)
    parts = [x for x in (sc_pct, q_pct) if x is not None]
    return {"scorecard_pct": sc_pct, "scorecard_count": len(sc), "questions_pct": q_pct, "attendance": res.get("attendance"),
            "combined": round(sum(parts) / len(parts), 1) if parts else None}


# ================================================================ bir sorğuda namizədin əlavə məlumatı (müsahibə, scorecard, təsdiq)
@router.get("/api/candidates/{cid}/extras")
def extras(cid: int, request: Request):
    r, u = _m().get_candidate_row(cid), request.state.user
    staff = u["role"] in ("admin", "hr")
    with db.conn() as c:
        names = criteria_names(c, r["vacancy_id"])
        cards = _cards(c, cid)
        mine = next((x for x in cards if x["user_id"] == u["id"]), None)
        visible = cards if (staff or mine) else []
        scheds = []
        for s in c.execute("SELECT * FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 5", (cid,)):
            st = "expired" if s["status"] == "open" and s["expires_at"] < _utcnow().strftime("%Y-%m-%d %H:%M:%S") else s["status"]
            reason = "expired" if st == "expired" else s["cancel_reason"]
            scheds.append({"id": s["id"], "status": st, "slots": [_utc_to_local(x) for x in json.loads(s["slots_json"])], "chosen": _utc_to_local(s["chosen_at"]) if s["chosen_at"] else None,
                           "location": s["location"] or "", "created_by": s["created_by"], "created_at": s["created_at"],
                           "final": bool(s["final"]), "reason": reason, "reason_az": CANCEL_REASON_AZ.get(reason or "", ""),
                           "requested": _utc_to_local(s["reschedule_at"]) if s["reschedule_at"] else None, "candidate_note": s["reschedule_note"] or "",
                           "interviewers": panel_names(c, s["id"], s["created_by_id"])})
        appr = [dict(a) for a in c.execute("SELECT id, kind, note, status, requested_by, assignee_name, decided_by, decided_at, comment, created_at FROM approvals WHERE candidate_id=? ORDER BY id DESC", (cid,))]
        track = f"{_base(request)}/status.html?token={ensure_track(c, cid)}" if staff else None
        evaluation = _evaluation(c, cid, visible)
    return {"criteria": names, "cards": visible, "mine": mine, "hidden_others": (not staff and not mine and len(cards) > 0), "summary": _summary(visible) if visible else None,
            "recs": REC, "schedules": scheds, "tz": TZ_LABEL, "approvals": [{**a, "kind_az": APPR_KINDS.get(a["kind"], a["kind"])} for a in appr], "approvers_kinds": NEW_APPR_KINDS, "track_link": track,
            "evaluation": evaluation}


# ================================================================ vakansiya şablonları və namizəd köçürmə
class TplIn(BaseModel):
    vacancy_id: int
    name: str


class UseTpl(BaseModel):
    title: str = ""


@router.get("/api/vacancy-templates")
def list_templates():
    with db.conn() as c:
        rows = c.execute("SELECT id, name, description, criteria_json, created_by, created_at FROM vacancy_templates ORDER BY name").fetchall()
    out = []
    for r in rows:
        cr = json.loads(r["criteria_json"])
        out.append({"id": r["id"], "name": r["name"], "description": r["description"] or "", "must": len(cr.get("must_have", [])), "scored": len(cr.get("scored", [])), "created_by": r["created_by"]})
    return out


@router.post("/api/vacancy-templates")
def save_template(b: TplIn, request: Request):
    _staff(request)
    name = b.name.strip()[:80]
    if not name:
        raise HTTPException(400, "Şablonun adını yazın")
    with db.conn() as c:
        v = c.execute("SELECT description, criteria_json FROM vacancies WHERE id=?", (b.vacancy_id,)).fetchone()
        if not v:
            raise HTTPException(404, "Vakansiya tapılmadı")
        tid = c.execute("INSERT INTO vacancy_templates(name, description, criteria_json, created_by) VALUES(?,?,?,?)", (name, v["description"], v["criteria_json"], _m().actor(request))).lastrowid
    return {"id": tid}


@router.delete("/api/vacancy-templates/{tid}")
def delete_template(tid: int, request: Request):
    _staff(request)
    with db.conn() as c:
        c.execute("DELETE FROM vacancy_templates WHERE id=?", (tid,))
    return {"ok": True}


@router.post("/api/vacancy-templates/{tid}/use")
def use_template(tid: int, b: UseTpl, request: Request):
    _staff(request)
    m = _m()
    with db.conn() as c:
        t = c.execute("SELECT * FROM vacancy_templates WHERE id=?", (tid,)).fetchone()
    if not t:
        raise HTTPException(404, "Şablon tapılmadı")
    return m.create_vacancy(m.VacancyIn(title=(b.title.strip() or t["name"]), description=t["description"] or "", criteria=json.loads(t["criteria_json"])))


class MoveIn(BaseModel):
    ids: list[int]
    vacancy_id: int
    rescore: bool = True


@router.post("/api/candidates/move")
def move_candidates(b: MoveIn, request: Request):
    _staff(request)
    m = _m()
    who = m.actor(request)
    moved, skipped = [], []
    with db.conn() as c:
        tv = c.execute("SELECT id, title FROM vacancies WHERE id=?", (b.vacancy_id,)).fetchone()
        if not tv:
            raise HTTPException(404, "Hədəf vakansiya tapılmadı")
        for cid in b.ids[:200]:
            r = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
            if not r:
                continue
            if r["vacancy_id"] == tv["id"]:
                skipped.append({"id": cid, "reason": "Artıq bu vakansiyadadır"})
                continue
            if r["file_hash"] and c.execute("SELECT 1 FROM candidates WHERE vacancy_id=? AND file_hash=?", (tv["id"], r["file_hash"])).fetchone():
                skipped.append({"id": cid, "reason": "Bu CV hədəf vakansiyada artıq var"})
                continue
            old = _vac_title(c, r["vacancy_id"])
            c.execute("UPDATE candidates SET vacancy_id=?, interview_json=NULL WHERE id=?", (tv["id"], cid))
            c.execute("UPDATE approvals SET status='cancelled' WHERE candidate_id=? AND status='pending'", (cid,))
            old_links = c.execute(
                "SELECT token FROM schedules WHERE candidate_id=? AND status='open'",
                (cid,),
            ).fetchall()

            c.execute("UPDATE schedules SET status='cancelled' WHERE candidate_id=? AND status='open'", (cid,))

            for old_link in old_links:
                _supersede_schedule_invites(c, cid, old_link["token"])
            db.log_event(c, cid, "moved", f"Vakansiya dəyişdi: {old} → {tv['title']}", actor=who)
            moved.append(cid)
    if b.rescore:
        for cid in moved:
            m.executor.submit(m.process_candidate, cid, True, who)
    return {"moved": moved, "skipped": skipped}


# ================================================================ ZIP ilə kütləvi CV idxalı
@router.post("/api/vacancies/{vid}/import-zip")
def import_zip(vid: int, request: Request, file: UploadFile = File(...), crossborder: str = Form("")):
    _staff(request)
    m = _m()
    m.get_vacancy(vid)
    data = file.file.read(MAX_ZIP_MB * 1024 * 1024 + 1)
    if len(data) > MAX_ZIP_MB * 1024 * 1024:
        raise HTTPException(400, f"ZIP {MAX_ZIP_MB} MB-dan böyükdür")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HTTPException(400, "Bu, düzgün ZIP faylı deyil")
    results, total, who = [], 0, m.actor(request)
    authorized = crossborder.lower() in ("1", "true", "on", "yes")
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > 300:
        raise HTTPException(400, "ZIP-də 300-dən çox fayl var, hissələrə bölün")
    limit = m.MAX_FILE_MB * 1024 * 1024
    for info in infos:
        name = os.path.basename(info.filename.replace("\\", "/"))
        if not name or name.startswith(".") or "__MACOSX" in info.filename:
            continue
        if os.path.splitext(name)[1].lower() not in m.ALLOWED_EXT:
            results.append({"filename": name, "status": "skipped", "error": "Dəstəklənməyən format"})
            continue
        total += info.file_size
        if info.file_size > limit or total > 400 * 1024 * 1024:
            results.append({"filename": name, "status": "skipped", "error": "Fayl çox böyükdür"})
            continue
        with zf.open(info) as fh:
            blob = fh.read(limit + 1)
        results.append(m.ingest_file(vid, name, blob, "hr", who, crossborder=authorized))
    return {"queued": sum(1 for r in results if r.get("status") == "queued"),
            "manual_review": sum(1 for r in results if r.get("status") == "manual_review"), "results": results}
