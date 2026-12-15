import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
import base64
import urllib.parse
import urllib.request
from collections import Counter
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from dotenv import load_dotenv

load_dotenv()
import observability
observability.configure_logging()

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import accounts
import ai_usage
import auth
import backup
import calsync
import db
import inbox
import job_queue
import mailer
import privacy
import sessions
import semantic
from analyzer import (
    detect_injection,
    extract_cv,
    find_quotes,
    generate_criteria,
    generate_interview_questions,
    normalize_weights,
    regex_contact,
    score_cv,
)
from parser import ALLOWED_EXT, extract_text, extract_text_ex, extract_text_local, signature_ok

UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "10"))
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "3"))
APP_PASSWORD = os.getenv("APP_PASSWORD", "")  # köhnə tək-parol rejimi: yalnız ilk admini yaratmaq üçün
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "") or APP_PASSWORD
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "180"))  # 0 = avtomatik silmə söndürülüb
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"  # HTTPS arxasında 1 yaz
TRUST_PROXY = os.getenv("TRUST_PROXY", "0") == "1"  # nginx/Render/Railway arxasında 1 yaz
if db.using_postgres() and not os.getenv("SECRET_KEY", "").strip():
    raise RuntimeError("PostgreSQL rejimində SECRET_KEY .env daxilində mütləq təyin edilməlidir")
SECRET_KEY = auth.load_secret(db.DB_PATH)
ROLES = ("admin", "hr", "viewer")
limiter = auth.RateLimiter()

STAGES = ["New", "Shortlisted", "Interview", "Offer", "Accepted", "Rejected", "Withdrawn"]
DECISION_AZ = {"shortlist": "Uyğundur", "review": "Yoxlanmalıdır", "reject": "Aşağı uyğunluq"}

os.makedirs(UPLOAD_DIR, exist_ok=True)
db.init()
executor = ThreadPoolExecutor(max_workers=MAX_WORKERS)
logger = logging.getLogger("cvats")


def _enqueue_candidate(cid: int, rescore: bool = False, actor_name: str | None = None):
    """Use Redis/RQ in production when configured, otherwise the local pool."""
    try:
        return job_queue.enqueue_candidate(
            cid, rescore, actor_name,
            local_submit=executor.submit, local_function=process_candidate,
        )
    except Exception:
        # Keep the DB row queued. The periodic recovery loop retries when Redis returns.
        logger.exception("Namizəd %s növbəyə əlavə edilə bilmədi; DB-də queued qalır", cid)
        return None


@asynccontextmanager
async def lifespan(_app):
    bootstrap_admin()
    import durable
    stop_operations = threading.Event()
    worker = threading.Thread(target=durable.loop, args=(stop_operations,), daemon=True)
    worker.start()
    threading.Thread(target=_purge_loop, daemon=True).start()
    threading.Thread(target=calsync.deleted_events_loop, daemon=True, name="calendar-deleted-check").start()
    if backup.enabled():
        threading.Thread(target=backup.loop, daemon=True).start()
    if inbox.configured() and inbox.poll_minutes() > 0:
        threading.Thread(target=inbox.poll_loop, daemon=True).start()
    if job_queue.redis_enabled():
        threading.Thread(target=_queue_recovery_loop, daemon=True, name="queue-recovery").start()
    if semantic.enabled():
        threading.Thread(target=_semantic_backfill_loop, daemon=True, name="semantic-backfill").start()
    try:
        yield
    finally:
        stop_operations.set()
        worker.join(timeout=2)


app = FastAPI(title="CV ATS", lifespan=lifespan)


def _init_sentry():
    """SENTRY_DSN verilibsə xətaları Sentry-yə göndərir. Namizəd məlumatı getməsin deyə sorğu məzmunu, cookie və başlıqlar silinir."""
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return
    try:
        import sentry_sdk
    except ImportError:
        print("SENTRY_DSN verilib, amma sentry-sdk qurulmayıb (pip install sentry-sdk)")
        return

    sentry_sdk.init(
        dsn=dsn, environment=os.getenv("SENTRY_ENV", "production"),
        send_default_pii=False, include_local_variables=False, max_request_body_size="never",
        traces_sample_rate=float(os.getenv("SENTRY_TRACES", "0") or 0),
        before_send=observability.scrub_event, before_send_transaction=observability.scrub_transaction,
    )


_init_sentry()


import compare  # noqa: E402
import dedupe  # noqa: E402
import hiring  # noqa: E402
import identity  # noqa: E402
import insights  # noqa: E402
import reports  # noqa: E402
from routers import (candidate_portal as candidate_portal_routes, candidates as candidate_routes,
                     email as email_routes, mailbox as mailbox_routes, ops as ops_routes,
                     privacy as privacy_routes, references as reference_routes,
                     semantic_search as semantic_routes)  # noqa: E402

app.include_router(ops_routes.router)
app.include_router(candidate_routes.router)
app.include_router(candidate_portal_routes.router)
app.include_router(semantic_routes.router)
app.include_router(privacy_routes.router)
app.include_router(email_routes.router)
app.include_router(reference_routes.router)
app.include_router(mailbox_routes.router)
app.include_router(hiring.router)
import stage9, autoflow
app.include_router(stage9.router)
app.include_router(autoflow.router)
app.include_router(insights.router)
app.include_router(dedupe.router)
app.include_router(reports.router)
app.include_router(compare.router)
app.include_router(calsync.router)

# Backwards-compatible names for internal modules/tests that call the handlers directly.
VacancyIn = candidate_routes.VacancyIn
StatusIn = candidate_routes.StatusIn
StageIn = candidate_routes.StageIn
NoteIn = candidate_routes.NoteIn
GenIn = candidate_routes.GenIn
PublicToggle = candidate_routes.PublicToggle
stages = candidate_routes.stages
api_generate_criteria = candidate_routes.api_generate_criteria
create_vacancy = candidate_routes.create_vacancy
list_vacancies = candidate_routes.list_vacancies
update_vacancy = candidate_routes.update_vacancy
vacancy_versions = candidate_routes.vacancy_versions
delete_vacancy = candidate_routes.delete_vacancy
set_vacancy_status = candidate_routes.set_vacancy_status
rescore = candidate_routes.rescore
upload_cvs = candidate_routes.upload_cvs
set_public = candidate_routes.set_public
public_vacancy = candidate_routes.public_vacancy
public_apply = candidate_routes.public_apply
list_candidates = candidate_routes.list_candidates
progress = candidate_routes.progress
candidate_detail = candidate_routes.candidate_detail
refresh_quotes = candidate_routes.refresh_quotes
candidate_file = candidate_routes.candidate_file
set_stage = candidate_routes.set_stage
add_note = candidate_routes.add_note
interview_questions = candidate_routes.interview_questions
reprocess = candidate_routes.reprocess
delete_candidate = candidate_routes.delete_candidate


# =============================================================== giriş (hesablar və rollar)
LOCAL_USER = {"id": 0, "username": "local", "display_name": "Lokal", "role": "admin"}


def bootstrap_admin():
    """Baza boşdursa və ADMIN_PASSWORD (və ya köhnə APP_PASSWORD) verilibsə, ilk admini yaradır.
    ADMIN_EMAIL (server sahibinin .env-i) verilibsə, admin hesabının boş emaili təsdiqlənmiş kimi yazılır."""
    admin_email = os.getenv("ADMIN_EMAIL", "").strip()
    with db.conn() as c:
        n = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        if n == 0 and not ADMIN_PASSWORD and (COOKIE_SECURE or TRUST_PROXY or os.getenv("PUBLIC_BASE_URL", "").startswith("https://")):
            raise RuntimeError("ADMIN_PASSWORD boşdur, amma sistem serverdə (HTTPS/proxy) işləyir: giriş olmadan bütün namizəd məlumatı açıq qalardı. .env-də ADMIN_PASSWORD yazın.")
        if n == 0 and ADMIN_PASSWORD:
            c.execute(
                "INSERT INTO users(username, display_name, password_hash, role, email) VALUES(?,?,?,'admin',?)",
                (ADMIN_USERNAME, ADMIN_USERNAME, auth.hash_password(ADMIN_PASSWORD), admin_email if mailer.valid_email(admin_email) else None),
            )
        elif admin_email and mailer.valid_email(admin_email):
            c.execute(
                "UPDATE users SET email=?, email_verified=1 WHERE lower(username)=? AND role='admin' AND (email IS NULL OR email='') "
                "AND NOT EXISTS (SELECT 1 FROM users WHERE lower(email)=?)",
                (admin_email, ADMIN_USERNAME.lower(), admin_email.lower()),
            )


def auth_enabled() -> bool:
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) n FROM users WHERE active=1").fetchone()["n"] > 0


def client_ip(request: Request) -> str:
    if TRUST_PROXY:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "?"


def current_user(request: Request):
    parsed = auth.parse_token_full(SECRET_KEY, request.cookies.get("ats_session", ""))
    if not parsed or not parsed[2]:
        return None
    uid, pwv, sid = parsed
    with db.conn() as c:
        u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        if not u or auth.pw_version(u["password_hash"]) != pwv or not sessions.valid(c, sid, uid):
            return None
    return {"sid": sid, 
        "id": u["id"], "username": u["username"], "display_name": u["display_name"] or u["username"], "role": u["role"],
        "email": u["email"] or "",
    }


def actor(request: Request) -> str:
    u = getattr(request.state, "user", None)
    return (u or LOCAL_USER)["username"]


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                               "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    request.state.user = None
    if request.method not in ("GET", "HEAD", "OPTIONS"):  # CSRF: başqa saytdan gələn dəyişdirici sorğular rədd edilir
        origin = request.headers.get("origin")
        if origin and origin != "null":
            allowed = {request.headers.get("host", "")}
            if TRUST_PROXY:  # X-Forwarded-Host yalnız etibarlı proxy (Caddy) arxasında nəzərə alınır
                allowed.add(request.headers.get("x-forwarded-host", ""))
            allowed.discard("")
            base = os.getenv("PUBLIC_BASE_URL", "").strip()
            if base:
                allowed.add(urlsplit(base).netloc)
            if urlsplit(origin).netloc not in allowed:
                return JSONResponse({"detail": "Sorğu başqa saytdan gəlir"}, status_code=403)
    open_paths = ("/api/login", "/api/auth-status", "/api/logout", "/api/sso/google/start", "/api/sso/google/callback",
                  "/api/sso/microsoft/start", "/api/sso/microsoft/callback", "/api/password-reset/request",
                  "/api/password-reset/info", "/api/password-reset/confirm",
                  "/api/verify/info", "/api/verify/confirm", "/api/verify/resend", "/api/confirm/info", "/api/confirm/apply")
    if path.startswith("/api/") and not path.startswith("/api/public/") and path not in open_paths:
        if auth_enabled():
            user = current_user(request)
            if not user:
                return JSONResponse({"detail": "Giriş tələb olunur"}, status_code=401)
            request.state.user = user
            own_account = path == "/api/me" or path.startswith("/api/me/")  # hər rol öz hesabını idarə edə bilər
            viewer_ok = own_account or path.startswith("/api/approvals/") or re.fullmatch(r"/api/candidates/\d+/scorecard", path) is not None  # hiring manager: öz hesabı, təsdiq qərarı, scorecard
            if request.method not in ("GET", "HEAD") and user["role"] == "viewer" and not viewer_ok:
                return JSONResponse({"detail": "Bu rolun yalnız baxmaq icazəsi var"}, status_code=403)
            if (path.startswith("/api/users") or path.startswith("/api/activity") or path.startswith("/api/backup") or path.startswith("/api/admin/")) and user["role"] != "admin":
                return JSONResponse({"detail": "Yalnız admin bu bölməyə baxa bilər"}, status_code=403)
        else:
            if path.startswith("/api/backup"):
                return JSONResponse(
                    {"detail": "Backup üçün autentifikasiya tələb olunur"},
                    status_code=401,
                )
            request.state.user = LOCAL_USER
    resp = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)

    private_pages = {
        "/offer.html", "/schedule.html", "/status.html",
        "/reset.html", "/verify.html", "/confirm.html",
        "/my-data.html",
    }
    private_api_prefixes = (
        "/api/public/",
        "/api/password-reset/",
        "/api/verify/",
        "/api/confirm/",
    )
    if path in private_pages or path.startswith(private_api_prefixes):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"

    return resp


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        route = getattr(request.scope.get("route"), "path", "unmatched")
        logger.exception("http_request_failed", extra={"http_method": request.method, "route": route})
        raise
    route = getattr(request.scope.get("route"), "path", "unmatched")
    if route.startswith("/api/") or route == "/healthz":
        logger.info("http_request", extra={
            "http_method": request.method, "route": route,
            "status_code": response.status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        })
    return response

class LoginIn(BaseModel):
    username: str = ""
    password: str


@app.get("/api/auth-status")
def auth_status(request: Request):
    required = auth_enabled()
    user = current_user(request) if required else LOCAL_USER
    return {
        "required": required,
        "authed": bool(user),
        "user": user,
        "retention_days": RETENTION_DAYS,
        "tz_offset_hours": int(os.getenv("INTERVIEW_UTC_OFFSET", "4")),
        "tz_label": os.getenv("INTERVIEW_TZ_LABEL", "Bakı (UTC+4)"),
        "mail": mailer.status(),
        "reset_available": mailer.configured() and bool(mailer.base_url()),
        "register_open": bool(required and accounts.registration_open()),
        "sso": {"google": bool(os.getenv("GOOGLE_SSO_CLIENT_ID") and os.getenv("GOOGLE_SSO_CLIENT_SECRET")),
                "microsoft": bool(os.getenv("MICROSOFT_SSO_CLIENT_ID") and os.getenv("MICROSOFT_SSO_CLIENT_SECRET"))},
    }


@app.post("/api/login")
def login(body: LoginIn, request: Request):
    uname = (body.username or ADMIN_USERNAME).strip().lower()
    ip, ua = client_ip(request), request.headers.get("user-agent", "")[:300]
    if not (limiter.hit(f"login-ip:{ip}", 20, 600) and limiter.hit(f"login-user:{uname}", 8, 600)):
        raise HTTPException(429, sessions.LOCK_MSG)
    with db.conn() as c:
        u = c.execute("SELECT * FROM users WHERE (lower(username)=? OR lower(email)=?) AND active=1 ORDER BY id LIMIT 1", (uname, uname)).fetchone()
        pend = None if u else c.execute("SELECT * FROM users WHERE approval='pending' AND email_verified=1 AND (lower(username)=? OR lower(email)=?) ORDER BY id LIMIT 1", (uname, uname)).fetchone()
        locked = bool(u) and sessions.is_locked(c, u["id"])
        if locked:
            sessions.log(c, "login_blocked", u, detail="hesab kilidlidir", ip=ip, ua=ua)
    if locked:  # kilid zamanı düzgün parol da qəbul olunmur; cavab ümumi qalır
        raise HTTPException(429, sessions.LOCK_MSG)

    def fail(why: str, msg: str):
        newly, admins = False, []
        with db.conn() as c:
            if u:
                newly = sessions.register_failure(c, u["id"])
            sessions.log(c, "login_fail", u, username=uname, detail=why, ip=ip, ua=ua)
            if newly:
                sessions.log(c, "lockout", u, detail=f"{sessions.LOCK_AFTER} uğursuz cəhd, {sessions.LOCK_MIN} dəq kilid", ip=ip, ua=ua)
                admins = sessions.admin_emails(c)
        if newly:
            sessions.alert_lockout(admins, u, ip)
        raise HTTPException(401, msg)

    if pend and auth.verify_password(body.password, pend["password_hash"]):  # qeydiyyat edib, admin təsdiqini gözləyir
        limiter.refund(f"login-user:{uname}")
        return JSONResponse({"detail": "Qeydiyyatınız admin təsdiqini gözləyir. Təsdiqlənəndə emailinizə məktub gələcək", "code": "pending"}, status_code=403)
    ok = auth.verify_password(body.password, u["password_hash"] if u else "scrypt$00$00")
    if not (u and ok):
        fail("parol yanlışdır", "İstifadəçi adı/email və ya parol yanlışdır")
    if not u["email_verified"]:  # parol düzgündür, amma email təsdiqlənməyib: giriş yoxdur
        limiter.refund(f"login-user:{uname}")
        return JSONResponse({"detail": "Email ünvanınız hələ təsdiqlənməyib. Təsdiq məktubundakı linkə daxil olun", "code": "unverified"}, status_code=403)
    limiter.reset(f"login-user:{uname}")
    with db.conn() as c:
        sessions.reset_failures(c, u["id"])
        seen_ip = sessions.ip_seen(c, u["id"], ip)
        sid = sessions.create(c, u["id"], ip, ua)
        is_new, dev = sessions.check_device(c, u["id"], request.cookies.get("ats_device", ""))
        is_new = is_new and not seen_ip  # tanış IP-dən girişdə (cookie silinsə də) bildiriş göndərilmir
        sessions.log(c, "login_ok", u, detail="yeni cihaz" if is_new else "", ip=ip, ua=ua)
    if is_new:
        sessions.notify_new_device(u, ip, ua)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        "ats_session", auth.make_token(SECRET_KEY, u["id"], u["password_hash"], sid=sid),
        httponly=True, samesite="lax", secure=COOKIE_SECURE, max_age=7 * 24 * 3600,
    )
    resp.set_cookie("ats_device", dev, httponly=True, samesite="lax", secure=COOKIE_SECURE, max_age=365 * 24 * 3600)
    return resp


# =============================================================== SSO (Google / Microsoft OAuth)
_SSO_USED = set()


def _sso_config(provider: str):
    if provider == "google":
        return {
            "client": os.getenv("GOOGLE_SSO_CLIENT_ID", ""),
            "secret": os.getenv("GOOGLE_SSO_CLIENT_SECRET", ""),
            "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
            "token": "https://oauth2.googleapis.com/token",
            "redirect": "/api/sso/google/callback",
        }
    return {
        "client": os.getenv("MICROSOFT_SSO_CLIENT_ID", ""),
        "secret": os.getenv("MICROSOFT_SSO_CLIENT_SECRET", ""),
        "tenant": os.getenv("MICROSOFT_SSO_TENANT", "common"),
        "authorize": f"https://login.microsoftonline.com/{os.getenv('MICROSOFT_SSO_TENANT', 'common')}/oauth2/v2.0/authorize",
        "token": f"https://login.microsoftonline.com/{os.getenv('MICROSOFT_SSO_TENANT', 'common')}/oauth2/v2.0/token",
        "redirect": "/api/sso/microsoft/callback",
    }


def _sso_base(request: Request) -> str:
    return os.getenv("PUBLIC_BASE_URL", "").rstrip("/") or str(request.base_url).rstrip("/")


def _sso_state(provider: str, nonce: str) -> str:
    raw = f"{provider}.{int(time.time())}.{nonce}"
    sig = hmac.new(SECRET_KEY.encode(), raw.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{raw}.{sig}".encode()).decode().rstrip("=")


def _sso_verify(state: str, provider: str, browser_nonce: str = ""):
    try:
        raw = base64.urlsafe_b64decode(state + "=" * (-len(state) % 4)).decode()
        p, ts, nonce, sig = raw.split(".")
        payload = f"{p}.{ts}.{nonce}"
        expected = hmac.new(SECRET_KEY.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if (p != provider or abs(time.time() - int(ts)) > 600
                or not hmac.compare_digest(sig, expected)
                or not browser_nonce or not hmac.compare_digest(nonce, browser_nonce)):
            return False
        if nonce in _SSO_USED:
            return False
        _SSO_USED.add(nonce)
        if len(_SSO_USED) > 10000:
            _SSO_USED.clear()
        return True
    except Exception:
        return False


def _http_json(url: str, data=None, headers=None):
    if urllib.parse.urlsplit(url).scheme != "https":  # yalnız SSO provayderlərinin HTTPS endpoint-ləri (file:/ və s. bloklanır)
        raise HTTPException(400, "SSO provayderi ilə əlaqə alınmadı")
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data is not None else None,
                                 headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as response:  # nosec B310 - sxem yuxarıda https ilə məhdudlaşdırılıb
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise HTTPException(400, "SSO provayderi ilə əlaqə alınmadı") from exc


def _sso_start(provider: str, request: Request):
    cfg = _sso_config(provider)
    if not cfg["client"] or not cfg["secret"]:
        raise HTTPException(503, f"{provider.title()} SSO konfiqurasiya edilməyib")
    nonce = secrets.token_urlsafe(24)
    state = _sso_state(provider, nonce)
    redirect_uri = _sso_base(request) + cfg["redirect"]
    scope = "openid email profile" if provider == "google" else "openid email profile User.Read"
    params = {"client_id": cfg["client"], "redirect_uri": redirect_uri, "response_type": "code",
              "scope": scope, "state": state}
    if provider == "google":
        params.update({"access_type": "online", "prompt": "select_account"})
    response = RedirectResponse(cfg["authorize"] + "?" + urllib.parse.urlencode(params))
    response.set_cookie(
        f"ats_sso_{provider}", nonce, max_age=600, httponly=True, samesite="lax",
        secure=COOKIE_SECURE, path=cfg["redirect"],
    )
    return response


from fastapi.responses import RedirectResponse


@app.get("/api/sso/google/start")
def google_sso_start(request: Request):
    return _sso_start("google", request)


@app.get("/api/sso/microsoft/start")
def microsoft_sso_start(request: Request):
    return _sso_start("microsoft", request)


def _sso_callback(provider: str, request: Request, code: str, state: str):
    browser_nonce = request.cookies.get(f"ats_sso_{provider}", "")
    if not code or not _sso_verify(state, provider, browser_nonce):
        response = RedirectResponse("/?sso=invalid_state")
        response.delete_cookie(f"ats_sso_{provider}", path=_sso_config(provider)["redirect"])
        return response
    cfg = _sso_config(provider)
    redirect_uri = _sso_base(request) + cfg["redirect"]
    token = _http_json(cfg["token"], {
        "client_id": cfg["client"], "client_secret": cfg["secret"], "code": code,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
        "scope": "openid email profile" if provider == "google" else "openid email profile User.Read",
    })
    access = token.get("access_token")
    if not access:
        response = RedirectResponse("/?sso=token_error")
        response.delete_cookie(f"ats_sso_{provider}", path=cfg["redirect"])
        return response
    if provider == "google":
        profile = _http_json("https://openidconnect.googleapis.com/v1/userinfo", headers={"Authorization": f"Bearer {access}"})
        email = (profile.get("email") or "").strip().lower()
        verified = profile.get("email_verified") is True
        display = profile.get("name") or email
    else:
        profile = _http_json("https://graph.microsoft.com/v1.0/me?$select=displayName,mail,userPrincipalName",
                             headers={"Authorization": f"Bearer {access}"})
        email = (profile.get("mail") or profile.get("userPrincipalName") or "").strip().lower()
        verified = bool(email and "@" in email)
        display = profile.get("displayName") or email
    if not verified or not mailer.valid_email(email):
        response = RedirectResponse("/?sso=email_unverified")
        response.delete_cookie(f"ats_sso_{provider}", path=cfg["redirect"])
        return response
    with db.conn() as c:
        u = c.execute("SELECT * FROM users WHERE lower(email)=? AND active=1 AND email_verified=1 AND approval='approved'", (email,)).fetchone()
        if not u:
            response = RedirectResponse("/?sso=account_not_found")
            response.delete_cookie(f"ats_sso_{provider}", path=cfg["redirect"])
            return response
        if sessions.is_locked(c, u["id"]):
            response = RedirectResponse("/?sso=account_locked")
            response.delete_cookie(f"ats_sso_{provider}", path=cfg["redirect"])
            return response
        ip, ua = client_ip(request), request.headers.get("user-agent", "")[:300]
        sid = sessions.create(c, u["id"], ip, ua)
        sessions.log(c, "login_ok", u, detail=f"{provider.title()} SSO", ip=ip, ua=ua)
    response = RedirectResponse("/")
    response.set_cookie("ats_session", auth.make_token(SECRET_KEY, u["id"], u["password_hash"], sid=sid),
                        httponly=True, samesite="lax", secure=COOKIE_SECURE, max_age=7 * 24 * 3600)
    response.delete_cookie(f"ats_sso_{provider}", path=cfg["redirect"])
    return response


@app.get("/api/sso/google/callback")
def google_sso_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        response = RedirectResponse("/?sso=cancelled")
        response.delete_cookie("ats_sso_google", path="/api/sso/google/callback")
        return response
    return _sso_callback("google", request, code, state)


@app.get("/api/sso/microsoft/callback")
def microsoft_sso_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error:
        response = RedirectResponse("/?sso=cancelled")
        response.delete_cookie("ats_sso_microsoft", path="/api/sso/microsoft/callback")
        return response
    return _sso_callback("microsoft", request, code, state)


@app.post("/api/logout")
def logout(request: Request):
    parsed = auth.parse_token_full(SECRET_KEY, request.cookies.get("ats_session", ""))
    if parsed and parsed[2]:
        with db.conn() as c:
            if sessions.revoke(c, parsed[0], sid=parsed[2]):
                sessions.log(c, "logout", c.execute("SELECT id, username FROM users WHERE id=?", (parsed[0],)).fetchone(), ip=client_ip(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("ats_session")
    return resp


# ---------------------------------------------------------------- istifadəçilərin idarəsi (yalnız admin)
class UserIn(BaseModel):
    username: str
    password: str
    role: str = "hr"
    display_name: str = ""
    email: str = ""


class UserPatch(BaseModel):
    role: str | None = None
    active: bool | None = None
    password: str | None = None
    display_name: str | None = None
    email: str | None = None
    unlock: bool | None = None
    resend_verify: bool | None = None


def _check_password_strength(pw: str):
    weak = accounts.weak_password(pw)
    if weak:
        raise HTTPException(400, weak)


def _active_admins(c, excluding: int | None = None) -> int:
    q = "SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1"
    args = ()
    if excluding is not None:
        q += " AND id<>?"
        args = (excluding,)
    return c.execute(q, args).fetchone()["n"]


@app.get("/api/users")
def list_users():
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, username, display_name, role, active, created_at, email, email_verified, approval, (locked_until IS NOT NULL AND locked_until > datetime('now')) AS locked FROM users ORDER BY id"
        ).fetchall()
        pres = {r["user_id"]: r for r in c.execute(
            "SELECT user_id, COUNT(*) AS n, MAX(last_seen) AS last_seen, "
            "MAX(CASE WHEN last_seen > datetime('now','-10 minutes') THEN 1 ELSE 0 END) AS online "
            "FROM sessions WHERE revoked_at IS NULL AND expires_at > datetime('now') GROUP BY user_id"
        ).fetchall()}
        last = {r["user_id"]: r["t"] for r in c.execute("SELECT user_id, MAX(last_seen) AS t FROM sessions GROUP BY user_id").fetchall()}
    out = []
    for r in rows:
        p = pres.get(r["id"])
        out.append({**dict(r), "email": r["email"] or "", "email_verified": bool(r["email_verified"]),
                    "locked": bool(r["locked"]), "online": bool(p and p["online"]), "sessions": int(p["n"]) if p else 0,
                    "last_seen": (p["last_seen"] if p else last.get(r["id"]))})
    return out


@app.post("/api/users")
def create_user(u: UserIn, request: Request):
    name = u.username.strip().lower()
    if not accounts.USERNAME_RE.fullmatch(name):
        raise HTTPException(400, "İstifadəçi adı 2-15 simvol olmalıdır (latın hərfləri, rəqəm, . _ -)")
    if u.role not in ROLES:
        raise HTTPException(400, "Yanlış rol")
    _check_password_strength(u.password)
    email = u.email.strip()
    if not mailer.valid_email(email):
        raise HTTPException(400, "Email ünvanı yazın: təsdiq məktubu ora gedəcək")
    with db.conn() as c:
        if c.execute("SELECT 1 FROM users WHERE lower(username)=?", (name,)).fetchone():
            raise HTTPException(400, "Bu istifadəçi adı artıq var")
        if accounts.email_taken(c, email):
            raise HTTPException(400, "Bu email artıq başqa hesabdadır")
        cur = c.execute(
            "INSERT INTO users(username, display_name, password_hash, role, email, email_verified) VALUES(?,?,?,?,?,0)",
            (name, u.display_name.strip() or name, auth.hash_password(u.password), u.role, email),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
        link = accounts.send_activation(c, row)
        sessions.log(c, "user_created", row, detail=f"rol: {u.role}", ip=client_ip(request), ua=request.headers.get("user-agent", ""))
    mail = accounts.mail_activation(row, link)
    # SMTP qurulmayıbsa admin linki əllə göndərə bilsin
    return {"id": cur.lastrowid, "mail": mail, "link": link if mail != "sent" else ""}


@app.delete("/api/users/{uid}")
def delete_user(uid: int, request: Request):
    me = request.state.user
    if not me or me["role"] != "admin" or not me["id"]:
        raise HTTPException(403, "Yalnız hesabla daxil olmuş admin istifadəçi silə bilər")
    with db.conn() as c:
        if db.using_postgres():
            c.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
        else:
            c.execute("BEGIN IMMEDIATE")
        admin = c.execute("SELECT id FROM users WHERE id=? AND role='admin' AND active=1", (me["id"],)).fetchone()
        if not admin:
            raise HTTPException(403, "Admin icazəsi yoxdur")
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "İstifadəçi tapılmadı")
        if uid == me["id"]:
            raise HTTPException(400, "Öz hesabınızı silə bilməzsiniz")
        if u["role"] == "admin" and _active_admins(c, uid) == 0:
            raise HTTPException(400, "Sonuncu aktiv admini silmək olmaz")
        if c.execute("SELECT 1 FROM schedules WHERE created_by_id=? AND (status IN ('open','booked') OR (cal_json IS NOT NULL AND cal_json NOT IN ('','[]'))) LIMIT 1", (uid,)).fetchone():
            raise HTTPException(409, "Əvvəl bu hesabın açıq/təsdiqlənmiş müsahibələrini və Calendar hadisələrini həll edin")
        if c.execute("SELECT 1 FROM offer_responses WHERE created_by_id=? AND status='pending' AND deadline_at > datetime('now') LIMIT 1", (uid,)).fetchone():
            raise HTTPException(409, "Əvvəl bu hesabın gözləyən iş təkliflərini həll edin")
        for table in ("sessions", "known_devices", "password_resets", "email_actions", "recovery_codes", "calendar_links"):
            c.execute(f"DELETE FROM {table} WHERE user_id=?", (uid,))
        c.execute("UPDATE approvals SET status='cancelled' WHERE assignee_id=? AND status='pending'", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
        sessions.log(c, "user_deleted", me, detail=f"Silinən hesab #{uid}: {u['username']}", ip=client_ip(request))
    return {"ok": True}


@app.patch("/api/users/{uid}")
def update_user(uid: int, p: UserPatch, request: Request):
    with db.conn() as c:
        u = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "İstifadəçi tapılmadı")
        me = request.state.user["id"]
        new_role = p.role if p.role is not None else u["role"]
        new_active = (1 if p.active else 0) if p.active is not None else u["active"]
        if new_role not in ROLES:
            raise HTTPException(400, "Yanlış rol")
        if u["approval"] == "pending":
            raise HTTPException(400, "Bu qeydiyyat sorğusudur: əvvəl \"Təsdiqlə\" və ya \"Rədd et\" ilə həll edin")
        if (new_role != "admin" or not new_active) and u["role"] == "admin" and _active_admins(c, uid) == 0:
            raise HTTPException(400, "Sonuncu aktiv admini söndürmək və ya rolunu endirmək olmaz")
        if uid == me and not new_active:
            raise HTTPException(400, "Özünüzü söndürə bilməzsiniz")
        sets, vals = ["role=?", "active=?"], [new_role, new_active]
        if p.display_name is not None:
            sets.append("display_name=?")
            vals.append(p.display_name.strip() or u["username"])
        if p.password:
            _check_password_strength(p.password)
            sets.append("password_hash=?")
            vals.append(auth.hash_password(p.password))
        pending_email = None
        if p.email is not None:
            email = p.email.strip()
            if email.lower() != (u["email"] or "").lower():
                if not mailer.valid_email(email):
                    raise HTTPException(400, "Email ünvanı yanlışdır")
                if accounts.email_taken(c, email, uid):
                    raise HTTPException(400, "Bu email artıq başqa hesabdadır")
                if not accounts.mail_ready():
                    raise HTTPException(400, "Email dəyişikliyi təsdiq tələb edir, amma email göndərişi qurulmayıb (SMTP, PUBLIC_BASE_URL)")
                pending_email = email
        c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*vals, uid))
        if p.unlock:
            sessions.reset_failures(c, uid)
        if p.password:
            sessions.revoke(c, uid)
        changes = [n for n, v in (("rol", p.role), ("status", p.active), ("parol", p.password), ("ad", p.display_name), ("kilid açıldı", p.unlock)) if v not in (None, False, "")]
        sessions.log(c, "user_updated", u, detail=", ".join(changes), ip=client_ip(request), ua=request.headers.get("user-agent", ""))
        out = {"ok": True}
        em_tok = accounts.request_change(c, u, "change_email", pending_email) if pending_email else None
        act_link = accounts.send_activation(c, u) if (p.resend_verify and not u["email_verified"] and u["email"]) else None
    # məktublar tranzaksiyadan sonra göndərilir
    if em_tok:
        out["email_pending"] = accounts.send_change_mail(u, "change_email", em_tok, pending_email)
    if act_link:
        out["mail"] = accounts.mail_activation(u, act_link)
        out["link"] = act_link if out["mail"] != "sent" else ""
    return out


# ---------------------------------------------------------------- açıq qeydiyyat (admin təsdiqi ilə)
class RegisterIn(BaseModel):
    username: str
    display_name: str = ""
    email: str
    password: str
    code: str = ""  # admin-in verdiyi qeydiyyat kodu


class RegisterConfirmIn(BaseModel):
    token: str
    password: str = ""


class ApproveIn(BaseModel):
    role: str = "viewer"


def _need_registration():
    if not (accounts.registration_open() and auth_enabled()):
        raise HTTPException(404, "Açıq qeydiyyat bağlıdır")


@app.post("/api/public/register")
def public_register(b: RegisterIn, request: Request):
    _need_registration()
    ip = client_ip(request)
    if not (limiter.hit(f"reg-ip:{ip}", 5, 3600) and limiter.hit("reg-all", 60, 86400)):
        raise HTTPException(429, "Çox sorğu verildi. Bir az sonra yenidən yoxlayın")
    if not accounts.registration_code_ok(b.code):
        raise HTTPException(400, "Qeydiyyat kodu yanlışdır. Kodu admindən alın")
    name = b.username.strip().lower()
    email = b.email.strip()
    disp = mailer.clean_line(b.display_name, 80)
    if not accounts.USERNAME_RE.fullmatch(name):
        raise HTTPException(400, "İstifadəçi adı 2-15 simvol olmalıdır (latın hərfləri, rəqəm, . _ -)")
    if not mailer.valid_email(email) or len(email) > 200:
        raise HTTPException(400, "Email ünvanı yanlışdır")
    if not limiter.hit(f"reg-email:{email.lower()}", 3, 86400):
        raise HTTPException(429, "Bu ünvana artıq bir neçə məktub göndərilib. Sabah yenidən yoxlayın")
    with db.conn() as c:
        err, row, token = accounts.start_registration(c, name, disp, email, b.password)
        if err:
            raise HTTPException(400, err)
        if row and token:
            sessions.log(c, "register_requested", row, detail="açıq qeydiyyat sorğusu", ip=ip, ua=request.headers.get("user-agent", ""))
    if row and token:
        accounts.mail_registration(row, token)
    return {"ok": True}  # email qeydiyyatda var, ya yox: cavab eynidir


@app.get("/api/public/register/info")
def public_register_info(token: str, request: Request):
    _tok_limit(request, token, "rinfo")
    uname = accounts.registration_info(token)
    if not uname:
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    return {"username": uname, "has_password": accounts.registration_has_password(token)}


@app.post("/api/public/register/confirm")
def public_register_confirm(b: RegisterConfirmIn, request: Request):
    _tok_limit(request, b.token, "rconf")
    err, _u = accounts.complete_registration(b.token, b.password, client_ip(request))
    if err:
        raise HTTPException(400, err)
    return {"ok": True}


@app.post("/api/users/{uid}/approve")
def approve_user(uid: int, b: ApproveIn, request: Request):
    if b.role not in ROLES:
        raise HTTPException(400, "Yanlış rol")
    with db.conn() as c:
        err, u = accounts.approve_registration(c, uid, b.role)
        if err:
            raise HTTPException(400, err)
        sessions.log(c, "register_approved", u, detail=f"rol: {b.role}", ip=client_ip(request), ua=request.headers.get("user-agent", ""))
    mail = mailer.send_system("registration_approved", u["email"], {"name": u["display_name"] or u["username"], "username": u["username"],
                                                                     "role": {"admin": "admin", "hr": "HR", "viewer": "yalnız baxış"}[b.role], "link": mailer.base_url()})
    return {"ok": True, "mail": mail}


@app.post("/api/users/{uid}/reject")
def reject_user(uid: int, request: Request):
    with db.conn() as c:
        err, u = accounts.reject_registration(c, uid)
        if err:
            raise HTTPException(400, err)
        sessions.log(c, "register_rejected", u, detail=f"{u['username']} ({u['email']})", ip=client_ip(request), ua=request.headers.get("user-agent", ""))
    mail = mailer.send_system("registration_rejected", u["email"], {"name": u["display_name"] or u["username"], "username": u["username"]}) if u["email_verified"] else "skipped"
    return {"ok": True, "mail": mail}


# ---------------------------------------------------------------- öz hesabım: parol və email (bütün rollar)
class PwChange(BaseModel):
    current: str
    new: str


class ProfileIn(BaseModel):
    email: str


def _me(request: Request):
    u = request.state.user
    if not u or u["id"] == 0:
        raise HTTPException(400, "Giriş aktiv olmadığı üçün hesab ayarları yoxdur")
    return u


@app.get("/api/me")
def me(request: Request):
    return _me(request)


def _need_mail():
    if not accounts.mail_ready():
        raise HTTPException(400, "Bu əməliyyat email təsdiqi tələb edir, amma sistemdə email göndərişi qurulmayıb. Adminə müraciət edin")


def _own_row(c, uid: int, password: str):
    row = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if not row or not auth.verify_password(password or "", row["password_hash"]):
        raise HTTPException(400, "Cari parol yanlışdır")
    return row


def _confirmed_email(row) -> str:
    if not (row["email"] and mailer.valid_email(row["email"]) and row["email_verified"]):
        raise HTTPException(400, "Əvvəlcə təsdiqlənmiş email ünvanı əlavə edin")
    return row["email"]


def _sent(res: str) -> dict:
    if res != "sent":
        raise HTTPException(400, "Təsdiq məktubu göndərilmədi" + (" (gündəlik limit)" if res == "limited" else "") + ". Bir az sonra yenidən yoxlayın")
    return {"ok": True, "pending": True}


@app.post("/api/me/password")
def me_password(body: PwChange, request: Request):
    """Parol dəyişikliyi emailə gələn təsdiqdən sonra qüvvəyə minir."""
    u = _me(request)
    if not limiter.hit(f"pwchange:{u['id']}", 10, 600):
        raise HTTPException(429, "Çox cəhd edildi")
    _need_mail()
    with db.conn() as c:
        row = _own_row(c, u["id"], body.current)
        to = _confirmed_email(row)
        weak = accounts.weak_password(body.new)
        if weak:
            raise HTTPException(400, weak)
        if auth.verify_password(body.new, row["password_hash"]):
            raise HTTPException(400, "Yeni parol köhnədən fərqli olmalıdır")
        tok = accounts.request_change(c, row, "change_password", auth.hash_password(body.new))
    return _sent(accounts.send_change_mail(row, "change_password", tok, to))


class UsernameIn(BaseModel):
    username: str
    password: str


class EmailIn(BaseModel):
    email: str
    password: str = ""


@app.post("/api/me/username")
def me_username(body: UsernameIn, request: Request):
    u = _me(request)
    if not limiter.hit(f"unchange:{u['id']}", 10, 600):
        raise HTTPException(429, "Çox cəhd edildi")
    name = body.username.strip().lower()
    if not accounts.USERNAME_RE.fullmatch(name):
        raise HTTPException(400, "İstifadəçi adı 2-15 simvol olmalıdır (latın hərfləri, rəqəm, . _ -)")
    _need_mail()
    with db.conn() as c:
        row = _own_row(c, u["id"], body.password)
        to = _confirmed_email(row)
        if name == row["username"].lower():
            raise HTTPException(400, "Bu, artıq cari istifadəçi adınızdır")
        if c.execute("SELECT 1 FROM users WHERE lower(username)=? AND id<>?", (name, u["id"])).fetchone():
            raise HTTPException(400, "Bu istifadəçi adı artıq var")
        tok = accounts.request_change(c, row, "change_username", name)
    return _sent(accounts.send_change_mail(row, "change_username", tok, to))


@app.post("/api/me/profile")
def me_profile(body: EmailIn, request: Request):
    """Email dəyişikliyi: təsdiq linki YENİ ünvana gedir, kliklənəndə dəyişir."""
    u = _me(request)
    if not limiter.hit(f"emchange:{u['id']}", 10, 600):
        raise HTTPException(429, "Çox cəhd edildi")
    email = body.email.strip()
    if not mailer.valid_email(email):
        raise HTTPException(400, "Email ünvanı yanlışdır")
    _need_mail()
    with db.conn() as c:
        row = _own_row(c, u["id"], body.password)
        if email.lower() == (row["email"] or "").lower():
            raise HTTPException(400, "Bu, artıq cari emailinizdir")
        if accounts.email_taken(c, email, u["id"]):
            raise HTTPException(400, "Bu email başqa hesabda istifadə olunur")
        tok = accounts.request_change(c, row, "change_email", email)
    return _sent(accounts.send_change_mail(row, "change_email", tok, email))


# ---------------------------------------------------------------- təsdiq linkləri (giriş tələb olunmur)
class VerifyIn(BaseModel):
    token: str
    password: str = ""


class ResendIn(BaseModel):
    identifier: str


def _tok_limit(request: Request, token: str, tag: str):
    th = hashlib.sha256(token.encode()).hexdigest()[:16]
    if not (limiter.hit(f"{tag}-ip:{client_ip(request)}", 30, 3600) and limiter.hit(f"{tag}-tok:{th}", 12, 3600)):
        raise HTTPException(429, "Çox cəhd edildi")


@app.get("/api/verify/info")
def verify_info(token: str, request: Request):
    _tok_limit(request, token, "vinfo")
    with db.conn() as c:
        a = accounts.get_action(c, token, ("activate",))
        u = c.execute("SELECT username FROM users WHERE id=?", (a["user_id"],)).fetchone() if a else None
    if not u:
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    return {"username": u["username"]}


@app.post("/api/verify/confirm")
def verify_confirm(body: VerifyIn, request: Request):
    _tok_limit(request, body.token, "vconf")
    err = accounts.activate(body.token, body.password, client_ip(request))
    if err:
        raise HTTPException(400, err)
    return {"ok": True}


@app.post("/api/verify/resend")
def verify_resend(body: ResendIn, request: Request):
    ident = body.identifier.strip().lower()[:100]
    if not (limiter.hit(f"vres-ip:{client_ip(request)}", 5, 3600) and limiter.hit(f"vres-user:{ident}", 3, 3600)):
        raise HTTPException(429, "Çox cəhd edildi. Bir az sonra yenidən yoxlayın")
    if accounts.mail_ready():
        with db.conn() as c:
            u = c.execute("SELECT * FROM users WHERE active=1 AND email_verified=0 AND email IS NOT NULL AND (lower(username)=? OR lower(email)=?) ORDER BY id LIMIT 1", (ident, ident)).fetchone()
            link = accounts.send_activation(c, u) if u else None
        if u:
            accounts.mail_activation(u, link)
    return {"ok": True}  # hesab var, ya yox: cavab eynidir


@app.get("/api/confirm/info")
def confirm_info(token: str, request: Request):
    _tok_limit(request, token, "cinfo")
    with db.conn() as c:
        a = accounts.get_action(c, token, ("change_password", "change_username", "change_email"))
    if not a:
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    detail = {"change_password": "Parol dəyişdiriləcək.", "change_username": f"İstifadəçi adı dəyişdiriləcək: {a['payload']}", "change_email": f"Email dəyişdiriləcək: {a['payload']}"}[a["kind"]]
    return {"kind": a["kind"], "detail": detail}


@app.post("/api/confirm/apply")
def confirm_apply(body: VerifyIn, request: Request):
    _tok_limit(request, body.token, "capply")
    err, kind = accounts.apply_change(body.token, client_ip(request))
    if err:
        raise HTTPException(400, err)
    return {"ok": True, "kind": kind}


# ---------------------------------------------------------------- sessiyalar
class RevokeAll(BaseModel):
    include_current: bool = False


@app.get("/api/me/sessions")
def my_sessions(request: Request):
    u = _me(request)
    with db.conn() as c:
        return sessions.list_for(c, u["id"], u["sid"])


@app.post("/api/me/sessions/revoke-all")
def my_sessions_revoke_all(body: RevokeAll, request: Request):
    u = _me(request)
    with db.conn() as c:
        n = sessions.revoke(c, u["id"], keep=None if body.include_current else u["sid"])
        sessions.log(c, "sessions_revoked", u, detail=f"{n} sessiya bağlandı" + (" (bu cihaz daxil)" if body.include_current else ""), ip=client_ip(request))
    resp = JSONResponse({"revoked": n})
    if body.include_current:
        resp.delete_cookie("ats_session")
    return resp


@app.post("/api/me/sessions/{sid}/revoke")
def my_session_revoke(sid: str, request: Request):
    u = _me(request)
    with db.conn() as c:
        if not sessions.revoke(c, u["id"], sid=sid):
            raise HTTPException(404, "Sessiya tapılmadı")
        sessions.log(c, "sessions_revoked", u, detail="1 sessiya bağlandı", ip=client_ip(request))
    resp = JSONResponse({"ok": True})
    if sid == u["sid"]:
        resp.delete_cookie("ats_session")
    return resp


@app.post("/api/users/{uid}/revoke-sessions")
def admin_revoke_sessions(uid: int, request: Request):
    with db.conn() as c:
        row = c.execute("SELECT id, username FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "İstifadəçi tapılmadı")
        n = sessions.revoke(c, uid)
        sessions.log(c, "sessions_revoked", row, detail=f"admin {actor(request)} {n} sessiyanı bağladı", ip=client_ip(request))
    return {"revoked": n}


@app.get("/api/activity")
def activity_log(user: str = "", event: str = "", before: int = 0, limit: int = 100):
    q, a = "SELECT * FROM activity WHERE 1=1", []
    if user.strip():
        q += " AND lower(username) LIKE ?"
        a.append(f"%{user.strip().lower()[:50]}%")
    if event.strip():
        q += " AND event=?"
        a.append(event.strip()[:40])
    if before:
        q += " AND id<?"
        a.append(before)
    with db.conn() as c:
        rows = c.execute(q + " ORDER BY id DESC LIMIT ?", (*a, max(1, min(limit, 300)))).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- parolu unutdum (giriş tələb olunmur)
class ResetRequestIn(BaseModel):
    identifier: str


class ResetConfirmIn(BaseModel):
    token: str
    password: str


@app.post("/api/password-reset/request")
def password_reset_request(body: ResetRequestIn, request: Request):
    ip = client_ip(request)
    ident = body.identifier.strip().lower()[:100]
    if not (limiter.hit(f"reset-ip:{ip}", 5, 3600) and limiter.hit(f"reset-user:{ident}", 3, 3600)):
        raise HTTPException(429, "Çox cəhd edildi. Bir az sonra yenidən yoxlayın")
    accounts.request_reset(body.identifier)
    return {"ok": True}  # istifadəçi var, ya yox: cavab eynidir


@app.get("/api/password-reset/info")
def password_reset_info(token: str, request: Request):
    if not limiter.hit(f"reset-info:{client_ip(request)}", 30, 3600):
        raise HTTPException(429, "Çox cəhd edildi")
    info = accounts.reset_info(token)
    if not info:
        raise HTTPException(404, "Link etibarsızdır və ya vaxtı keçib")
    return info


@app.post("/api/password-reset/confirm")
def password_reset_confirm(body: ResetConfirmIn, request: Request):
    th = hashlib.sha256(body.token.encode()).hexdigest()[:16]
    if not (limiter.hit(f"reset-conf-ip:{client_ip(request)}", 20, 3600) and limiter.hit(f"reset-conf-tok:{th}", 8, 3600)):
        raise HTTPException(429, "Çox cəhd edildi")
    err = accounts.reset_password(body.token, body.password, client_ip(request))
    if err:
        raise HTTPException(400, err)
    return {"ok": True}


# =============================================================== modellər / köməkçilər
def validate_criteria(criteria: dict) -> dict:
    must = [
        {"name": str(m.get("name", "")).strip(), "description": str(m.get("description", "")).strip()}
        for m in criteria.get("must_have", [])
        if str(m.get("name", "")).strip()
    ]
    scored = [
        {
            "name": str(s.get("name", "")).strip(),
            "description": str(s.get("description", "")).strip(),
            "weight": float(s.get("weight") or 0),
        }
        for s in criteria.get("scored", [])
        if str(s.get("name", "")).strip()
    ]
    if not scored:
        raise HTTPException(400, "Ən azı bir qiymətləndirmə meyarı olmalıdır")
    names = [s["name"].lower() for s in scored] + [m["name"].lower() for m in must]
    if len(names) != len(set(names)):
        raise HTTPException(400, "Meyar adları təkrarlanmamalıdır")
    total_w = sum(s["weight"] for s in scored)
    if abs(total_w - 100) > 0.01:
        raise HTTPException(400, f"Çəkilərin cəmi 100 olmalıdır (indi {total_w:g})")
    pass_score = float(criteria.get("pass_score", 60))
    if not 0 <= pass_score <= 100:
        raise HTTPException(400, "Keçid balı 0-100 arasında olmalıdır")
    return {"must_have": must, "scored": scored, "pass_score": pass_score}


def get_vacancy(vid: int):
    with db.conn() as c:
        v = c.execute("SELECT * FROM vacancies WHERE id=?", (vid,)).fetchone()
    if not v:
        raise HTTPException(404, "Vakansiya tapılmadı")
    return v


def save_version(c, vid, title, description, criteria_json):
    """Vakansiyanın cari halını versiya kimi saxlayır (eyni məzmun təkrarlanmır)."""
    last = c.execute(
        "SELECT title, description, criteria_json FROM vacancy_versions WHERE vacancy_id=? ORDER BY id DESC LIMIT 1",
        (vid,),
    ).fetchone()
    if last and last["title"] == title and (last["description"] or "") == (description or "") \
            and last["criteria_json"] == criteria_json:
        return
    c.execute(
        "INSERT INTO vacancy_versions(vacancy_id, title, description, criteria_json) VALUES(?,?,?,?)",
        (vid, title, description or "", criteria_json),
    )


def vacancy_dict(v):
    return {
        "id": v["id"],
        "title": v["title"],
        "description": v["description"] or "",
        "status": v["status"] or "open",
        "created_at": v["created_at"],
        "criteria": json.loads(v["criteria_json"]),
        "public_open": bool(v["public_open"]),
        "public_token": v["public_token"] if v["public_open"] else None,
    }


def row_to_candidate(r):
    path = r["stored_path"]
    return {
        "id": r["id"],
        "vacancy_id": r["vacancy_id"],
        "filename": r["filename"],
        "has_file": bool(path and os.path.exists(path)),
        "name": r["name"] or "",
        "email": r["email"] or "",
        "phone": r["phone"] or "",
        "total": r["total"],
        "decision": r["decision"],
        "confidence": r["confidence"],
        "stage": r["stage"],
        "status": r["status"] or "done",
        "error": r["error"],
        "created_at": r["created_at"],
        "source": r["source"] or "hr",
        "delete_after": delete_after(r["created_at"], r["talent_until"]),
        "talent": bool(r["talent_consent_at"]) and bool(r["talent_until"]),
        "talent_until": (r["talent_until"] or "")[:10] if r["talent_consent_at"] else None,
        "extracted": json.loads(r["extracted_json"]) if r["extracted_json"] else None,
        "analysis": json.loads(r["analysis_json"]) if r["analysis_json"] else None,
    }


def delete_after(created_at: str | None, talent_until: str | None = None) -> str | None:
    """Avtomatik silinmə tarixi. Talent pool razılığı varsa, razılıq müddətinin sonu (hansı gec olsa)."""
    if not RETENTION_DAYS or not created_at:
        return None
    try:
        d = (datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S") + timedelta(days=RETENTION_DAYS)).strftime("%Y-%m-%d")
    except ValueError:
        return None
    if talent_until and talent_until[:10] > d:
        return talent_until[:10]
    return d


def get_candidate_row(cid: int):
    with db.conn() as c:
        r = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if not r:
        raise HTTPException(404, "Namizəd tapılmadı")
    return r


def name_from_filename(filename: str) -> str:
    stem = os.path.splitext(filename)[0]
    stem = re.sub(r"[_\-.]+", " ", stem)
    stem = re.sub(r"\b(cv|resume|resumé|CV)\b", "", stem, flags=re.I).strip()
    return stem.title() or filename


# =============================================================== arxa planda emal
def _read_cv_text(r) -> str:
    """Saxlanmış CV faylından mətn (yenidən qiymətləndirmədə sitat üçün lazımdır)."""
    path = r["stored_path"]
    if not path or not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        return extract_text(r["filename"], f.read())


def attach_quotes(analysis: dict, text: str | None, r, name: str) -> None:
    """Hər must-have və meyar üçün CV-dən YOXLANMIŞ sitat əlavə edir. Alınmasa bal və qərar toxunulmaz qalır."""
    analysis["quotes_status"] = "none"
    if os.getenv("QUOTES_ENABLED", "1") == "0":
        return
    try:
        with db.conn() as c:
            consent = c.execute("SELECT crossborder_consent_at FROM candidates WHERE id=?", (r["id"],)).fetchone()
        if not consent or not consent["crossborder_consent_at"]:
            return
        if text is None:
            text = _read_cv_text(r)
        quotes = find_quotes(text, analysis, name) if text else {}
    except Exception:  # noqa: BLE001
        return
    for it in analysis.get("must_have", []) + analysis.get("scores", []):
        it["quote"] = quotes.get(it["name"], "")
    analysis["quotes_status"] = "ok" if quotes else "none"


def fill_local_contact(cid: int) -> None:
    """AI emalı olmadıqda (razılıq yoxdur və ya AI xətası) email/telefon/adı CV-dən LOKAL çıxarır.
    Xarici xidmət çağırılmır. Yalnız boş sahələr doldurulur; HR-ın yazdığı dəyərlər dəyişdirilmir."""
    try:
        with db.conn() as c:
            r = c.execute("SELECT id, filename, stored_path, name, email, phone FROM candidates WHERE id=?", (cid,)).fetchone()
        if not r or not r["stored_path"] or not os.path.exists(r["stored_path"]):
            return
        if r["email"] and r["phone"] and r["name"]:
            return
        with open(r["stored_path"], "rb") as f:
            text = extract_text_local(r["filename"], f.read())
        fb = regex_contact(text) if text else {"email": "", "phone": ""}
        name = r["name"] or name_from_filename(r["filename"])
        email = r["email"] or fb["email"]
        phone = r["phone"] or fb["phone"]
        if (name, email, phone) == (r["name"], r["email"], r["phone"]):
            return
        fields = {"name": name, "email": email, "phone": phone, **identity.norms(name, email, phone)}
        with db.conn() as c:
            c.execute(f"UPDATE candidates SET {', '.join(k + '=?' for k in fields)} WHERE id=?", (*fields.values(), cid))  # nosec B608 - sabit sütun adları
            db.log_event(c, cid, "contact", "Əlaqə məlumatı CV-dən lokal çıxarıldı (AI emalı olmadan)", actor="sistem")
    except Exception:  # noqa: BLE001  (əlaqə ehtiyatı əsas emalı pozmamalıdır)
        logger.exception("Namizəd %s üçün lokal əlaqə çıxarışı alınmadı", cid)


def process_candidate(cid: int, rescore: bool = False, actor_name: str | None = None):
    try:
        with db.conn() as c:
            r = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
            no_consent = bool(r) and not r["crossborder_consent_at"]
            if no_consent:
                c.execute("UPDATE candidates SET status='manual_review' WHERE id=?", (cid,))
                db.log_event(c, cid, "privacy", "Xarici AI emalına razılıq yoxdur; HR tərəfindən əl ilə baxış tələb olunur", actor="sistem")
        if no_consent:
            fill_local_contact(cid)
            return
        with db.conn() as c:
            if not r:
                return
            v = c.execute("SELECT * FROM vacancies WHERE id=?", (r["vacancy_id"],)).fetchone()
            c.execute("UPDATE candidates SET status='processing', error=NULL WHERE id=?", (cid,))
        criteria = json.loads(v["criteria_json"])

        fields = {}
        flags = []
        if rescore and r["extracted_json"]:
            extracted = json.loads(r["extracted_json"])
        else:
            if not r["stored_path"] or not os.path.exists(r["stored_path"]):
                raise ValueError("CV faylı tapılmadı")
            with open(r["stored_path"], "rb") as f:
                text, read_info = extract_text_ex(r["filename"], f.read())
            if not text:
                raise ValueError("CV-dən mətn çıxarıla bilmədi")
            if detect_injection(text):
                flags.append("injection")
            if read_info.get("truncated"):
                flags.append("pdf_truncated")  # PDF çox uzundur: yalnız ilk səhifələr oxundu
            if read_info.get("ocr_failed_pages") or read_info.get("ocr_skipped_pages"):
                flags.append("ocr_partial")  # bəzi skan səhifələr oxunmadı
            contact, extracted = extract_cv(text)
            fb = regex_contact(text)
            fields = {
                "name": contact["name"] or name_from_filename(r["filename"]),
                "email": contact["email"] or fb["email"],
                "phone": contact["phone"] or fb["phone"],
                "extracted_json": json.dumps(extracted, ensure_ascii=False),
            }
            fields.update(identity.norms(fields["name"], fields["email"], fields["phone"]))

        # Consent may be withdrawn while OCR/extraction is running. Re-check before
        # sending structured CV data to the scoring provider.
        with db.conn() as c:
            consent = c.execute("SELECT crossborder_consent_at,stage FROM candidates WHERE id=?", (cid,)).fetchone()
            if not consent or not consent["crossborder_consent_at"]:
                c.execute("UPDATE candidates SET status='manual_review' WHERE id=?", (cid,))
                db.log_event(c, cid, "privacy", "Razılıq geri götürüldüyü üçün AI qiymətləndirməsi dayandırıldı", actor="sistem")
                return
        analysis = score_cv(extracted, criteria)
        attach_quotes(analysis, text if not rescore else None, r, fields.get("name") or r["name"] or "")
        if rescore and r["analysis_json"]:
            flags = json.loads(r["analysis_json"]).get("flags", [])
        analysis["flags"] = flags
        if "injection" in flags and analysis["decision"] == "shortlist":
            analysis["decision"] = "review"
            analysis["decision_reason"] = (
                "CV-də modelə ünvanlanmış şübhəli mətn var. Bal avtomatik qəbul edilmir, CV-ni əllə yoxlayın."
            )

        with db.conn() as c:
            consent = c.execute("SELECT crossborder_consent_at,stage FROM candidates WHERE id=?", (cid,)).fetchone()
            if not consent or not consent["crossborder_consent_at"]:
                c.execute("UPDATE candidates SET status='manual_review' WHERE id=?", (cid,))
                db.log_event(c, cid, "privacy", "AI nəticəsi saxlanmadı: xarici AI emalı razılığı geri götürülüb", actor="sistem")
                return
            stage = consent["stage"]
            auto_moved = False
            if analysis["decision"] == "shortlist" and stage == "New":
                stage, auto_moved = ("Interview" if os.getenv("AUTO_INTERVIEW_STAGE", "1") == "1" else "Shortlisted"), True
            analysis["auto_moved_to_shortlisted"] = auto_moved and stage == "Shortlisted"
            analysis["auto_moved_to_interview"] = auto_moved and stage == "Interview"
            sets = ["analysis_json=?", "total=?", "decision=?", "confidence=?", "stage=?",
                    "status='done'", "error=NULL"]
            vals = [json.dumps(analysis, ensure_ascii=False), analysis["total"],
                    analysis["decision"], analysis["confidence"], stage]
            for k, val in fields.items():
                sets.append(f"{k}=?")
                vals.append(val)
            c.execute(f"UPDATE candidates SET {', '.join(sets)} WHERE id=?", (*vals, cid))
            db.log_event(
                c, cid, "rescored" if rescore else "analyzed",
                f"Bal {analysis['total']}, qərar: {DECISION_AZ[analysis['decision']]}"
                + (" (avtomatik Shortlisted)" if auto_moved else ""),
                actor=actor_name or "sistem",
            )
            if "injection" in flags and not rescore:
                db.log_event(c, cid, "warning", "CV-də modelə ünvanlanmış şübhəli mətn aşkarlandı", actor="sistem")
        if auto_moved and stage == "Interview" and not rescore:
            try:
                autoflow.auto_invite(cid)  # Interview mərhələsinə keçən namizədə boş vaxt seçib dəvət göndərir
            except Exception:
                logger.exception("Avtomatik müsahibə dəvəti alınmadı (namizəd %s)", cid)
        try:
            semantic.upsert_candidate_embedding(cid)
        except Exception:
            logger.exception("Namizəd %s üçün talent pool embedding yaradılmadı", cid)
        if not rescore:
            try:
                dedupe.note_new_candidate(cid)
            except Exception:  # noqa: BLE001  (təkrar yoxlaması namizədin emalını pozmasın)
                pass
            try:
                maybe_send_ack(cid)
            except Exception:  # noqa: BLE001  (məktub problemi namizədin emalını pozmasın)
                pass
    except Exception as e:  # noqa: BLE001
        with db.conn() as c:
            c.execute(
                "UPDATE candidates SET status='error', error=? WHERE id=?", (str(e)[:300], cid)
            )
            db.log_event(c, cid, "error", str(e)[:200], actor="sistem")
        if not rescore:
            fill_local_contact(cid)


def maybe_send_ack(cid: int):
    """Public formla gələn namizədə 'müraciətiniz alındı' məktubu (bir dəfə). Dəvət/rədd bu yolla getmir."""
    if not mailer.auto_ack_enabled():
        return
    with db.conn() as c:
        r = c.execute(
            "SELECT c.id, c.name, c.email, c.source, c.status, c.ack_sent_at, v.title AS vtitle "
            "FROM candidates c JOIN vacancies v ON v.id=c.vacancy_id WHERE c.id=?",
            (cid,),
        ).fetchone()
        if not r or r["source"] != "public" or r["ack_sent_at"] or r["status"] != "done":
            return
        if not r["email"]:
            db.log_event(c, cid, "email", "Təsdiq məktubu göndərilmədi: CV-dən email tapılmadı", actor="sistem")
            return
    if not mailer.configured():
        return
    res = mailer.send_system("ack", r["email"], {"name": r["name"] or "", "vacancy": r["vtitle"]}, None, cid)
    with db.conn() as c:
        if res == "sent":
            c.execute("UPDATE candidates SET ack_sent_at=CURRENT_TIMESTAMP WHERE id=?", (cid,))
            db.log_event(c, cid, "email", "Təsdiq məktubu göndərildi (müraciətiniz alındı)", actor="sistem")
        elif res in ("limited", "failed"):
            db.log_event(c, cid, "email", f"Təsdiq məktubu göndərilmədi ({res})", actor="sistem")


def _resume_pending():
    """Server yenidən başlayanda yarımçıq qalan işləri davam etdir."""
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, extracted_json FROM candidates WHERE status IN ('queued','processing')"
        ).fetchall()
    for r in rows:
        _enqueue_candidate(r["id"], bool(r["extracted_json"]))


def _queue_recovery_loop():
    """Re-enqueue DB-persisted work after Redis outages or worker restarts."""
    while True:
        time.sleep(max(10, int(os.getenv("QUEUE_RECOVERY_SECONDS", "30"))))
        try:
            _resume_pending()
        except Exception:
            logger.exception("Növbə bərpa yoxlaması uğursuz oldu")


def _semantic_backfill_loop():
    """Index older, already-consented talent-pool records in small batches."""
    while True:
        time.sleep(max(30, int(os.getenv("SEMANTIC_BACKFILL_SECONDS", "300"))))
        try:
            if semantic.backfill_missing_embeddings(20) == 0:
                # Still check periodically: a candidate may grant consent later.
                continue
        except Exception:
            logger.exception("Talent pool embedding backfill uğursuz oldu")


if os.getenv("CVATS_QUEUE_WORKER") != "1":
    _resume_pending()


# =============================================================== vakansiyalar
def ingest_file(vid: int, filename: str, data: bytes, source: str, who: str, consent: bool = False,
                talent: bool = False, crossborder: bool = False) -> dict:
    """Bir CV faylını yoxlayır, saxlayır və emal növbəsinə qoyur (həm HR, həm public forma üçün)."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_EXT:
        return {"filename": filename, "status": "skipped", "error": f"Dəstəklənməyən format: {ext or '?'}"}
    if not data:
        return {"filename": filename, "status": "skipped", "error": "Fayl boşdur"}
    if len(data) > MAX_FILE_MB * 1024 * 1024:
        return {"filename": filename, "status": "skipped", "error": f"Fayl {MAX_FILE_MB} MB-dan böyükdür"}
    if not signature_ok(ext, data):
        return {"filename": filename, "status": "skipped", "error": "Faylın məzmunu uzantısına uyğun gəlmir"}
    h = hashlib.sha256(data).hexdigest()
    with db.conn() as c:
        dup = c.execute("SELECT id FROM candidates WHERE vacancy_id=? AND file_hash=?", (vid, h)).fetchone()
    if dup:
        return {"filename": filename, "status": "skipped", "error": "Təkrar CV: bu vakansiyada artıq var"}
    path = os.path.join(UPLOAD_DIR, f"{uuid.uuid4().hex}{ext}")
    with open(path, "wb") as out:
        out.write(data)
    # No source (public form, HR upload, ZIP or mailbox) may send a CV to an
    # external AI processor until cross-border consent has been recorded.
    initial_status = "queued" if crossborder else "manual_review"
    with db.conn() as c:
        cur = c.execute(
            """INSERT INTO candidates(vacancy_id, filename, stored_path, file_hash, status, stage, source,
                                      consent_at, crossborder_consent_at)
               VALUES(?,?,?,?, ?, 'New', ?, ?, ?)""",
            (vid, filename, path, h, initial_status, source,
             datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if consent else None,
             datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if crossborder else None),
        )
        cid = cur.lastrowid
        db.log_event(
            c, cid, "created",
            f"CV yükləndi: {filename}" + (" (public müraciət formu)" if source == "public" else ""),
            actor=who,
        )
        if crossborder:
            db.log_event(c, cid, "consent",
                         "Xarici AI xidmətlərinə/transsərhəd ötürməyə ayrıca razılıq qeydə alındı",
                         actor=who)
        if talent:
            privacy.grant_talent(c, cid)
    if initial_status == "queued":
        _enqueue_candidate(cid, False)
    else:
        executor.submit(fill_local_contact, cid)  # razılıq yoxdur: AI/OCR yox, yalnız lokal email/telefon
    return {"filename": filename, "status": initial_status, "id": cid}




# =============================================================== email qutusundan CV idxalı (IMAP)
def require_staff(request: Request):
    """Yalnız admin və HR (baxış rolu və hiring manager yox)."""
    if (getattr(request.state, "user", None) or LOCAL_USER)["role"] not in ("admin", "hr"):
        raise HTTPException(403, "Bu əməliyyat yalnız admin və HR üçündür")


# =============================================================== namizədin hüquqları (public) və HR-ın icrası
# =============================================================== email (qaralama → HR təsdiqi → göndəriş)
# =============================================================== referans yoxlaması
# =============================================================== saxlama müddəti (məxfilik)
def _remove_candidate_rows(c, rows):
    db.erase_candidates(c, rows)


def purge_expired() -> int:
    """Saxlama müddəti bitmiş namizədləri CV faylı, qeydləri və tarixçəsi ilə birlikdə silir."""
    if RETENTION_DAYS <= 0:
        return 0
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, stored_path FROM candidates WHERE created_at < datetime('now', ?) AND status IN ('done','error') "
            "AND (talent_until IS NULL OR talent_until < datetime('now'))",
            (f"-{RETENTION_DAYS} days",),
        ).fetchall()
        _remove_candidate_rows(c, rows)
    return len(rows)


def _purge_loop():
    while True:
        try:
            purge_expired()
            import trash
            trash.purge_expired()
            semantic.purge_expired()
            with db.conn() as c:
                mailer.purge_system_rows(c)
                inbox.purge_log(c)
                privacy.purge_old_requests(c)
                accounts.purge_resets(c)
                accounts.purge_actions(c)
                accounts.purge_pending(c)
                sessions.purge(c)
        except Exception:  # noqa: BLE001
            logger.exception("Gündəlik təmizləmə dövrü uğursuz oldu")
        time.sleep(24 * 3600)


# =============================================================== panel (dashboard)
@app.get("/api/vacancies/{vid}/dashboard")
def dashboard(vid: int):
    v = get_vacancy(vid)
    rows = list_candidates(vid)
    done = [r for r in rows if r["status"] == "done" and r["analysis"]]
    buckets = [0] * 5
    for r in done:
        buckets[min(int(r["total"] // 20), 4)] += 1
    skills = Counter()
    first_form = {}
    for r in done:
        for s in (r["extracted"] or {}).get("skills", []):
            k = s.strip().lower()
            if k:
                skills[k] += 1
                first_form.setdefault(k, s.strip())
    exp = [(r["extracted"] or {}).get("years_experience", 0) or 0 for r in done]
    created = datetime.strptime(v["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return {
        "total": len(rows),
        "analyzed": len(done),
        "avg_score": round(sum(r["total"] for r in done) / len(done), 1) if done else 0,
        "avg_experience": round(sum(exp) / len(exp), 1) if exp else 0,
        "days_open": (datetime.now(timezone.utc) - created).days,
        "stages": {s: sum(1 for r in rows if r["stage"] == s) for s in STAGES},
        "decisions": {d: sum(1 for r in done if r["decision"] == d) for d in DECISION_AZ},
        "score_buckets": buckets,
        "top_skills": [{"name": first_form[k], "count": n} for k, n in skills.most_common(8)],
        "flagged": sum(1 for r in done if "injection" in (r["analysis"].get("flags") or [])),
    }


# =============================================================== export
def _export_rows(vid: int):
    return list_candidates(vid)


@app.get("/api/vacancies/{vid}/export")
def export_csv(vid: int):
    rows = _export_rows(vid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Ad", "Email", "Telefon", "Bal", "Qərar", "Mərhələ", "Xülasə", "Fayl"])
    for r in rows:
        a = r["analysis"]
        w.writerow([
            r["name"] or name_from_filename(r["filename"]), r["email"], r["phone"], r["total"],
            DECISION_AZ.get(r["decision"], ""), r["stage"],
            a["summary"] if a else (r["error"] or ""), r["filename"],
        ])
    return StreamingResponse(
        iter(["\ufeff" + buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=vacancy_{vid}.csv"},
    )


@app.get("/api/vacancies/{vid}/export.xlsx")
def export_xlsx(vid: int):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    v = vacancy_dict(get_vacancy(vid))
    rows = _export_rows(vid)
    crit = v["criteria"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Namizədlər"
    head = ["Ad", "Email", "Telefon", "Təcrübə (il)", "Bal", "Qərar", "Mərhələ"]
    head += [f"Tələb: {m['name']}" for m in crit["must_have"]]
    head += [f"{s['name']} (/{s['weight']:g})" for s in crit["scored"]]
    head += ["Xülasə", "Fayl"]
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="152B3C")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    fills = {"shortlist": "D7F0E3", "review": "FBEBC8", "reject": "F6D5D2"}
    for r in rows:
        a = r["analysis"] or {}
        must = {m["name"]: m["met"] for m in a.get("must_have", [])}
        sc = {s["name"]: s["score"] for s in a.get("scores", [])}
        line = [
            r["name"] or name_from_filename(r["filename"]), r["email"], r["phone"],
            (r["extracted"] or {}).get("years_experience", ""), r["total"],
            DECISION_AZ.get(r["decision"], r["error"] or "—"), r["stage"],
        ]
        line += ["Bəli" if must.get(m["name"]) else "Xeyr" for m in crit["must_have"]]
        line += [sc.get(s["name"], "") for s in crit["scored"]]
        line += [a.get("summary") or r["error"] or "", r["filename"]]
        ws.append(line)
        if r["decision"] in fills:
            ws.cell(row=ws.max_row, column=6).fill = PatternFill("solid", fgColor=fills[r["decision"]])
    for i, h in enumerate(head, 1):
        ws.column_dimensions[get_column_letter(i)].width = 60 if h == "Xülasə" else max(12, min(len(h) + 2, 30))
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=vacancy_{vid}.xlsx"},
    )


app.mount("/", StaticFiles(directory="static", html=True), name="static")
