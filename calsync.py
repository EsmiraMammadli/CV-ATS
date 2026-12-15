"""Google / Outlook təqvimi ilə birbaşa sinxronizasiya (OAuth 2.0).

Necə işləyir:
- Müsahibəçi (HR/admin) "Hesabım"dan öz Google və ya Outlook təqvimini bir dəfə qoşur.
- Namizəd vaxt seçəndə, vaxt linkini yaradan istifadəçinin təqvimində müsahibə hadisəsi yaranır.
  Vaxt linkini ləğv edəndə hadisə silinir.
- Namizədə heç nə göndərilmir (Google/Outlook dəvəti də). CALENDAR_INVITE_CANDIDATE=1 yazsan, namizədin emaili iştirakçı kimi əlavə olunur
  və təqvim xidməti ona dəvət göndərir.
- Yalnız hadisə yaratmaq/silmək icazəsi istənir (Google: calendar.events, Microsoft: Calendars.ReadWrite). Təqvimi oxumuruq.
- Yenilənmə tokeni bazada şifrələnmiş saxlanır (açar SECRET_KEY-dən törəyir; SECRET_KEY dəyişsə, təqvimləri yenidən qoşmaq lazımdır).
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

import db
import mailer

router = APIRouter()
STATE_TTL = 600
TIMEOUT = 15


class CalendarError(Exception):
    pass


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def _secret() -> str:
    import main  # gec import: dövrü asılılıq olmasın

    return main.SECRET_KEY


def _providers() -> dict:
    tenant = _env("MS_TENANT", "common")
    return {
        "google": {
            "label": "Google Calendar",
            "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_url": "https://oauth2.googleapis.com/token",
            "scope": "openid email https://www.googleapis.com/auth/calendar.events",
            "id": _env("GOOGLE_CLIENT_ID"),
            "secret": _env("GOOGLE_CLIENT_SECRET"),
            "extra": {"access_type": "offline", "prompt": "consent"},
        },
        "microsoft": {
            "label": "Outlook",
            "auth_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
            "token_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            "scope": "offline_access User.Read Calendars.ReadWrite",
            "id": _env("MS_CLIENT_ID"),
            "secret": _env("MS_CLIENT_SECRET"),
            "extra": {"prompt": "select_account"},
        },
    }


def _prov(name: str) -> dict:
    p = _providers().get(name)
    if not p:
        raise CalendarError("Naməlum təqvim xidməti")
    if not (p["id"] and p["secret"] and mailer.base_url()):
        raise CalendarError(f"{p['label']} qurulmayıb (client ID/secret və PUBLIC_BASE_URL lazımdır)")
    return p


def available() -> list[str]:
    return [n for n, p in _providers().items() if p["id"] and p["secret"] and mailer.base_url()]


def _redirect_uri(provider: str) -> str:
    return f"{mailer.base_url()}/api/calendar/callback/{provider}"


# ---------------------------------------------------------------- token şifrələmə və state
def _fernet() -> Fernet:
    key = hashlib.sha256(b"calendar-token:" + _secret().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _enc(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def _dec(blob: str) -> str:
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except InvalidToken:
        raise CalendarError("Təqvim bağlantısı oxunmadı (SECRET_KEY dəyişib?). Təqvimi yenidən qoşun")


def _sign(payload: str) -> str:
    return hmac.new(b"calendar-state:" + _secret().encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_state(uid: int, provider: str) -> str:
    payload = f"{uid}.{provider}.{int(time.time()) + STATE_TTL}.{secrets.token_hex(8)}"
    return f"{payload}.{_sign(payload)}"


def check_state(state: str, uid: int, provider: str) -> bool:
    try:
        payload, sig = state.rsplit(".", 1)
        s_uid, s_prov, exp, _nonce = payload.split(".")
        return hmac.compare_digest(sig, _sign(payload)) and int(s_uid) == uid and s_prov == provider and int(exp) >= time.time()
    except (ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- OAuth axını
def connect_url(uid: int, provider: str) -> str:
    p = _prov(provider)
    q = {
        "client_id": p["id"], "redirect_uri": _redirect_uri(provider), "response_type": "code",
        "scope": p["scope"], "state": make_state(uid, provider), **p["extra"],
    }
    return f"{p['auth_url']}?{urlencode(q)}"


def _token_request(p: dict, data: dict) -> dict:
    try:
        r = httpx.post(p["token_url"], data={**data, "client_id": p["id"], "client_secret": p["secret"]}, timeout=TIMEOUT)
    except httpx.HTTPError:
        raise CalendarError("Təqvim xidmətinə qoşulmaq alınmadı")
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200:
        if body.get("error") == "invalid_grant":
            raise CalendarError("invalid_grant")
        raise CalendarError("Təqvim xidməti icazəni qəbul etmədi")
    return body


def _account_email(provider: str, access: str) -> str:
    url = "https://openidconnect.googleapis.com/v1/userinfo" if provider == "google" else "https://graph.microsoft.com/v1.0/me"
    try:
        j = httpx.get(url, headers={"Authorization": f"Bearer {access}"}, timeout=TIMEOUT).json()
    except (httpx.HTTPError, ValueError):
        return ""
    return str(j.get("email") or j.get("mail") or j.get("userPrincipalName") or "")[:200]


def finish_connect(uid: int, provider: str, code: str, state: str) -> str:
    """Callback: state yoxlanır, kod tokenə dəyişdirilir, yenilənmə tokeni şifrələnib saxlanır. Qaytarır: hesabın emaili."""
    p = _prov(provider)
    if not check_state(state, uid, provider):
        raise CalendarError("Sorğu etibarsızdır və ya vaxtı keçib. Yenidən qoşun")
    tok = _token_request(p, {"grant_type": "authorization_code", "code": code, "redirect_uri": _redirect_uri(provider)})
    refresh = tok.get("refresh_token")
    if not refresh:
        raise CalendarError("Təqvim xidməti uzunmüddətli icazə vermədi. Yenidən qoşun və icazələri təsdiqləyin")
    email = _account_email(provider, tok.get("access_token", ""))
    with db.conn() as c:
        c.execute(
            "INSERT INTO calendar_links(user_id, provider, account_email, refresh_token_enc) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id, provider) DO UPDATE SET account_email=excluded.account_email, refresh_token_enc=excluded.refresh_token_enc, created_at=CURRENT_TIMESTAMP",
            (uid, provider, email, _enc(refresh)),
        )
    return email


def disconnect(uid: int, provider: str) -> bool:
    with db.conn() as c:
        row = c.execute("SELECT refresh_token_enc FROM calendar_links WHERE user_id=? AND provider=?", (uid, provider)).fetchone()
        c.execute("DELETE FROM calendar_links WHERE user_id=? AND provider=?", (uid, provider))
    if row and provider == "google":  # Google-da icazəni də ləğv edirik (mümkün olmasa belə, bağlantı bizdə silinib)
        try:
            httpx.post("https://oauth2.googleapis.com/revoke", data={"token": _dec(row["refresh_token_enc"])}, timeout=TIMEOUT)
        except (httpx.HTTPError, CalendarError):
            pass
    return bool(row)


def links_for(uid: int) -> list[dict]:
    with db.conn() as c:
        rows = {r["provider"]: r for r in c.execute("SELECT provider, account_email FROM calendar_links WHERE user_id=?", (uid,))}
    ok = set(available())
    return [
        {"provider": n, "label": p["label"], "configured": n in ok, "connected": n in rows, "account": (rows[n]["account_email"] if n in rows else "")}
        for n, p in _providers().items()
    ]


# ---------------------------------------------------------------- hadisələr
def _access_token(uid: int, provider: str) -> str:
    p = _prov(provider)
    with db.conn() as c:
        row = c.execute("SELECT refresh_token_enc FROM calendar_links WHERE user_id=? AND provider=?", (uid, provider)).fetchone()
    if not row:
        raise CalendarError("Təqvim qoşulmayıb")
    try:
        grant = {"grant_type": "refresh_token", "refresh_token": _dec(row["refresh_token_enc"])}
        if provider == "microsoft":  # Microsoft identity v2: yenilənmədə eyni scope-u açıq göstərmək tövsiyə olunur
            grant["scope"] = p["scope"]
        tok = _token_request(p, grant)
    except CalendarError as e:
        if str(e) == "invalid_grant":  # istifadəçi icazəni təqvim tərəfində ləğv edib
            with db.conn() as c:
                c.execute("DELETE FROM calendar_links WHERE user_id=? AND provider=? AND refresh_token_enc=?", (uid, provider, row["refresh_token_enc"]))
            raise CalendarError("Təqvim icazəsi ləğv olunub, yenidən qoşun")
        raise
    if tok.get("refresh_token"):  # Microsoft yeni yenilənmə tokeni verə bilər
        with db.conn() as c:
            c.execute("UPDATE calendar_links SET refresh_token_enc=? WHERE user_id=? AND provider=? AND refresh_token_enc=?", (_enc(tok["refresh_token"]), uid, provider, row["refresh_token_enc"]))
    return tok["access_token"]


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S")


def create_event(uid: int, provider: str, summary: str, start_utc: datetime, minutes: int, location: str = "", description: str = "",
                 attendee="", key: str = "") -> str:
    """key verilərsə əməliyyat idempotent olur: cavab itsə və təkrar cəhd edilsə də təqvimdə ikinci hadisə yaranmır.
    Google: müştəri tərəfindən verilən sabit hadisə ID-si (təkrarda 409 → mövcud hadisə). Outlook: transactionId."""
    access = _access_token(uid, provider)
    attendees = [a for a in ([attendee] if isinstance(attendee, str) else list(attendee or [])) if a]
    attendee = ",".join(attendees)
    ckey = hashlib.sha256(f"{key}|{provider}".encode()).hexdigest() if key else ""
    end = start_utc + timedelta(minutes=minutes)
    hdr = {"Authorization": f"Bearer {access}"}
    try:
        if provider == "google":
            body = {"summary": summary, "location": location, "description": description,
                    "start": {"dateTime": _iso(start_utc) + "Z"}, "end": {"dateTime": _iso(end) + "Z"}}
            if attendees:
                body["attendees"] = [{"email": a} for a in attendees]
            if ckey:
                body["id"] = "ats" + ckey[:40]  # base32hex simvolları: 0-9, a-v (hex bu çoxluğa daxildir)
            r = httpx.post("https://www.googleapis.com/calendar/v3/calendars/primary/events", params={"sendUpdates": "all" if attendee else "none"},
                           json=body, headers=hdr, timeout=TIMEOUT)
            if r.status_code == 409 and ckey:  # eyni ID ilə hadisə artıq var
                eid = body["id"]
                g = httpx.get(f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{eid}", headers=hdr, timeout=TIMEOUT)
                if g.status_code == 200 and g.json().get("status") == "cancelled":  # əvvəl silinibsə, bərpa et
                    body["status"] = "confirmed"
                    r = httpx.put(f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{eid}", params={"sendUpdates": "all" if attendee else "none"},
                                  json=body, headers=hdr, timeout=TIMEOUT)
                elif g.status_code == 200:
                    return eid
        else:
            body = {"subject": summary, "body": {"contentType": "text", "content": description},
                    "start": {"dateTime": _iso(start_utc), "timeZone": "UTC"}, "end": {"dateTime": _iso(end), "timeZone": "UTC"},
                    "location": {"displayName": location}}
            if attendees:
                body["attendees"] = [{"emailAddress": {"address": a}, "type": "required"} for a in attendees]
            if ckey:
                body["transactionId"] = ckey[:32]  # Graph: eyni transactionId təkrar POST-da ikinci hadisə yaratmır
            r = httpx.post("https://graph.microsoft.com/v1.0/me/events", json=body, headers=hdr, timeout=TIMEOUT)
    except httpx.HTTPError:
        raise CalendarError("Təqvim xidmətinə qoşulmaq alınmadı")
    if r.status_code not in (200, 201):
        raise CalendarError(f"Hadisə yaradılmadı (HTTP {r.status_code})")
    eid = r.json().get("id")
    if not isinstance(eid, str) or not eid:
        raise CalendarError("Təqvim xidməti hadisə ID-si qaytarmadı")
    return eid


def delete_event(uid: int, provider: str, event_id: str) -> None:
    access = _access_token(uid, provider)
    hdr = {"Authorization": f"Bearer {access}"}
    from urllib.parse import quote

    eid = quote(event_id, safe="")
    try:
        if provider == "google":
            r = httpx.delete(f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{eid}", params={"sendUpdates": "none"}, headers=hdr, timeout=TIMEOUT)
        else:
            r = httpx.delete(f"https://graph.microsoft.com/v1.0/me/events/{eid}", headers=hdr, timeout=TIMEOUT)
    except httpx.HTTPError:
        raise CalendarError("Təqvim xidmətinə qoşulmaq alınmadı")
    if r.status_code not in (200, 202, 204, 404, 410):  # artıq silinibsə problem deyil
        raise CalendarError(f"Hadisə silinmədi (HTTP {r.status_code})")


def invite_candidate() -> bool:
    return _env("CALENDAR_INVITE_CANDIDATE", "0") == "1"


def sync_booking(schedule_id: int, strict=False) -> None:
    """Namizəd vaxt seçəndən sonra çağırılır (arxa planda). Xəta olsa namizədin seçimi pozulmur, tarixçəyə yazılır."""
    with db.conn() as c:
        s = c.execute("SELECT * FROM schedules WHERE id=? AND status='booked' AND chosen_at IS NOT NULL", (schedule_id,)).fetchone()
        if not s or not s["created_by_id"]:
            return
        owner = shared_uid() or s["created_by_id"]   # ümumi şirkət təqvimi varsa, hadisə ora yazılır
        links = [r["provider"] for r in c.execute("SELECT provider FROM calendar_links WHERE user_id=?", (owner,))]
        panel = interviewer_ids(c, schedule_id, s["created_by_id"])
        people = c.execute(f"SELECT id, username, display_name AS full_name, email FROM users WHERE id IN ({','.join('?' for _ in panel)})", tuple(panel)).fetchall()
        cand = c.execute("SELECT name, email, vacancy_id FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
        vac = c.execute("SELECT title FROM vacancies WHERE id=?", (cand["vacancy_id"],)).fetchone() if cand else None
    if not links or not cand:
        return
    start = datetime.strptime(s["chosen_at"], "%Y-%m-%d %H:%M")
    name = (cand["name"] or f"namizəd #{s['candidate_id']}").strip()
    summary = f"Müsahibə: {vac['title'] if vac else ''} ({name})"
    if owner != s["created_by_id"] or len(panel) > 1:
        summary += " — müsahibəçi: " + ", ".join((p["full_name"] or p["username"]) for p in people)
    attendee = [cand["email"]] if (invite_candidate() and cand["email"] and mailer.valid_email(cand["email"])) else []
    # Müsahibəçilər hadisəyə dəvət olunur (ümumi təqvimdə və ya panel müsahibədə), öz təqvimində sahibi olan HR-dan başqa
    attendee += [p["email"] for p in people if p["email"] and mailer.valid_email(p["email"]) and p["id"] != owner]
    done, notes = json.loads(s["cal_json"] or "[]"), []
    failed = False
    for prov in links:
        if any(e["provider"] == prov for e in done): continue
        try:
            eid = create_event(owner, prov, summary, start, s["duration_min"], s["location"] or "", s["note"] or "", attendee,
                               key=f"schedule:{schedule_id}:{s['chosen_at']}")
            done.append({"provider": prov, "event_id": eid, "uid": owner})
            notes.append(f"{_providers()[prov]['label']}: əlavə olundu")
        except CalendarError as e:
            failed = True
            notes.append(f"{_providers()[prov]['label']}: alınmadı ({e})")
    cancelled = False
    with db.conn() as c:
        if not db.using_postgres():
            c.execute("BEGIN IMMEDIATE")

        sql = "SELECT status FROM schedules WHERE id=?"
        if db.using_postgres():
            sql += " FOR UPDATE"

        current = c.execute(sql, (schedule_id,)).fetchone()
        if not current:
            return

        if done:
            c.execute("UPDATE schedules SET cal_json=? WHERE id=?", (json.dumps(done), schedule_id))
            cancelled = current["status"] != "booked"

        db.log_event(c, s["candidate_id"], "interview", "Təqvim sinxronizasiyası: " + "; ".join(notes), actor="sistem")

    if cancelled:
        unsync_booking(schedule_id, strict=strict)
    if failed and strict: raise CalendarError("Calendar retry required")


def delete_events_detached(events: list[tuple[int, str, str]]) -> None:
    """Namizəd silinəndə onun müsahibə hadisələrini HR təqvimindən silir (arxa planda, best effort).
    events: (hr_user_id, provider, event_id). Hadisədə namizədin adı olduğu üçün təqvimdə qalmamalıdır."""
    if not events:
        return

    def _work():
        import logging
        for uid, provider, event_id in events:
            try:
                delete_event(uid, provider, event_id)
            except Exception:  # noqa: BLE001
                logging.getLogger("cvats").warning("calendar_event_delete_failed provider=%s", provider)

    import threading
    threading.Thread(target=_work, daemon=True).start()


def unsync_booking(schedule_id: int, strict=False) -> None:
    """Vaxt ləğv ediləndə təqvimdəki hadisələri silir."""
    with db.conn() as c:
        s = c.execute("SELECT candidate_id, created_by_id, cal_json FROM schedules WHERE id=?", (schedule_id,)).fetchone()
    if not s or not s["cal_json"]:
        return
    notes, remaining = [], []
    for ev in json.loads(s["cal_json"]):
        try:
            delete_event(ev.get("uid") or s["created_by_id"], ev["provider"], ev["event_id"])
            notes.append(f"{_providers()[ev['provider']]['label']}: silindi")
        except CalendarError as e:
            remaining.append(ev)
            notes.append(f"{_providers()[ev['provider']]['label']}: silinmədi ({e})")
    with db.conn() as c:
        c.execute(
            "UPDATE schedules SET cal_json=? WHERE id=?",
            (json.dumps(remaining) if remaining else None, schedule_id),
        )
        db.log_event(c, s["candidate_id"], "interview", "Təqvim: " + "; ".join(notes), actor="sistem")

    if remaining and strict: raise CalendarError("Calendar deletion retry required")

# ---------------------------------------------------------------- API
def _uid(request: Request) -> int:
    u = getattr(request.state, "user", None)
    if not u or not u.get("id"):
        raise HTTPException(400, "Təqvim qoşmaq üçün hesabla daxil olmaq lazımdır")
    return u["id"]


@router.get("/api/calendar/status")
def calendar_status(request: Request):
    shared = _env("SHARED_CALENDAR_USER", "").strip()
    return {"providers": links_for(_uid(request)), "invite_candidate": invite_candidate(),
            "shared": {"enabled": bool(shared), "user": shared, "connected": bool(shared_uid())} if shared else {"enabled": False}}


@router.get("/api/calendar/connect/{provider}")
def calendar_connect(provider: str, request: Request):
    uid = _uid(request)
    try:
        return {"url": connect_url(uid, provider)}
    except CalendarError as e:
        raise HTTPException(400, str(e))


@router.get("/api/calendar/callback/{provider}")
def calendar_callback(provider: str, request: Request, code: str = "", state: str = "", error: str = ""):
    uid = _uid(request)
    if error or not code:  # istifadəçi icazəni rədd edib
        return RedirectResponse("/?calendar=denied", status_code=303)
    try:
        finish_connect(uid, provider, code, state)
    except CalendarError:
        return RedirectResponse("/?calendar=error", status_code=303)
    return RedirectResponse("/?calendar=connected", status_code=303)


@router.delete("/api/calendar/{provider}")
def calendar_disconnect(provider: str, request: Request):
    return {"ok": disconnect(_uid(request), provider)}


# ---------------------------------------------------------------- ümumi təqvim və panel (R5.3)
def shared_uid() -> int | None:
    """SHARED_CALENDAR_USER: bütün müsahibələrin yazıldığı ümumi şirkət təqvimini qoşan istifadəçinin adı.
    Boşdursa (standart) hər HR öz təqvimini istifadə edir (köhnə davranış). Hesab yoxdursa və ya təqvim qoşulmayıbsa None."""
    name = _env("SHARED_CALENDAR_USER", "").strip()
    if not name:
        return None
    with db.conn() as c:
        r = c.execute("SELECT u.id FROM users u WHERE lower(u.username)=lower(?) AND u.active=1 AND EXISTS "
                      "(SELECT 1 FROM calendar_links l WHERE l.user_id=u.id)", (name,)).fetchone()
    return r["id"] if r else None


def shared_mode() -> bool:
    return bool(_env("SHARED_CALENDAR_USER", "").strip())


def interviewer_ids(c, schedule_id: int, created_by_id) -> list[int]:
    """Müsahibəçilər: panel siyahısı (schedule_interviewers), yoxdursa dəvəti yaradan HR (köhnə qeydlər)."""
    ids = [r["user_id"] for r in c.execute("SELECT user_id FROM schedule_interviewers WHERE schedule_id=? ORDER BY user_id", (schedule_id,))]
    return ids or ([created_by_id] if created_by_id else [])


def _ats_event_ids() -> set:
    """ATS-in özünün yaratdığı hadisələr: ümumi təqvimdə onlar müsahibəçiyə görə (bazadan) yoxlanır, hamını bloklamır."""
    out = set()
    with db.conn() as c:
        for r in c.execute("SELECT cal_json FROM schedules WHERE cal_json IS NOT NULL"):
            try:
                out |= {e["event_id"] for e in json.loads(r["cal_json"] or "[]")}
            except (ValueError, KeyError, TypeError):
                pass
    return out


def busy_for(uid: int, start: datetime, minutes: int) -> bool:
    """Müsahibəçi üçün təqvim yoxlaması. Ümumi təqvim rejimində: ümumi təqvimdəki ATS-dən kənar hadisələr hamını bloklayır
    (məs. şirkət iclası); müsahibəçinin öz müsahibələri bazadan yoxlanır (paralel müsahibə mümkündür). Fail closed."""
    if not shared_mode():
        return busy_at(uid, start, minutes)
    owner = shared_uid()
    if not owner:
        raise CalendarError("Ümumi təqvim qoşulmayıb (SHARED_CALENDAR_USER)")
    end = start + timedelta(minutes=minutes)
    ats = _ats_event_ids()
    return any(a < end and start < b and eid not in ats for a, b, eid in _events(owner, start, end))


def busy_intervals_for(uid: int, start: datetime, end: datetime) -> list:
    if not shared_mode():
        return busy_intervals(uid, start, end)
    owner = shared_uid()
    if not owner:
        raise CalendarError("Ümumi təqvim qoşulmayıb (SHARED_CALENDAR_USER)")
    ats = _ats_event_ids()
    return [(a, b) for a, b, eid in _events(owner, start, end) if eid not in ats]


def event_state(uid: int, provider: str, event_id: str) -> str:
    """'ok' | 'deleted'. Müvəqqəti xətada CalendarError (o halda heç nə dəyişdirilmir)."""
    from urllib.parse import quote
    access = _access_token(uid, provider)
    hdr = {"Authorization": f"Bearer {access}"}
    eid = quote(event_id, safe="")
    try:
        if provider == "google":
            r = httpx.get(f"https://www.googleapis.com/calendar/v3/calendars/primary/events/{eid}", params={"fields": "status"}, headers=hdr, timeout=TIMEOUT)
        else:
            r = httpx.get(f"https://graph.microsoft.com/v1.0/me/events/{eid}", params={"$select": "isCancelled"}, headers=hdr, timeout=TIMEOUT)
    except httpx.HTTPError as exc:
        raise CalendarError("Təqvim xidmətinə qoşulmaq alınmadı") from exc
    if r.status_code in (404, 410):
        return "deleted"
    if r.status_code != 200:
        raise CalendarError(f"Hadisə yoxlanmadı (HTTP {r.status_code})")
    try:
        data = r.json()
    except ValueError as exc:
        raise CalendarError("Təqvim cavabı oxunmadı") from exc
    if (provider == "google" and data.get("status") == "cancelled") or (provider != "google" and data.get("isCancelled")):
        return "deleted"
    return "ok"


def check_deleted_events() -> int:
    """Təsdiqlənmiş müsahibənin hadisəsi təqvimdən əl ilə silinibsə: müsahibə "Ləğv edilib (təqvimdən silinib)" olur,
    qalan təqvim hadisələri silinir, müsahibəçilərə bildiriş gedir. Namizədə avtomatik məktub GETMİR.
    Yalnız 404/410/ləğv edilmiş cavab silinmə sayılır; müvəqqəti xəta (5xx, şəbəkə) heç nəyi dəyişdirmir."""
    now = datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M")
    with db.conn() as c:
        rows = c.execute("SELECT id, candidate_id, created_by_id, cal_json, chosen_at FROM schedules "
                         "WHERE status='booked' AND cal_json IS NOT NULL AND chosen_at > ?", (now,)).fetchall()
    changed = 0
    for s in rows:
        try:
            events = json.loads(s["cal_json"] or "[]")
        except ValueError:
            continue
        gone = []
        for ev in events:
            try:
                if event_state(ev.get("uid") or s["created_by_id"], ev["provider"], ev["event_id"]) == "deleted":
                    gone.append(ev)
            except (CalendarError, KeyError):
                continue
        if not gone:
            continue
        people, cand, vac = [], None, None
        with db.conn() as c:
            if not db.using_postgres():
                c.execute("BEGIN IMMEDIATE")
            cur = c.execute("SELECT status, cal_json FROM schedules WHERE id=?" + (" FOR UPDATE" if db.using_postgres() else ""), (s["id"],)).fetchone()
            if not cur or cur["status"] != "booked" or cur["cal_json"] != s["cal_json"]:
                continue
            rest = [e for e in events if e not in gone]
            c.execute("UPDATE schedules SET status='cancelled', cancel_reason='calendar_deleted', cal_json=? WHERE id=?",
                      (json.dumps(rest) if rest else None, s["id"]))
            labels = ", ".join(_providers().get(e["provider"], {}).get("label", e["provider"]) for e in gone)
            db.log_event(c, s["candidate_id"], "interview", f"Müsahibə hadisəsi təqvimdən əl ilə silinib ({labels}); müsahibə ləğv edildi", actor="sistem")
            panel = interviewer_ids(c, s["id"], s["created_by_id"])
            people = c.execute(f"SELECT display_name AS full_name, username, email FROM users WHERE id IN ({','.join('?' for _ in panel)})", tuple(panel)).fetchall() if panel else []
            cand = c.execute("SELECT name, vacancy_id FROM candidates WHERE id=?", (s["candidate_id"],)).fetchone()
            vac = c.execute("SELECT title FROM vacancies WHERE id=?", (cand["vacancy_id"],)).fetchone() if cand else None
            if rest:
                import durable
                durable.queue_calendar(c, unsync_booking, s["id"])
        changed += 1
        local = datetime.strptime(s["chosen_at"], "%Y-%m-%d %H:%M") + timedelta(hours=int(os.getenv("INTERVIEW_UTC_OFFSET", "4")))
        for p in people:
            if p["email"] and mailer.valid_email(p["email"]):
                try:
                    mailer.send_system("interview_calendar_deleted", p["email"], {
                        "name": p["full_name"] or p["username"], "candidate": (cand["name"] if cand else "") or f"#{s['candidate_id']}",
                        "vacancy": vac["title"] if vac else "", "when": local.strftime("%Y-%m-%d %H:%M")}, candidate_id=s["candidate_id"])
                except Exception:  # noqa: BLE001
                    import logging
                    logging.getLogger("cvats").warning("calendar_deleted_notice_failed schedule=%s", s["id"])
    return changed


def deleted_events_loop() -> None:
    """CALENDAR_DELETED_CHECK_MIN (standart 15, 0 = söndürülüb) dəqiqədən bir yoxlama."""
    import logging
    while True:
        try:
            minutes = int(_env("CALENDAR_DELETED_CHECK_MIN", "15") or 15)
        except ValueError:
            minutes = 15
        if minutes <= 0:
            return
        time.sleep(minutes * 60)
        try:
            check_deleted_events()
        except Exception:  # noqa: BLE001
            logging.getLogger("cvats").exception("calendar_deleted_check_failed")


def busy_at(uid: int, start: datetime, minutes: int) -> bool:
    """Check linked calendars using existing event-read permissions; fail closed."""
    end = start + timedelta(minutes=minutes)
    for link in links_for(uid):
        if not link["connected"]: continue
        provider = link['provider']
        headers = {'Authorization': 'Bearer ' + _access_token(uid, provider)}
        try:
            if provider == 'google':
                url = 'https://www.googleapis.com/calendar/v3/calendars/primary/events'
                params = {'timeMin': _iso(start)+'Z', 'timeMax': _iso(end)+'Z', 'singleEvents': 'true', 'maxResults': 250, 'fields': 'nextPageToken,items(status,transparency)'}
            elif provider == 'microsoft':
                url = 'https://graph.microsoft.com/v1.0/me/calendarView'
                params = {'startDateTime': _iso(start)+'Z', 'endDateTime': _iso(end)+'Z', '$top': 100, '$select': 'showAs,isCancelled'}
            else:
                raise CalendarError('Naməlum təqvim')
            response = httpx.get(url, headers=headers, params=params, timeout=TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if provider == 'google':
                if data.get('nextPageToken') or any(e.get('status')!='cancelled' and e.get('transparency')!='transparent' for e in data['items']): return True
            elif data.get('@odata.nextLink') or any(not e.get('isCancelled') and e.get('showAs')!='free' for e in data['value']): return True
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise CalendarError('Təqvim boşluğu yoxlanmadı') from exc
    return False


def _events(uid: int, start: datetime, end: datetime) -> list[tuple[datetime, datetime, str | None]]:
    """[start, end) aralığında qoşulmuş təqvimlərdəki məşğul vaxtlar (UTC, naive). Xəta olsa CalendarError (fail closed).
    Yalnız planlaşdırmanı sürətləndirir: son qərarı yenə busy_at() verir. Bütün günlük hadisələr və səhifələnmiş
    nəticələr bütün aralığı məşğul sayır."""
    out: list[tuple[datetime, datetime, str | None]] = []
    for link in links_for(uid):
        if not link["connected"]:
            continue
        provider = link["provider"]
        headers = {"Authorization": "Bearer " + _access_token(uid, provider)}
        try:
            if provider == "google":
                url = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
                params = {"timeMin": _iso(start) + "Z", "timeMax": _iso(end) + "Z", "singleEvents": "true", "maxResults": 250,
                          "fields": "nextPageToken,items(id,status,transparency,start,end)"}
            elif provider == "microsoft":
                url = "https://graph.microsoft.com/v1.0/me/calendarView"
                params = {"startDateTime": _iso(start) + "Z", "endDateTime": _iso(end) + "Z", "$top": 100,
                          "$select": "id,showAs,isCancelled,start,end"}
                headers["Prefer"] = 'outlook.timezone="UTC"'
            else:
                raise CalendarError("Naməlum təqvim")
            response = httpx.get(url, headers=headers, params=params, timeout=TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if provider == "google":
                if data.get("nextPageToken"):
                    out.append((start, end, None))
                    continue
                for e in data["items"]:
                    if e.get("status") == "cancelled" or e.get("transparency") == "transparent":
                        continue
                    s, f = e["start"], e["end"]
                    if "dateTime" in s:
                        a = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00"))
                        b = datetime.fromisoformat(f["dateTime"].replace("Z", "+00:00"))
                        out.append((a.astimezone(timezone.utc).replace(tzinfo=None), b.astimezone(timezone.utc).replace(tzinfo=None), e.get("id")))
                    else:  # bütün günlük hadisə
                        out.append((datetime.fromisoformat(s["date"]) - timedelta(hours=14), datetime.fromisoformat(f["date"]) + timedelta(hours=12), e.get("id")))
            else:
                if data.get("@odata.nextLink"):
                    out.append((start, end, None))
                    continue
                for e in data["value"]:
                    if e.get("isCancelled") or e.get("showAs") == "free":
                        continue
                    out.append((datetime.fromisoformat(e["start"]["dateTime"][:19]), datetime.fromisoformat(e["end"]["dateTime"][:19]), e.get("id")))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise CalendarError("Təqvim boşluğu yoxlanmadı") from exc
    return out


def busy_intervals(uid: int, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """[start, end) aralığında qoşulmuş təqvimlərdəki məşğul vaxtlar (UTC, naive). Xəta olsa CalendarError (fail closed)."""
    return [(a, b) for a, b, _ in _events(uid, start, end)]
