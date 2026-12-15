"""Vacancy and candidate HTTP routes. Core processing helpers stay in main.py."""
import json
import mimetypes
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

router = APIRouter(tags=["vacancies", "candidates"])


class VacancyIn(BaseModel):
    title: str
    description: str = ""
    criteria: dict


class StatusIn(BaseModel):
    status: str


class StageIn(BaseModel):
    stage: str
    reason: str = ""
    offer_when: str = ""
    offer_location: str = ""
    offer_deadline: str = ""
    lang: str = ""


class NoteIn(BaseModel):
    text: str


class GenIn(BaseModel):
    title: str = ""
    description: str


class PublicToggle(BaseModel):
    enabled: bool
    rotate: bool = False


def _main():
    import main
    return main


@router.get("/api/stages")
def stages():
    return _main().STAGES


@router.post("/api/criteria/generate")
def api_generate_criteria(body: GenIn):
    m = _main()
    if len(body.description.strip()) < 30:
        raise HTTPException(400, "İş elanının mətnini yapışdırın (ən azı bir neçə cümlə)")
    try:
        return m.generate_criteria(body.title, body.description)
    except Exception as e:
        raise HTTPException(502, f"Kriteriyalar yaradıla bilmədi: {str(e)[:200]}")


@router.post("/api/vacancies")
def create_vacancy(v: VacancyIn):
    m = _main()
    if not v.title.strip():
        raise HTTPException(400, "Vakansiyanın adı boş ola bilməz")
    criteria = m.validate_criteria(v.criteria)
    with m.db.conn() as c:
        cur = c.execute(
            "INSERT INTO vacancies(title, description, criteria_json, status) VALUES(?,?,?, 'open')",
            (v.title.strip(), v.description, json.dumps(criteria, ensure_ascii=False)),
        )
        m.save_version(c, cur.lastrowid, v.title.strip(), v.description, json.dumps(criteria, ensure_ascii=False))
        return {"id": cur.lastrowid}


@router.get("/api/vacancies")
def list_vacancies():
    m = _main()
    with m.db.conn() as c:
        rows = c.execute("SELECT * FROM vacancies ORDER BY id DESC").fetchall()
        counts = {r["vacancy_id"]: r["n"] for r in c.execute("SELECT vacancy_id, COUNT(*) n FROM candidates GROUP BY vacancy_id")}
    out = []
    for row in rows:
        item = m.vacancy_dict(row)
        item["candidate_count"] = counts.get(row["id"], 0)
        out.append(item)
    return out


@router.put("/api/vacancies/{vid}")
def update_vacancy(vid: int, v: VacancyIn):
    m = _main()
    m.get_vacancy(vid)
    if not v.title.strip():
        raise HTTPException(400, "Vakansiyanın adı boş ola bilməz")
    criteria = m.validate_criteria(v.criteria)
    criteria_json = json.dumps(criteria, ensure_ascii=False)
    with m.db.conn() as c:
        old = m.get_vacancy(vid)
        m.save_version(c, vid, old["title"], old["description"], old["criteria_json"])
        c.execute("UPDATE vacancies SET title=?, description=?, criteria_json=? WHERE id=?",
                  (v.title.strip(), v.description, criteria_json, vid))
        m.save_version(c, vid, v.title.strip(), v.description, criteria_json)
    return {"ok": True}


@router.get("/api/vacancies/{vid}/versions")
def vacancy_versions(vid: int):
    m = _main()
    m.get_vacancy(vid)
    with m.db.conn() as c:
        rows = c.execute("SELECT * FROM vacancy_versions WHERE vacancy_id=? ORDER BY id DESC", (vid,)).fetchall()
    count = len(rows)
    return [{"id": r["id"], "number": count - i, "title": r["title"], "description": r["description"] or "",
             "created_at": r["created_at"], "criteria": json.loads(r["criteria_json"])} for i, r in enumerate(rows)]


@router.delete("/api/vacancies/{vid}")
def delete_vacancy(vid: int):
    m = _main()
    m.get_vacancy(vid)
    with m.db.conn() as c:
        rows = c.execute("SELECT id, stored_path FROM candidates WHERE vacancy_id=?", (vid,)).fetchall()
        m.db.erase_candidates(c, rows)
        import trash
        trash.purge_vacancy(c, vid)   # vakansiya silinəndə səbətdəki namizədləri də həmişəlik silinir
        c.execute("DELETE FROM vacancy_versions WHERE vacancy_id=?", (vid,))
        c.execute("DELETE FROM vacancies WHERE id=?", (vid,))
    return {"deleted_candidates": len(rows)}


@router.post("/api/vacancies/{vid}/status")
def set_vacancy_status(vid: int, body: StatusIn):
    m = _main()
    m.get_vacancy(vid)
    if body.status not in ("open", "archived"):
        raise HTTPException(400, "Yanlış status")
    with m.db.conn() as c:
        c.execute("UPDATE vacancies SET status=? WHERE id=?", (body.status, vid))
    return {"ok": True}


@router.post("/api/vacancies/{vid}/rescore")
def rescore(vid: int):
    m = _main()
    m.get_vacancy(vid)
    with m.db.conn() as c:
        rows = c.execute("SELECT id, extracted_json FROM candidates WHERE vacancy_id=? AND status IN ('done','error') "
                         "AND crossborder_consent_at IS NOT NULL", (vid,)).fetchall()
        ids = [(r["id"], bool(r["extracted_json"])) for r in rows]
        c.executemany("UPDATE candidates SET status='queued', error=NULL WHERE id=?", [(i,) for i, _ in ids])
        manual = c.execute("SELECT COUNT(*) n FROM candidates WHERE vacancy_id=? AND crossborder_consent_at IS NULL",
                           (vid,)).fetchone()["n"]
    for cid, has_data in ids:
        m._enqueue_candidate(cid, has_data)
    return {"queued": len(ids), "manual_review": manual}


@router.post("/api/vacancies/{vid}/candidates")
def upload_cvs(vid: int, request: Request, files: list[UploadFile] = File(...),
               crossborder: str = Form("")):
    m = _main()
    vacancy = m.get_vacancy(vid)
    if (vacancy["status"] or "open") != "open":
        raise HTTPException(400, "Vakansiya arxivdədir. Əvvəl onu yenidən aktiv edin")
    if not m.limiter.hit(f"upload:{m.actor(request)}", 300, 600):
        raise HTTPException(429, "Çox sayda yükləmə. Bir az gözləyin")
    authorized = crossborder.lower() in ("1", "true", "on", "yes")
    return [m.ingest_file(vid, f.filename, f.file.read(m.MAX_FILE_MB * 1024 * 1024 + 1),
                          "hr", m.actor(request), crossborder=authorized) for f in files]


@router.post("/api/vacancies/{vid}/public")
def set_public(vid: int, body: PublicToggle):
    m = _main()
    if body.enabled and os.getenv("PANEL_ONLY_CV", "0") == "1":
        raise HTTPException(403, "CV yalnız paneldən əlavə edilir")
    vacancy = m.get_vacancy(vid)
    token = vacancy["public_token"]
    if body.rotate or not token:
        import secrets
        token = secrets.token_urlsafe(16)
    with m.db.conn() as c:
        c.execute("UPDATE vacancies SET public_token=?, public_open=? WHERE id=?", (token, int(body.enabled), vid))
    return {"enabled": body.enabled, "token": token if body.enabled else None}


def _public_vacancy(token: str):
    if os.getenv("PANEL_ONLY_CV", "0") == "1":
        raise HTTPException(404, "CV yalnız paneldən əlavə edilir")
    m = _main()
    with m.db.conn() as c:
        vacancy = c.execute("SELECT * FROM vacancies WHERE public_token=? AND public_open=1", (token,)).fetchone()
    if not vacancy or (vacancy["status"] or "open") != "open":
        raise HTTPException(404, "Bu müraciət linki aktiv deyil")
    return vacancy


@router.get("/api/public/vacancies")
def public_vacancies():
    """Public career list: only open vacancies explicitly published by HR."""
    if os.getenv("PANEL_ONLY_CV", "0") == "1":
        return {"company_name": os.getenv("COMPANY_NAME", "Karyera"), "vacancies": []}
    m = _main()
    with m.db.conn() as c:
        rows = c.execute(
            "SELECT title, description, public_token, created_at FROM vacancies "
            "WHERE (status IS NULL OR status='open') AND public_open=1 AND public_token IS NOT NULL "
            "ORDER BY id DESC"
        ).fetchall()
    return {
        "company_name": os.getenv("COMPANY_NAME", "Karyera"),
        "vacancies": [{"title": r["title"], "description": r["description"] or "",
                       "token": r["public_token"], "created_at": r["created_at"]} for r in rows],
    }


@router.get("/api/public/vacancy/{token}")
def public_vacancy(token: str):
    m = _main()
    vacancy = _public_vacancy(token)
    return {"title": vacancy["title"], "description": vacancy["description"] or "", "max_mb": m.MAX_FILE_MB,
            "retention_days": m.RETENTION_DAYS, "talent_days": m.privacy.talent_days()}


@router.post("/api/public/apply/{token}")
def public_apply(token: str, request: Request, file: UploadFile = File(...), consent: str = Form(""),
                 talent: str = Form(""), crossborder: str = Form("")):
    m = _main()
    vacancy = _public_vacancy(token)
    ip = m.client_ip(request)
    if not (m.limiter.hit(f"apply-ip:{ip}", 5, 3600) and m.limiter.hit(f"apply-vac:{vacancy['id']}", 300, 3600)):
        raise HTTPException(429, "Çox sayda müraciət. Bir az sonra yenidən cəhd edin")
    if consent.lower() not in ("1", "true", "on", "yes"):
        raise HTTPException(400, "Müraciət üçün şəxsi məlumatların işlənməsinə razılıq lazımdır")
    result = m.ingest_file(vacancy["id"], file.filename or "cv", file.file.read(m.MAX_FILE_MB * 1024 * 1024 + 1),
                           "public", "namizəd (public forma)", consent=True,
                           talent=talent.lower() in ("1", "true", "on", "yes"),
                           crossborder=crossborder.lower() in ("1", "true", "on", "yes"))
    if result["status"] == "skipped" and "Təkrar" not in result["error"]:
        raise HTTPException(400, result["error"])
    if result.get("id"):
        import hiring
        with m.db.conn() as c:
            portal_token = hiring.ensure_track(c, result["id"])
        base = m.mailer.base_url() or str(request.base_url).rstrip("/")
        return {"ok": True, "portal_url": f"{base}/status.html?token={portal_token}",
                "status": result["status"], "manual_review": result["status"] == "manual_review"}
    return {"ok": True}


@router.get("/api/vacancies/{vid}/candidates")
def list_candidates(vid: int):
    m = _main()
    with m.db.conn() as c:
        rows = c.execute("SELECT * FROM candidates WHERE vacancy_id=? ORDER BY total DESC, id", (vid,)).fetchall()
        invited = {r["candidate_id"] for r in c.execute(
            "SELECT DISTINCT s.candidate_id FROM schedules s JOIN candidates ca ON ca.id=s.candidate_id WHERE ca.vacancy_id=?", (vid,))}
    return [{**m.row_to_candidate(r), "had_interview": r["id"] in invited} for r in rows]


@router.get("/api/vacancies/{vid}/progress")
def progress(vid: int):
    m = _main()
    with m.db.conn() as c:
        rows = c.execute("SELECT status, COUNT(*) n FROM candidates WHERE vacancy_id=? GROUP BY status", (vid,)).fetchall()
    counts = {r["status"] or "done": r["n"] for r in rows}
    total = sum(counts.values())
    pending = counts.get("queued", 0) + counts.get("processing", 0)
    return {"total": total, "pending": pending, "done": counts.get("done", 0),
            "error": counts.get("error", 0), "finished": total - pending}


@router.get("/api/candidates/{cid}")
def candidate_detail(cid: int):
    m = _main()
    row = m.get_candidate_row(cid)
    data = m.row_to_candidate(row)
    with m.db.conn() as c:
        booking = c.execute("SELECT id FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        data["latest_schedule_id"] = booking["id"] if booking else None
        data["notes"] = [dict(n) for n in c.execute("SELECT id, text, author, created_at FROM notes WHERE candidate_id=? ORDER BY id DESC", (cid,))]
        data["history"] = [dict(h) for h in c.execute("SELECT id, event, detail, actor, created_at FROM history WHERE candidate_id=? ORDER BY id DESC", (cid,))]
    data["interview"] = json.loads(row["interview_json"]) if row["interview_json"] else []
    data["interview_result"] = json.loads(row["interview_result_json"] or "{}")
    with m.db.conn() as c:
        data["emails"] = m.mailer.list_for_candidate(c, cid)
    return data


@router.post("/api/candidates/{cid}/quotes")
def refresh_quotes(cid: int, request: Request):
    m = _main()
    m.require_staff(request)
    row = m.get_candidate_row(cid)
    if not row["crossborder_consent_at"]:
        raise HTTPException(409, "Xarici AI emalı razılığı yoxdur")
    if not row["analysis_json"]:
        raise HTTPException(400, "Namizəd hələ qiymətləndirilməyib")
    if not m.limiter.hit(f"quotes:{request.state.user['id']}", 30, 600):
        raise HTTPException(429, "Çox cəhd edildi")
    analysis = json.loads(row["analysis_json"])
    m.attach_quotes(analysis, None, row, row["name"] or "")
    if analysis["quotes_status"] != "ok":
        raise HTTPException(400, "Sitat tapmaq alınmadı (CV faylı yoxdur, oxunmur və ya AI cavab vermədi)")
    with m.db.conn() as c:
        c.execute("UPDATE candidates SET analysis_json=? WHERE id=?", (json.dumps(analysis, ensure_ascii=False), cid))
        m.db.log_event(c, cid, "analyzed", "CV sitatları yeniləndi (bal dəyişməyib)", actor=m.actor(request))
    return {"ok": True}


@router.get("/api/candidates/{cid}/file")
def candidate_file(cid: int):
    m = _main()
    row = m.get_candidate_row(cid)
    path = row["stored_path"]
    if not path or not os.path.exists(path):
        raise HTTPException(404, "Fayl saxlanmayıb")
    media_type = mimetypes.guess_type(row["filename"])[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type,
                        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(row['filename'])}"})


@router.patch("/api/candidates/{cid}/stage")
def set_stage(cid: int, body: StageIn, request: Request):
    return apply_stage(
        cid, body, _main().actor(request),
        (getattr(request.state, "user", {}) or {}).get("id"),
        _main().mailer.base_url() or str(request.base_url).rstrip("/"),
        allow_accepted=False,
    )


def apply_stage(cid: int, body: StageIn, who: str, uid, base: str, allow_accepted: bool = False, expected_booking=None, absence_result=None,
                suppress_mail: bool = False):
    m = _main()
    if body.stage == "Accepted" and not allow_accepted:
        raise HTTPException(400, "Bu mərhələ yalnız namizəd təklifi qəbul etdikdə yaranır")
    if body.stage not in m.STAGES:
        raise HTTPException(400, "Yanlış mərhələ")
    row = m.get_candidate_row(cid)
    if row["stage"] == body.stage and expected_booking is None:
        return {"ok": True, "mail_status": "unchanged"}
    if body.stage == "Offer":
        if not (body.offer_when.strip() and body.offer_location.strip() and body.offer_deadline.strip()):
            raise HTTPException(400, "Təklif tarixi, ünvan və cavab deadline-ı mütləqdir")
        try:
            offer_local = datetime.strptime(body.offer_when.strip(), "%Y-%m-%d %H:%M")
            deadline_local = datetime.strptime(body.offer_deadline.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            raise HTTPException(400, "Tarix formatı YYYY-MM-DD HH:MM olmalıdır")
        offset = int(os.getenv("INTERVIEW_UTC_OFFSET", "4"))
        now_local = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=offset)
        if deadline_local <= now_local:
            raise HTTPException(400, "Cavab üçün son tarix gələcək vaxt olmalıdır")
        if offer_local <= now_local:
            raise HTTPException(400, "İşə başlama tarixi gələcək vaxt olmalıdır")
        if deadline_local >= offer_local:
            raise HTTPException(400, "Cavab üçün son tarix işə başlama tarixindən əvvəl olmalıdır")
    with m.db.conn() as c:
        if not m.db.using_postgres():
            c.execute("BEGIN IMMEDIATE")

        sql = "SELECT * FROM candidates WHERE id=?"
        if m.db.using_postgres():
            sql += " FOR UPDATE"

        row = c.execute(sql, (cid,)).fetchone()
        if not row:
            raise HTTPException(404, "Namizəd tapılmadı")

        if expected_booking is not None:
            latest = c.execute("SELECT id,status,chosen_at FROM schedules WHERE candidate_id=? ORDER BY id DESC LIMIT 1"
                               + (" FOR UPDATE" if m.db.using_postgres() else ""), (cid,)).fetchone()
            if (row["stage"] not in ("Interview", "Shortlisted") or not latest or latest["status"] != "booked"
                    or (latest["id"], latest["chosen_at"]) != expected_booking):
                raise HTTPException(409, "Müsahibə və ya mərhələ dəyişib")
            c.execute("UPDATE candidates SET interview_result_json=? WHERE id=?", (json.dumps(absence_result,ensure_ascii=False),cid))
            m.db.log_event(c,cid,"interview","HR müsahibədə iştirak edilmədiyini təsdiqlədi",actor=who)
        if row["stage"] == body.stage:
            return {"ok": True, "mail_status": "unchanged"}

        c.execute("UPDATE candidates SET stage=? WHERE id=?", (body.stage, cid))
        c.execute(
            "UPDATE outbox SET status='superseded' "
            "WHERE candidate_id=? "
            "AND kind='status_update' AND status IN ('failed','sending')",
            (cid,),
        )
        c.execute(
            "DELETE FROM outbox WHERE candidate_id=? "
            "AND kind='status_update' AND status='draft'",
            (cid,),
        )
        if body.stage != "Offer":
            c.execute(
                "UPDATE offer_responses SET status='superseded' "
                "WHERE candidate_id=? AND status='pending'",
                (cid,),
            )
        detail = f"{row['stage']} → {body.stage}"
        if body.reason.strip():
            detail += f" (səbəb: {body.reason.strip()[:200]})"
        stage_event_id = m.db.log_event(c, cid, "stage", detail, actor=who)
    offer_data = body.model_dump()
    offer_data["stage_event_id"] = stage_event_id
    offer_data["created_by_id"] = uid
    offer_data["suppress_mail"] = suppress_mail   # yalnız daxili çağırışlar (API-dən verilmir)
    mail_status = m.hiring.on_stage_change(
        cid, body.stage, who, base,
        offer_data,
    )
    return {"ok": True, "mail_status": mail_status, "mail_detail": getattr(mail_status, "detail", "")}


@router.post("/api/candidates/{cid}/notes")
def add_note(cid: int, body: NoteIn, request: Request):
    m = _main()
    m.get_candidate_row(cid)
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Qeyd boş ola bilməz")
    with m.db.conn() as c:
        c.execute("INSERT INTO notes(candidate_id, text, author) VALUES(?,?,?)", (cid, text[:2000], m.actor(request)))
        m.db.log_event(c, cid, "note", text[:80], actor=m.actor(request))
    return {"ok": True}


@router.post("/api/candidates/{cid}/interview-questions")
def interview_questions(cid: int, request: Request):
    m = _main()
    row = m.get_candidate_row(cid)
    m.require_staff(request)
    if not row["crossborder_consent_at"]:
        raise HTTPException(409, "Xarici AI emalı razılığı yoxdur")
    if not row["analysis_json"] or not row["extracted_json"]:
        raise HTTPException(400, "Namizəd hələ analiz olunmayıb")
    with m.db.conn() as c:
        vacancy = c.execute("SELECT title FROM vacancies WHERE id=?", (row["vacancy_id"],)).fetchone()
    try:
        questions = m.generate_interview_questions(json.loads(row["extracted_json"]), json.loads(row["analysis_json"]), vacancy["title"])
    except Exception as e:
        raise HTTPException(502, f"Suallar yaradıla bilmədi: {str(e)[:200]}")
    with m.db.conn() as c:
        c.execute("UPDATE candidates SET interview_json=?, interview_result_json=NULL WHERE id=?", (json.dumps(json.loads(row["interview_json"] or "[]") + [dict(q, source="AI") for q in questions], ensure_ascii=False), cid))
        m.db.log_event(c, cid, "interview", "Müsahibə sualları yaradıldı", actor=m.actor(request))
    return questions


@router.post("/api/candidates/{cid}/reprocess")
def reprocess(cid: int, request: Request):
    m = _main()
    row = m.get_candidate_row(cid)
    if not row["crossborder_consent_at"]:
        raise HTTPException(409, "Xarici AI emalı üçün namizədin ayrıca razılığı əvvəlcə qeydə alınmalıdır")
    with m.db.conn() as c:
        c.execute("UPDATE candidates SET status='queued', error=NULL WHERE id=?", (cid,))
    m._enqueue_candidate(cid, False, m.actor(request))
    return {"ok": True}


class BulkDeleteIn(BaseModel):
    ids: list[int]


@router.post("/api/candidates/bulk-delete")
def bulk_delete_candidates(b: BulkDeleteIn, request: Request):
    """Seçilmiş namizədləri SƏBƏTƏ atır (R5.1). Həmişəlik silmə Səbət bölməsindən edilir. Yalnız admin və HR."""
    m = _main()
    m.require_staff(request)
    ids = list(dict.fromkeys(i for i in b.ids if isinstance(i, int)))[:500]
    if not ids:
        raise HTTPException(400, "Namizəd seçilməyib")
    import trash
    with m.db.conn() as c:
        deleted = trash.trash_candidates(c, ids, m.actor(request))
    m.logger.info("candidates_trashed count=%s actor=%s", deleted, m.actor(request))
    return {"deleted": deleted, "trashed": deleted, "not_found": len(ids) - deleted, "trash_days": trash.days()}


@router.delete("/api/candidates/{cid}")
def delete_candidate(cid: int, request: Request):
    """Namizədi səbətə atır (R5.1)."""
    m = _main()
    m.require_staff(request)
    m.get_candidate_row(cid)
    import trash
    with m.db.conn() as c:
        trash.trash_candidates(c, [cid], m.actor(request))
    return {"ok": True, "trashed": True, "trash_days": trash.days()}


class TrashIn(BaseModel):
    ids: list[int] = []
    all: bool = False


@router.get("/api/trash")
def trash_list(request: Request):
    m = _main()
    m.require_staff(request)
    import trash
    with m.db.conn() as c:
        return {"items": trash.listing(c), "days": trash.days()}


def _trash_ids(c, b: TrashIn) -> list[int]:
    if b.all:
        return [r["id"] for r in c.execute("SELECT id FROM candidate_trash ORDER BY id").fetchall()]
    ids = list(dict.fromkeys(i for i in b.ids if isinstance(i, int)))[:1000]
    if not ids:
        raise HTTPException(400, "Heç nə seçilməyib")
    return ids


@router.post("/api/trash/restore")
def trash_restore(b: TrashIn, request: Request):
    m = _main()
    m.require_staff(request)
    import trash
    with m.db.conn() as c:
        if not m.db.using_postgres():
            c.execute("BEGIN IMMEDIATE")
        return trash.restore(c, _trash_ids(c, b), m.actor(request))


@router.post("/api/trash/purge")
def trash_purge(b: TrashIn, request: Request):
    """Həmişəlik silmə: CV faylı və bütün məlumat. Geri qaytarmaq olmur."""
    m = _main()
    m.require_staff(request)
    import trash
    with m.db.conn() as c:
        n = trash.purge(c, _trash_ids(c, b))
    m.logger.info("trash_purged count=%s actor=%s", n, m.actor(request))
    return {"purged": n}
