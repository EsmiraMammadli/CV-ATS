"""Namizəd portalı: şəxsi status, əlavə sənədlər və HR ilə yazışma."""
import mimetypes
import os
import secrets
import uuid
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import db

router = APIRouter(tags=["candidate-portal"])


class AnswerIn(BaseModel):
    answer: str = Field(min_length=1, max_length=3000)


class AIConsentIn(BaseModel):
    evidence: str = Field(min_length=5, max_length=500)


def _main():
    import main
    return main


def _candidate(c, token: str):
    if not token or len(token) > 120:
        return None
    return c.execute(
        "SELECT id, vacancy_id, stage, created_at, status, analysis_json FROM candidates "
        "WHERE track_token=? AND track_token<>''",
        (token,),
    ).fetchone()


def _limited(request: Request, action: str, limit: int = 30):
    m = _main()
    key = f"candidate-portal:{action}:{m.client_ip(request)}"
    if not m.limiter.hit(key, limit, 3600):
        raise HTTPException(429, "Çox sayda sorğu göndərildi. Bir az sonra yenidən cəhd edin")


def _ai_explanation(raw):
    """Only the applicant's own criterion-level assessment; never expose other candidates."""
    if not raw:
        return None
    import json
    try:
        a = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return {
        "summary": str(a.get("summary") or "")[:1200],
        "decision_reason": str(a.get("decision_reason") or "")[:1200],
        "confidence": a.get("confidence") if a.get("confidence") in ("high", "medium", "low") else "low",
        "must_have": [
            {"criterion": str(x.get("name") or "")[:160], "met": bool(x.get("met")),
             "evidence": str(x.get("evidence") or "")[:600]}
            for x in (a.get("must_have") or [])[:20] if isinstance(x, dict)
        ],
        "scores": [
            {"criterion": str(x.get("name") or "")[:160], "score": x.get("score"),
             "max": x.get("max"), "reason": str(x.get("reason") or "")[:600]}
            for x in (a.get("scores") or [])[:20] if isinstance(x, dict)
        ],
        "notice": "Bu, süni intellektin köməkçi təhlilidir. Avtomatik qəbul və ya rədd qərarı deyil; yekun qərarı HR mütəxəssisi verir.",
    }


def _portal_data(c, candidate):
    import hiring
    cid = candidate["id"]
    sch = c.execute(
        "SELECT token, status, chosen_at, location FROM schedules WHERE candidate_id=? "
        "AND status IN ('open','booked') ORDER BY id DESC LIMIT 1", (cid,)
    ).fetchone()
    last = c.execute(
        "SELECT created_at FROM history WHERE candidate_id=? AND event='stage' ORDER BY id DESC LIMIT 1",
        (cid,),
    ).fetchone()
    vacancy = c.execute("SELECT title FROM vacancies WHERE id=?", (candidate["vacancy_id"],)).fetchone()
    stage = candidate["stage"] or "New"
    closed = stage == "Rejected"
    idx = next((i for i, (key, _) in enumerate(hiring.STEPS) if key == stage), 0)
    steps = [{"label": label, "state": "done" if i < idx else
              ("current" if i == idx and not closed else "todo")}
             for i, (_, label) in enumerate(hiring.STEPS)]
    schedule = None
    if sch and not closed:
        if sch["status"] == "open":
            schedule = {"status": "open", "link": f"/schedule.html?token={sch['token']}"}
        elif sch["status"] == "booked":
            schedule = {"status": "booked", "when": hiring._utc_to_local(sch["chosen_at"]) +
                        f" ({hiring.TZ_LABEL})", "location": sch["location"] or ""}
    docs = c.execute(
        "SELECT id, filename, size_bytes, uploaded_at FROM candidate_documents "
        "WHERE candidate_id=? ORDER BY id DESC", (cid,)
    ).fetchall()
    messages = c.execute(
        "SELECT id, body, status, answer, answered_at, created_at FROM candidate_portal_messages "
        "WHERE candidate_id=? ORDER BY id DESC LIMIT 100", (cid,)
    ).fetchall()
    return {
        "vacancy": vacancy["title"] if vacancy else "",
        "closed": closed,
        "stage": stage,
        "steps": steps,
        "updated": (last["created_at"] if last else candidate["created_at"])[:10],
        "schedule": schedule,
        "documents": [dict(x) for x in docs],
        "messages": [dict(x) for x in messages],
        "ai_explanation": _ai_explanation(candidate["analysis_json"]) if candidate["status"] == "done" else None,
    }


def notify_hr(cid: int, what_short: str, what: str, detail: str = "") -> None:
    """Namizəd portala sənəd/sual göndərəndə HR-a email (arxa planda; alınmasa əsas əməliyyat pozulmur)."""
    import threading

    def _work():
        try:
            import autoflow
            import hiring
            import mailer
            if not mailer.configured():
                return
            with db.conn() as c:
                cand = c.execute("SELECT name, vacancy_id FROM candidates WHERE id=?", (cid,)).fetchone()
                if not cand:
                    return
                sch = c.execute("SELECT created_by_id FROM schedules WHERE candidate_id=? AND created_by_id IS NOT NULL ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
                uid = sch["created_by_id"] if sch else (autoflow.hr_user() or {}).get("id")
                to = hiring._user_mail(c, uid) if uid else None
                vacancy = hiring._vac_title(c, cand["vacancy_id"])
            if not to and mailer.valid_email(os.getenv("ADMIN_EMAIL", "")):
                to = ("HR", os.getenv("ADMIN_EMAIL"))
            if to:
                mailer.send_system("portal_activity", to[1], {
                    "name": to[0], "candidate": cand["name"] or f"#{cid}", "vacancy": vacancy, "what_short": what_short,
                    "what": what, "detail": detail, "link": mailer.base_url() or "-"}, candidate_id=cid)
        except Exception:  # noqa: BLE001
            import logging
            logging.getLogger("cvats").warning("portal_activity_mail_failed candidate=%s", cid)

    threading.Thread(target=_work, daemon=True).start()


@router.get("/api/public/portal/{token}")
def candidate_portal(token: str, request: Request):
    _limited(request, "read", 60)
    with db.conn() as c:
        candidate = _candidate(c, token)
        if not candidate:
            raise HTTPException(404, "Portal linki etibarsızdır")
        return _portal_data(c, candidate)


@router.post("/api/public/portal/{token}/documents")
def upload_portal_document(token: str, request: Request, file: UploadFile = File(...)):
    _limited(request, "upload", 10)
    m = _main()
    with db.conn() as c:
        candidate = _candidate(c, token)
        if not candidate:
            raise HTTPException(404, "Portal linki etibarsızdır")
        cid = candidate["id"]
    filename = os.path.basename(file.filename or "document").replace("\x00", "")[:180]
    ext = os.path.splitext(filename)[1].lower()
    data = file.file.read(m.MAX_FILE_MB * 1024 * 1024 + 1)
    if ext not in m.ALLOWED_EXT:
        raise HTTPException(400, "Yalnız PDF, DOCX və şəkil formatları qəbul edilir")
    if not data or len(data) > m.MAX_FILE_MB * 1024 * 1024:
        raise HTTPException(400, f"Fayl boşdur və ya {m.MAX_FILE_MB} MB limitini keçir")
    if not m.signature_ok(ext, data):
        raise HTTPException(400, "Faylın məzmunu uzantısına uyğun deyil")
    path = os.path.join(m.UPLOAD_DIR, f"portal-{uuid.uuid4().hex}{ext}")
    with open(path, "wb") as f:
        f.write(data)
    try:
        with db.conn() as c:
            c.execute(
                "INSERT INTO candidate_documents(candidate_id, filename, stored_path, content_type, size_bytes) "
                "VALUES(?,?,?,?,?)",
                (cid, filename, path, mimetypes.guess_type(filename)[0] or "application/octet-stream", len(data)),
            )
            db.log_event(c, cid, "portal_document", f"Namizəd əlavə sənəd yüklədi: {filename}", actor="namizəd")
    except Exception:
        if os.path.exists(path):
            os.remove(path)
        raise
    notify_hr(cid, "sənəd göndərdi", "əlavə sənəd göndərdi", f"Fayl: {filename}")
    return {"ok": True, "filename": filename}


@router.get("/api/public/portal/{token}/documents/{doc_id}")
def download_portal_document(token: str, doc_id: int, request: Request):
    _limited(request, "download", 30)
    with db.conn() as c:
        candidate = _candidate(c, token)
        if not candidate:
            raise HTTPException(404, "Portal linki etibarsızdır")
        doc = c.execute(
            "SELECT filename, stored_path, content_type FROM candidate_documents WHERE id=? AND candidate_id=?",
            (doc_id, candidate["id"]),
        ).fetchone()
    if not doc or not os.path.isfile(doc["stored_path"]):
        raise HTTPException(404, "Sənəd tapılmadı")
    return FileResponse(doc["stored_path"], media_type=doc["content_type"] or "application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc['filename'])}"})


@router.post("/api/public/portal/{token}/messages")
def ask_hr(token: str, request: Request, body: dict):
    _limited(request, "message", 10)
    text = str(body.get("message") or "").strip()
    if len(text) < 3 or len(text) > 3000:
        raise HTTPException(400, "Mesaj 3–3000 simvol arasında olmalıdır")
    with db.conn() as c:
        candidate = _candidate(c, token)
        if not candidate:
            raise HTTPException(404, "Portal linki etibarsızdır")
        cur = c.execute(
            "INSERT INTO candidate_portal_messages(candidate_id, body) VALUES(?,?)",
            (candidate["id"], text),
        )
        db.log_event(c, candidate["id"], "portal_question", "Namizəd HR-a portal vasitəsilə sual göndərdi", actor="namizəd")
        mid = cur.lastrowid
    notify_hr(candidate["id"], "sual göndərdi", "HR-a sual göndərdi", "Sual: " + " ".join(text.split())[:300])
    return {"ok": True, "message_id": mid}


@router.get("/api/candidates/{cid}/portal-messages")
def hr_portal_messages(cid: int, request: Request):
    m = _main()
    m.require_staff(request)
    m.get_candidate_row(cid)
    with db.conn() as c:
        rows = c.execute(
            "SELECT * FROM candidate_portal_messages WHERE candidate_id=? ORDER BY id DESC", (cid,)
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/candidates/{cid}/portal-messages/{message_id}/answer")
def answer_candidate(cid: int, message_id: int, body: AnswerIn, request: Request):
    m = _main()
    m.require_staff(request)
    m.get_candidate_row(cid)
    answer = body.answer.strip()
    if not answer:
        raise HTTPException(400, "Cavab boş ola bilməz")
    with db.conn() as c:
        cur = c.execute(
            "UPDATE candidate_portal_messages SET answer=?, status='answered', answered_by=?, "
            "answered_at=CURRENT_TIMESTAMP WHERE id=? AND candidate_id=? AND status='open'",
            (answer, m.actor(request), message_id, cid),
        )
        if cur.rowcount != 1:
            raise HTTPException(404, "Açıq sual tapılmadı")
        db.log_event(c, cid, "portal_answer", "HR namizədin portal sualını cavablandırdı", actor=m.actor(request))
    return {"ok": True}


@router.get("/api/candidates/{cid}/decision-explanation")
def decision_explanation(cid: int, request: Request):
    """HR üçün audit oluna bilən meyar/sübut izahı; qərar yalnız insan tərəfindən verilir."""
    m = _main()
    m.require_staff(request)
    row = m.get_candidate_row(cid)
    import json
    if not row["analysis_json"]:
        raise HTTPException(409, "Namizəd hələ analiz edilməyib")
    try:
        a = json.loads(row["analysis_json"])
    except (TypeError, ValueError):
        raise HTTPException(500, "Analiz məlumatı oxunmadı")
    return {
        "ai_suggestion": a.get("decision"),
        "ai_reason": a.get("decision_reason") or "",
        "confidence": a.get("confidence") or "low",
        "summary": a.get("summary") or "",
        "must_have": a.get("must_have") or [],
        "scores": a.get("scores") or [],
        "method": a.get("method") or "unknown",
        "current_stage": row["stage"],
        "auto_moved_to_shortlisted": bool(a.get("auto_moved_to_shortlisted")),
        "human_review_required": True,
        "notice": "AI nəticəsi tövsiyə xarakterlidir. Sistem avtomatik rədd etmir. Shortlisted yalnız ilkin işarədir; yekun işə qəbul/rədd qərarını HR verir.",
    }


@router.get("/api/candidates/{cid}/portal-documents")
def hr_portal_documents(cid: int, request: Request):
    m = _main()
    m.require_staff(request)
    m.get_candidate_row(cid)
    with db.conn() as c:
        rows = c.execute(
            "SELECT id, filename, content_type, size_bytes, uploaded_at FROM candidate_documents "
            "WHERE candidate_id=? ORDER BY id DESC", (cid,)
        ).fetchall()
    return [dict(r) for r in rows]


@router.get("/api/candidates/{cid}/portal-documents/{doc_id}")
def hr_download_portal_document(cid: int, doc_id: int, request: Request):
    m = _main()
    m.require_staff(request)
    m.get_candidate_row(cid)
    with db.conn() as c:
        doc = c.execute(
            "SELECT filename, stored_path, content_type FROM candidate_documents WHERE id=? AND candidate_id=?",
            (doc_id, cid),
        ).fetchone()
    if not doc or not os.path.isfile(doc["stored_path"]):
        raise HTTPException(404, "Sənəd tapılmadı")
    return FileResponse(doc["stored_path"], media_type=doc["content_type"] or "application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc['filename'])}"})


@router.post("/api/candidates/{cid}/authorize-ai")
def authorize_external_ai(cid: int, body: AIConsentIn, request: Request):
    """HR attests that a candidate's separate cross-border AI consent is documented."""
    m = _main()
    m.require_staff(request)
    row = m.get_candidate_row(cid)
    evidence = body.evidence.strip()
    if not evidence:
        raise HTTPException(400, "Razılığın sənəd/reyestr istinadı qeyd edilməlidir")
    with db.conn() as c:
        c.execute(
            "UPDATE candidates SET crossborder_consent_at=CURRENT_TIMESTAMP, status='queued', error=NULL WHERE id=?",
            (cid,),
        )
        db.log_event(c, cid, "consent",
                     "Xarici AI xidmətlərinə ötürmə razılığı HR tərəfindən təsdiqləndi; sübut: " + evidence,
                     actor=m.actor(request))
    m._enqueue_candidate(cid, bool(row["extracted_json"]), m.actor(request))
    return {"ok": True, "status": "queued"}
