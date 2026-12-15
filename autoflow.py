"""Stage 9 avtomatlaşdırma: boş vaxt seçimi, avtomatik dəvət və müsahibə nəticəsinə görə mərhələ keçidi.

Qeyd: bütün avtomatik hərəkətlər tarixçədə "sistem (avtomatik)" adı ilə yazılır, HR istənilən mərhələni əllə dəyişə bilər.
Hər avtomatika .env ilə söndürülə bilər (AUTO_PLAN, AUTO_DECISIONS, AUTO_RESCHEDULE).
"""
import json
import logging
import os
import time
from datetime import datetime, time as dtime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import calsync
import db
import durable
import hiring
import mailer

router = APIRouter()
log = logging.getLogger("cvats.autoflow")
SYSTEM_ACTOR = "sistem (avtomatik)"


def enabled(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip() == "1"


def _now_local() -> datetime:
    return hiring._utcnow() + timedelta(hours=hiring.TZ_OFFSET)


# ------------------------------------------------------------------ HR və boş vaxt
def hr_user() -> dict | None:
    """Avtomatik müsahibəni aparacaq HR: AUTO_HR_USERNAME, yoxsa təqvimi qoşulmuş ilk aktiv HR/admin."""
    name = os.getenv("AUTO_HR_USERNAME", "").strip()
    with db.conn() as c:
        r = c.execute("SELECT id, username FROM users WHERE lower(username)=lower(?) AND active=1 AND role IN ('admin','hr')", (name,)).fetchone() if name else None
        if not r:
            r = c.execute(
                "SELECT u.id, u.username FROM users u JOIN calendar_links l ON l.user_id=u.id "
                "WHERE u.active=1 AND u.role IN ('admin','hr') ORDER BY u.id LIMIT 1"
            ).fetchone()
        if not r:
            r = c.execute("SELECT id, username FROM users WHERE active=1 AND role IN ('admin','hr') ORDER BY id LIMIT 1").fetchone()
    return {"id": r["id"], "username": r["username"]} if r else None


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int((os.getenv(name, "") or "").strip() or default)
    except ValueError:
        v = default
    return max(lo, min(hi, v))


def _buffer() -> timedelta:
    """Müsahibələr arasında HR üçün fasilə (HR_BUFFER_MIN, standart 0 = söndürülüb)."""
    return timedelta(minutes=_env_int("HR_BUFFER_MIN", 0, 0, 120))


def _held_raw(uid: int) -> list[tuple[datetime, datetime]]:
    """Bu HR-ın artıq tutduğu (açıq dəvət və ya təsdiqlənmiş) UTC aralıqları, fasiləsiz."""
    out = []
    with db.conn() as c:
        rows = c.execute(
            "SELECT s.status, s.chosen_at, s.slots_json, s.duration_min FROM schedules s "
            "WHERE (s.status='booked' OR (s.status='open' AND s.expires_at>datetime('now'))) AND ("
            "EXISTS(SELECT 1 FROM schedule_interviewers si WHERE si.schedule_id=s.id AND si.user_id=?) OR "
            "(s.created_by_id=? AND NOT EXISTS(SELECT 1 FROM schedule_interviewers sj WHERE sj.schedule_id=s.id)))", (uid, uid)
        ).fetchall()
    for r in rows:
        when = r["chosen_at"] or (json.loads(r["slots_json"] or "[]") or [None])[0]
        if not when:
            continue
        start = datetime.strptime(when, "%Y-%m-%d %H:%M")
        out.append((start, start + timedelta(minutes=r["duration_min"])))
    return out


def _held_intervals(uid: int) -> list[tuple[datetime, datetime]]:
    """Tutulmuş aralıqlar; HR_BUFFER_MIN varsa hər iki tərəfdən genişləndirilir (müsahibələr arası fasilə)."""
    buf = _buffer()
    return [(a - buf, b + buf) for a, b in _held_raw(uid)]


def is_free(uid: int, local_start: datetime, minutes: int, held=None, uids=None) -> bool:
    """İş saatları + digər müsahibələr + qoşulmuş təqvim. Təqvim yoxlanmasa (xəta) bağlı sayılır (fail closed).
    uids: panel müsahibədə bütün müsahibəçilər boş olmalıdır."""
    from workhours import validate
    try:
        validate(local_start, minutes)
    except HTTPException:
        return False
    utc = local_start - timedelta(hours=hiring.TZ_OFFSET)
    if utc <= hiring._utcnow() + timedelta(hours=int(os.getenv("AUTO_SLOT_LEAD_HOURS", "4"))):
        return False
    end = utc + timedelta(minutes=minutes)
    people = list(uids or [uid])
    if held is None:
        held = [iv for u in people for iv in _held_intervals(u)]
    for a, b in held:
        if utc < b and a < end:
            return False
    buf = _buffer()
    span = minutes + int(2 * buf.total_seconds() // 60)
    if calsync.shared_mode():  # ümumi təqvim hamı üçün eynidir: bir dəfə yoxlanır
        return not calsync.busy_for(people[0], utc - buf, span)
    return not any(calsync.busy_for(u, utc - buf, span) for u in people)


def _ceil5(t: datetime) -> datetime:
    t = t.replace(second=0, microsecond=0)
    return t + timedelta(minutes=(-t.minute) % 5)


def find_slot(uid: int, minutes: int, days: int = 14, after: datetime | None = None, windows: list | None = None, uids=None) -> datetime | None:
    """Növbəti boş müsahibə vaxtını (Bakı vaxtı ilə) tapır.

    - Bir müsahibəyə ən çox 45 dəq. ayrılır; yeni müsahibə əvvəlkinin bitdiyi dəqiqədən başlayır (boşdursa).
    - HR iş günləri/saatları və nahar fasiləsi (HR_LUNCH_START–HR_LUNCH_END, standart 12:00–13:00) nəzərə alınır.
    - `windows` verilibsə (namizədin boş vaxt qeydi), yalnız həmin pəncərələrlə üst-üstə düşən vaxtlar seçilir.
    """
    import availability
    import workhours
    minutes = max(15, min(int(minutes), workhours.MAX_AUTO_MIN))
    opening = dtime.fromisoformat(os.getenv("HR_WORK_START", "09:00"))
    closing = dtime.fromisoformat(os.getenv("HR_WORK_END", "18:00"))
    workdays = {int(x) for x in os.getenv("HR_WORK_DAYS", "0,1,2,3,4").split(",") if x.strip().isdigit()}
    step = int(os.getenv("AUTO_SLOT_STEP_MIN", "15"))
    if not 1 <= step <= 1440:
        raise ValueError("AUTO_SLOT_STEP_MIN 1–1440 aralığında olmalıdır")
    off = timedelta(hours=hiring.TZ_OFFSET)
    people = list(dict.fromkeys(uids or [uid]))   # panel: hamısı boş olmalıdır
    held = [iv for u in people for iv in _held_intervals(u)]
    base = after or _now_local()
    earliest = _ceil5(max(base, _now_local() + timedelta(hours=int(os.getenv("AUTO_SLOT_LEAD_HOURS", "4")))) + timedelta(minutes=1))
    horizon = datetime.combine((base + timedelta(days=days)).date(), dtime(23, 59))
    # Təqvimdəki məşğul aralıqlar bir sorğu ilə alınır (xəta olsa fail closed: CalendarError yuxarı atılır).
    buf = _buffer()
    sources = people[:1] if calsync.shared_mode() else people
    busy = [(a + off - buf, b + off + buf) for u in sources for a, b in calsync.busy_intervals_for(u, base - off, horizon - off)]
    blocks = [(a + off, b + off) for a, b in held] + busy
    lu = workhours.lunch()
    checks = 0
    for d in range(0, days + 1):
        day = (base + timedelta(days=d)).date()
        if day.weekday() not in workdays:
            continue
        ranges = [(opening, closing)]
        if windows:
            ranges = []
            for a, b in availability.ranges_for_day(windows, day):
                lo, hi = max(dtime.fromisoformat(a), opening), min(dtime.fromisoformat(b), closing)
                if lo < hi:
                    ranges.append((lo, hi))
            if not ranges:
                continue
        day_blocks = list(blocks)
        if lu:
            day_blocks.append((datetime.combine(day, lu[0]), datetime.combine(day, lu[1])))
        for lo, hi in sorted(ranges):
            t, limit, fails = datetime.combine(day, lo), datetime.combine(day, hi), 0
            while True:
                if t < earliest:
                    t = earliest
                if t + timedelta(minutes=minutes) > limit:
                    break
                e = t + timedelta(minutes=minutes)
                hit = [b for a, b in day_blocks if t < b and a < e]
                if hit:
                    t = max(hit)  # məşğul aralığın bitdiyi dəqiqədən davam et (ardıcıl yerləşdirmə)
                    continue
                checks += 1
                if checks > 300:
                    return None
                if is_free(uid, t, minutes, held, uids=people):
                    return t
                fails += 1
                if fails > 8:
                    break
                t += timedelta(minutes=step)
    return None


# ------------------------------------------------------------------ HR seçimi (bir neçə HR olduqda)
STRATEGIES = ("fixed", "round_robin", "least_loaded", "earliest")


def hr_strategy() -> str:
    """AUTO_HR_STRATEGY: fixed (standart: bir HR), round_robin (növbə ilə), least_loaded (ən az yüklü), earliest (ən tez boş vaxt)."""
    v = os.getenv("AUTO_HR_STRATEGY", "fixed").strip().lower()
    return v if v in STRATEGIES else "fixed"


def hr_pool() -> list[dict]:
    """Avtomatik müsahibə üçün uyğun HR-lar: aktiv, təqvimi qoşulmuş, rolu hr.
    AUTO_HR_POOL (vergüllə istifadəçi adları) verilibsə yalnız onlar (admin də siyahıya yazıla bilər)."""
    names = {x.strip().lower() for x in os.getenv("AUTO_HR_POOL", "").split(",") if x.strip()}
    with db.conn() as c:
        if calsync.shared_mode():  # ümumi təqvim: şəxsi təqvim qoşmaq lazım deyil
            rows = c.execute("SELECT id, username, role FROM users WHERE active=1 AND role IN ('admin','hr') "
                             "AND COALESCE(approval,'approved')='approved' ORDER BY id").fetchall()
        else:
            rows = c.execute(
                "SELECT DISTINCT u.id, u.username, u.role FROM users u JOIN calendar_links l ON l.user_id=u.id "
                "WHERE u.active=1 AND u.role IN ('admin','hr') ORDER BY u.id"
            ).fetchall()
    if names:
        rows = [r for r in rows if r["username"].lower() in names]
    else:
        rows = [r for r in rows if r["role"] == "hr"]
    return [{"id": r["id"], "username": r["username"]} for r in rows]


def _last_assigned(uid: int) -> int:
    with db.conn() as c:
        r = c.execute("SELECT MAX(id) AS m FROM schedules WHERE created_by_id=?", (uid,)).fetchone()
    return int(r["m"] or 0)


def _future_load(uid: int) -> int:
    """Gələcəkdə olan (tutulmuş) müsahibə sayı."""
    now = hiring._utcnow().replace(tzinfo=None)
    return sum(1 for a, _ in _held_raw(uid) if a >= now)


def _week_load(uid: int, local_slot: datetime) -> int:
    """Həmin ISO həftəsində bu HR-ın tutulmuş müsahibə sayı."""
    off = timedelta(hours=hiring.TZ_OFFSET)
    want = local_slot.isocalendar()[:2]
    return sum(1 for a, _ in _held_raw(uid) if (a + off).isocalendar()[:2] == want)


def _slot_for(uid: int, minutes: int) -> datetime | None:
    """Bu HR üçün ilk boş vaxt; HR_WEEKLY_LIMIT (0 = limitsiz) dolubsa növbəti həftəyə keçir."""
    limit = _env_int("HR_WEEKLY_LIMIT", 0, 0, 100)
    after = None
    for _ in range(4):
        slot = find_slot(uid, minutes, after=after)
        if not slot or limit <= 0 or _week_load(uid, slot) < limit:
            return slot
        monday = (slot - timedelta(days=slot.weekday())).date() + timedelta(days=7)
        after = datetime.combine(monday, dtime(0, 0))
    return None


def pick_hr_and_slot(minutes: int) -> tuple[dict | None, datetime | None, str]:
    """Namizəd üçün HR və vaxt seçir. Qaytarır: (hr, slot, səbəb): ok | no_hr_user | no_free_slot | calendar_unavailable."""
    strat = hr_strategy()
    pool = hr_pool() if strat != "fixed" else []
    if not pool:  # fixed rejim və ya təqvimi qoşulmuş HR yoxdur: köhnə davranış (AUTO_HR_USERNAME / ilk HR)
        hr = hr_user()
        if not hr:
            return None, None, "no_hr_user"
        try:
            slot = _slot_for(hr["id"], minutes)
        except calsync.CalendarError:
            return hr, None, "calendar_unavailable"
        return hr, slot, ("ok" if slot else "no_free_slot")
    if strat == "least_loaded":
        order = sorted(pool, key=lambda u: (_future_load(u["id"]), _last_assigned(u["id"]), u["id"]))
    else:  # round_robin və earliest: ən çoxdan müsahibə almayan əvvəl
        order = sorted(pool, key=lambda u: (_last_assigned(u["id"]), u["id"]))
    errors, found = 0, []
    for u in order:
        try:
            slot = _slot_for(u["id"], minutes)  # bir HR-ın təqvimi xətalıdırsa, digərləri yoxlanır (fail closed: həmin HR seçilmir)
        except calsync.CalendarError:
            errors += 1
            continue
        if not slot:
            continue
        if strat != "earliest":
            return u, slot, "ok"
        found.append((slot, order.index(u), u))
    if found:
        slot, _, u = min(found, key=lambda x: (x[0], x[1]))
        return u, slot, "ok"
    return None, None, ("calendar_unavailable" if errors else "no_free_slot")


# ------------------------------------------------------------------ avtomatik dəvət
def auto_invite(cid: int, base: str | None = None, force: bool = False, actor: str = SYSTEM_ACTOR,
                interviewers: list | None = None, creator: dict | None = None) -> dict:
    """Namizəd üçün ilk boş vaxtı seçir, təsdiq linki yaradır və dəvət məktubunu göndərir.
    interviewers (R5.3 panel): HR-ın seçdiyi müsahibəçilər — hamısının boş olduğu ilk vaxt seçilir."""
    if not force and not enabled("AUTO_PLAN"):
        return {"ok": False, "reason": "disabled"}
    with db.conn() as c:
        cand = c.execute("SELECT id, email FROM candidates WHERE id=?", (cid,)).fetchone()
        existing = c.execute("SELECT id FROM schedules WHERE candidate_id=? AND status IN ('open','booked')", (cid,)).fetchone()
    if not cand:
        return {"ok": False, "reason": "not_found"}
    if existing:
        return {"ok": False, "reason": "already_scheduled"}
    minutes = min(int(os.getenv("INTERVIEW_DURATION_MIN", "45")), 45)
    if interviewers:
        with db.conn() as c:
            panel = hiring.resolve_interviewers(c, interviewers, None)
        hr = creator or {"id": panel[0], "username": ""}
        try:
            slot = find_slot(panel[0], minutes, uids=panel)
            why = "ok" if slot else "no_free_slot"
        except calsync.CalendarError:
            slot, why = None, "calendar_unavailable"
    else:
        panel = []
        hr, slot, why = pick_hr_and_slot(minutes)
    if why == "no_hr_user":
        return {"ok": False, "reason": "no_hr_user"}
    if why == "calendar_unavailable":
        return {"ok": False, "reason": "calendar_unavailable"}
    if not slot:
        with db.conn() as c:
            db.log_event(c, cid, "interview", "Avtomatik planlaşdırma: 14 gün ərzində boş vaxt tapılmadı", SYSTEM_ACTOR)
        return {"ok": False, "reason": "no_free_slot"}
    out = hiring._create_schedule(
        cid,
        hiring.ScheduleIn(slots=[slot.strftime("%Y-%m-%dT%H:%M")], duration_min=minutes,
                          location=os.getenv("INTERVIEW_DEFAULT_LOCATION", "").strip(), interviewers=panel),
        hr, actor, base or mailer.base_url(),
    )
    mail = out.get("mail_status")
    if out.get("draft_id") and mail != "sent":
        try:
            mailer.send_draft(out["draft_id"], actor)
            mail = "sent"
        except mailer.MailError:
            mail = "failed"
    with db.conn() as c:
        who = ", ".join(hiring.panel_names(c, out["id"], hr["id"])) or hr["username"]
        db.log_event(c, cid, "interview", f"Avtomatik vaxt seçildi: {slot:%Y-%m-%d %H:%M}, HR: {who}, dəvət: {mail}", actor)
    return {"ok": True, "when": slot.strftime("%Y-%m-%d %H:%M"), "mail_status": mail, "schedule_id": out["id"], "hr": hr["username"], "interviewers": who}


class AutoIn(BaseModel):
    interviewers: list[int] = []


@router.post("/api/candidates/{cid}/auto-schedule")
def auto_schedule(cid: int, request: Request, b: AutoIn | None = None):
    hiring._staff(request)
    u = request.state.user
    r = auto_invite(cid, hiring._base(request), force=True, actor=f"{hiring._m().actor(request)} (avtomatik vaxt)",
                    interviewers=(b.interviewers if b else None), creator={"id": u["id"], "username": u["username"]})
    if not r["ok"]:
        msgs = {
            "already_scheduled": "Namizədin aktiv müsahibə vaxtı artıq var",
            "no_free_slot": "14 gün ərzində boş vaxt tapılmadı",
            "calendar_unavailable": "Təqvim yoxlanmadı; sonra yenidən cəhd edin",
            "no_hr_user": "Aktiv HR istifadəçisi tapılmadı",
        }
        raise HTTPException(409, msgs.get(r["reason"], "Avtomatik planlaşdırma mümkün olmadı"))
    r["when"] = r["when"]
    return r


def _notify_unavailable(s, local) -> None:
    """Namizədin istədiyi vaxtda HR təqvimi doludur: səbəbi qeyd et və namizədə "təəssüf ki, alınmır" məktubu göndər."""
    with db.conn() as c:
        c.execute("UPDATE schedules SET cancel_reason='calendar_busy' WHERE id=?", (s["id"],))
        db.log_event(c, s["candidate_id"], "interview", f"Namizədin istədiyi vaxt ({local:%Y-%m-%d %H:%M}) HR təqvimində doludur; namizədə məlumat verildi, HR son vaxtı təklif etməlidir", SYSTEM_ACTOR)
        cand = c.execute("SELECT name, email, vacancy_id FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
        title = hiring._vac_title(c, cand["vacancy_id"]) if cand else ""
    if cand and mailer.valid_email(cand["email"] or ""):
        try:
            mailer.send_system("interview_unavailable", cand["email"],
                               {"name": cand["name"] or "", "vacancy": title, "when": f"{local:%Y-%m-%d %H:%M} ({hiring.TZ_LABEL})"},
                               lang=s["lang"], candidate_id=s["candidate_id"])
        except Exception:  # noqa: BLE001
            log.warning("interview_unavailable_mail_failed candidate=%s", s["candidate_id"])


# ------------------------------------------------------------------ yeni vaxt istəyinin avtomatik təsdiqi
def auto_accept_reschedule(sid: int) -> bool:
    """Namizədin təklif etdiyi vaxt iş saatlarındadırsa və HR təqvimi boşdursa, dərhal təsdiqləyir."""
    if not enabled("AUTO_RESCHEDULE"):
        return False
    with db.conn() as c:
        s = c.execute("SELECT * FROM schedules WHERE id=? AND status='declined'", (sid,)).fetchone()
        if not s or not s["reschedule_at"]:
            return False
        latest = c.execute("SELECT id FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 1", (s["candidate_id"],)).fetchone()
        if latest["id"] != sid:
            return False
        hr = c.execute("SELECT id, username FROM users WHERE id=? AND active=1", (s["created_by_id"],)).fetchone()
    if not hr:
        return False
    local = datetime.strptime(s["reschedule_at"], "%Y-%m-%d %H:%M") + timedelta(hours=hiring.TZ_OFFSET)
    try:
        free = is_free(hr["id"], local, s["duration_min"])
    except calsync.CalendarError:
        return False  # təqvim yoxlanmadı: HR əl ilə qərar verir (bildiriş artıq gedir)
    if not free:
        _notify_unavailable(s, local)
        return False
    return _book_local(s, hr, local, s["duration_min"])


def _panel_of(s) -> list[int]:
    """Köhnə dəvətin panel siyahısı (yalnız açıq seçilibsə); yeni vaxt eyni müsahibəçilərlə yerləşdirilir."""
    with db.conn() as c:
        return [r["user_id"] for r in c.execute("SELECT user_id FROM schedule_interviewers WHERE schedule_id=? ORDER BY user_id", (s["id"],))]


def _book_local(s, hr, local: datetime, minutes: int) -> bool:
    """Namizədin yeni vaxtını (Bakı vaxtı) dərhal bron edir və təsdiq məktubu göndərir."""
    out = hiring._create_schedule(
        s["candidate_id"],
        hiring.ScheduleIn(slots=[local.strftime("%Y-%m-%dT%H:%M")], duration_min=minutes,
                          location=s["location"] or "", note=s["note"] or "", lang=s["lang"] or "", interviewers=_panel_of(s)),
        {"id": hr["id"], "username": hr["username"]}, SYSTEM_ACTOR, mailer.base_url(), send_invite=False,
    )
    utc = (local - timedelta(hours=hiring.TZ_OFFSET)).strftime("%Y-%m-%d %H:%M")
    with db.conn() as c:
        # Namizəd özü bu vaxtı təklif etdiyi üçün təkrar təsdiq tələb olunmur; köhnə dəvət qaralaması ləğv edilir.
        if db.using_postgres():
            c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", ("cvats-interview:" + str(hr["id"]),))
        else:
            c.execute("BEGIN IMMEDIATE")
        pending = c.execute("SELECT * FROM schedules WHERE id=? AND status='open'" +
                            (" FOR UPDATE" if db.using_postgres() else ""), (out["id"],)).fetchone()
        if not pending or hiring._slot_taken(c, pending, utc):
            return False
        c.execute("UPDATE schedules SET status='booked', chosen_at=?, booked_at=CURRENT_TIMESTAMP WHERE id=?", (utc, out["id"]))
        durable.queue_calendar(c, calsync.sync_booking, out["id"])
        if out.get("draft_id"):
            c.execute("UPDATE outbox SET status='superseded' WHERE id=? AND status='draft'", (out["draft_id"],))
        db.log_event(c, s["candidate_id"], "interview", f"Namizədin təklif etdiyi yeni vaxt avtomatik təsdiqləndi: {local:%Y-%m-%d %H:%M}", SYSTEM_ACTOR)
        cand = c.execute("SELECT name, email, vacancy_id FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
        title = hiring._vac_title(c, cand["vacancy_id"])
    durable.kick()
    if cand["email"] and mailer.configured() and mailer.valid_email(cand["email"]):
        if (s["lang"] or "").startswith("en"):
            body = (f"Hello {cand['name'] or ''},\n\nThe interview time you proposed for \"{title}\" is confirmed: "
                    f"{local:%Y-%m-%d %H:%M} ({hiring.TZ_LABEL}).\nLocation: {s['location'] or '-'}\n\nBest regards,\n{mailer.company()} HR team")
            subject = f"{title}: interview time confirmed"
        else:
            body = (f"Salam {cand['name'] or ''},\n\n\"{title}\" vakansiyası üzrə təklif etdiyiniz müsahibə vaxtı təsdiqləndi: "
                    f"{local:%Y-%m-%d %H:%M} ({hiring.TZ_LABEL}).\nÜnvan: {s['location'] or '-'}\n\nHörmətlə,\n{mailer.company()} HR komandası")
            subject = f"{title}: müsahibə vaxtı təsdiqləndi"
        with db.conn() as c:
            body = mailer.with_portal(c, s["candidate_id"], cand["email"], body, s["lang"] or "az")
        # Outbox + davamlı növbə: SMTP müvəqqəti əlçatmaz olsa məktub itmir (1, 5, 15 dəq. sonra təkrar).
        with db.conn() as c:
            mid = c.execute(
                "INSERT INTO outbox(candidate_id, kind, to_email, subject, body, status, created_by, state_at) "
                "VALUES(?, 'reschedule_confirmed', ?, ?, ?, 'sending', ?, ?)",
                (s["candidate_id"], cand["email"], subject, body, SYSTEM_ACTOR, time.time()),
            ).lastrowid
        try:
            with mailer.msgkey(f"outbox:{mid}"):
                mailer.send_smtp(cand["email"], subject, body)
            with db.conn() as c:
                c.execute("UPDATE outbox SET status='sent', error=NULL, sent_at=CURRENT_TIMESTAMP WHERE id=?", (mid,))
        except mailer.MailError as exc:
            status = mailer.failure_status(exc)
            with db.conn() as c:
                c.execute("UPDATE outbox SET status=?, error=? WHERE id=?", (status, mailer._safe_error(exc), mid))
                if status == "failed":
                    mailer._enqueue_retry(c, mid, body)
            log.warning("Yeni vaxt təsdiqi məktubu göndərilmədi, təkrar növbədədir (namizəd %s, %s)",
                        s["candidate_id"], type(exc).__name__)
    return True


# ------------------------------------------------------------------ namizədin ümumi boş vaxt qeydi
def _ai_allowed(consent_at=None) -> bool:
    """Sahibin qərarı (R5): boş vaxt qeydi HƏMİŞƏ AI ilə oxunur (AUTO_AVAILABILITY_AI=1).
    AI-yə yalnız qeydin mətni gedir (ad, email, CV getmir). AI xəta versə və ya söndürülsə, lokal qayda əsaslı oxuyucu işləyir."""
    return enabled("AUTO_AVAILABILITY_AI", "1")


def auto_place_from_note(sid: int) -> dict:
    """Namizəd konkret vaxt yox, yalnız "ümumən boş olduğum vaxtlar" qeydi göndərəndə:
    qeydi oxuyur, HR təqvimində üst-üstə düşən ilk boş 45 dəq.-lik vaxtı bron edir; yoxdursa namizədə uyğunsuzluq
    məktubu göndərir, namizədi avtomatik "Rədd edilib" mərhələsinə keçirir və HR-a bildiriş gedir.
    Qaytarır: {"result": booked|rejected|unparsed|calendar_unavailable|no_overlap|disabled|skipped, ...}"""
    import availability
    if not enabled("AUTO_RESCHEDULE") or not enabled("AUTO_NOTE_PLACEMENT"):
        return {"result": "disabled"}
    with db.conn() as c:
        s = c.execute("SELECT * FROM schedules WHERE id=? AND status='declined'", (sid,)).fetchone()
        if not s or s["reschedule_at"] or not (s["reschedule_note"] or "").strip():
            return {"result": "skipped"}
        latest = c.execute("SELECT id FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 1", (s["candidate_id"],)).fetchone()
        if latest["id"] != sid:
            return {"result": "skipped"}
        hr = c.execute("SELECT id, username FROM users WHERE id=? AND active=1", (s["created_by_id"],)).fetchone()
        cand = c.execute("SELECT id, name, email, vacancy_id, stage, crossborder_consent_at FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
    if not hr or not cand:
        return {"result": "skipped"}
    note = " ".join(s["reschedule_note"].split())
    wstart, wend = os.getenv("HR_WORK_START", "09:00"), os.getenv("HR_WORK_END", "18:00")
    windows, source = availability.parse_note(note, _now_local().date(), _ai_allowed(cand["crossborder_consent_at"]), wstart, wend)
    if not windows:
        with db.conn() as c:
            db.log_event(c, s["candidate_id"], "interview", "Namizədin boş vaxt qeydi avtomatik oxuna bilmədi; HR baxmalıdır", SYSTEM_ACTOR)
        return {"result": "unparsed"}
    minutes = min(int(s["duration_min"]), 45)
    try:
        slot = find_slot(hr["id"], minutes, days=int(os.getenv("AUTO_NOTE_SEARCH_DAYS", "14")), windows=windows,
                         uids=_panel_of(s) or None)
    except calsync.CalendarError:
        return {"result": "calendar_unavailable"}
    if slot:
        try:
            ok = _book_local(s, hr, slot, minutes)
        except HTTPException:
            ok = False  # bu arada vaxt tutulub; HR əl ilə qərar verir
        if ok:
            with db.conn() as c:
                db.log_event(c, s["candidate_id"], "interview", f"Boş vaxt qeydinə görə ({source}) avtomatik yerləşdirildi: {slot:%Y-%m-%d %H:%M}, {minutes} dəq.", SYSTEM_ACTOR)
                recipients = [hiring._user_mail(c, uid) for uid in (_panel_of(s) or [hr["id"]])]
                title = hiring._vac_title(c, cand["vacancy_id"])
            for to in recipients:   # panel: bütün müsahibəçilərə
                if to and to[1]:
                    hiring._send("slot_auto_booked", to[1], {
                        "name": to[0], "vacancy": title, "candidate": cand["name"] or f"#{cand['id']}",
                        "when": f"{slot:%Y-%m-%d %H:%M} ({hiring.TZ_LABEL})", "location": s["location"] or "-", "note": note[:300],
                    }, cand["id"])
            return {"result": "booked", "when": slot.strftime("%Y-%m-%d %H:%M"), "source": source}
        return {"result": "skipped"}
    if not enabled("AUTO_WITHDRAW_NO_OVERLAP"):
        return {"result": "no_overlap", "windows": windows}
    _withdraw_no_overlap(s, cand, note, windows)
    return {"result": "rejected", "windows": windows, "source": source}


def _withdraw_no_overlap(s, cand, note: str, windows: list) -> None:
    """Uyğun vaxt yoxdur: müsahibəni ləğv et, namizədə "vaxt uyğun gəlmədi" məktubu göndər, namizədi "Rədd edilib" mərhələsinə keçir
    (sahibin qərarı, R5). Ayrıca standart rədd məktubu GETMİR: namizədə yalnız bir məktub gedir. HR-a bildirişi çağıran yer göndərir."""
    from routers.candidates import StageIn, apply_stage
    cid = s["candidate_id"]
    with db.conn() as c:
        c.execute("UPDATE schedules SET status='cancelled', cancel_reason='no_overlap' WHERE id=?", (s["id"],))
        db.log_event(c, cid, "interview", f"Namizədin boş vaxt qeydi ({note[:200]}) HR təqvimi ilə üst-üstə düşmədi; müsahibə ləğv edildi", SYSTEM_ACTOR)
        title = hiring._vac_title(c, cand["vacancy_id"])
    if cand["stage"] in ("New", "Shortlisted", "Interview"):
        try:
            apply_stage(cid, StageIn(stage="Rejected", reason="Boş vaxt HR təqvimi ilə üst-üstə düşmədi (avtomatik)", lang=s["lang"] or "az"),
                        SYSTEM_ACTOR, s["created_by_id"], mailer.base_url(), suppress_mail=True)
        except HTTPException as exc:
            log.warning("Namizəd ləğv mərhələsinə keçirilmədi (namizəd %s): %s", cid, exc.detail)
    if cand["email"] and mailer.valid_email(cand["email"]):
        try:
            mailer.send_system("interview_no_overlap", cand["email"], {"name": cand["name"] or "", "vacancy": title, "availability": note[:300]},
                               lang=s["lang"], candidate_id=cid)
        except Exception:  # noqa: BLE001
            log.warning("interview_no_overlap_mail_failed candidate=%s", cid)


# ------------------------------------------------------------------ nəticəyə görə avtomatik mərhələ
def _offer_defaults(location: str) -> dict:
    now = _now_local()
    start = (now + timedelta(days=int(os.getenv("OFFER_START_DAYS", "7")))).replace(minute=0, second=0, microsecond=0)
    start = start.replace(hour=int(os.getenv("OFFER_START_HOUR", "9")))
    days = {int(x) for x in os.getenv("HR_WORK_DAYS", "0,1,2,3,4").split(",")}
    while start.weekday() not in days:
        start += timedelta(days=1)
    deadline = (now + timedelta(days=int(os.getenv("OFFER_DEADLINE_DAYS", "3")))).replace(hour=18, minute=0, second=0, microsecond=0)
    if deadline >= start:
        deadline = start - timedelta(hours=1)
    return {
        "offer_when": start.strftime("%Y-%m-%d %H:%M"),
        "offer_deadline": deadline.strftime("%Y-%m-%d %H:%M"),
        "offer_location": location or os.getenv("OFFER_DEFAULT_LOCATION", "").strip() or os.getenv("INTERVIEW_DEFAULT_LOCATION", "").strip() or "Ofis",
    }


def auto_decide(cid: int, recommendation: str, schedule: dict | None = None) -> dict:
    """offer_review → Offer; reject_review/absence_review → Rejected. Məktublar mövcud on_stage_change vasitəsilə gedir."""
    if not enabled("AUTO_DECISIONS", "0"):
        return {"applied": False, "reason": "disabled"}
    from routers.candidates import StageIn, apply_stage
    with db.conn() as c:
        cand = c.execute("SELECT stage FROM candidates WHERE id=?", (cid,)).fetchone()
    if not cand or cand["stage"] not in ("Interview", "Shortlisted"):
        return {"applied": False, "reason": "stage_changed"}
    uid = (schedule or {}).get("created_by_id")
    base = mailer.base_url()
    if recommendation == "offer_review":
        body = StageIn(stage="Offer", reason="Müsahibə balı thresholddan yüksək (avtomatik)", lang="az", **_offer_defaults((schedule or {}).get("location") or ""))
    elif recommendation in ("reject_review", "absence_review"):
        why = "Müsahibə balı threshold altındadır (avtomatik)" if recommendation == "reject_review" else "Müsahibəyə qatılmayıb (avtomatik diskvalifikasiya)"
        body = StageIn(stage="Rejected", reason=why, lang="az")
    else:
        return {"applied": False, "reason": "no_decision"}
    try:
        res = apply_stage(cid, body, SYSTEM_ACTOR, uid, base)
    except HTTPException as exc:
        log.warning("Avtomatik mərhələ keçidi alınmadı (namizəd %s): %s", cid, exc.detail)
        return {"applied": False, "reason": str(exc.detail)}
    return {"applied": True, "stage": body.stage, "mail_status": res.get("mail_status")}
