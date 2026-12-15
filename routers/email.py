"""HR email drafts, approvals, and delivery endpoints."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import mailer
import privacy

router = APIRouter(tags=["email"])


class DraftIn(BaseModel):
    kind: str
    subject: str = ""
    body: str = ""
    lang: str = ""


class DraftEdit(BaseModel):
    subject: str
    body: str


def _main():
    import main
    return main


def get_outbox_row(mid: int):
    m = _main()
    with m.db.conn() as c:
        row = c.execute("SELECT * FROM outbox WHERE id=?", (mid,)).fetchone()
    if not row or row["candidate_id"] is None:
        raise HTTPException(404, "Məktub tapılmadı")
    return row


@router.get("/api/email/status")
def email_status():
    return mailer.status()


class TestIn(BaseModel):
    to: str = ""


@router.post("/api/admin/email/diagnose")
def email_diagnose(b: TestIn):
    """Yalnız admin: SMTP-ni addım-addım yoxlayır; `to` yazılsa sınaq məktubu da göndərir."""
    return {**mailer.diagnose(b.to.strip()), "problems": mailer.recent_problems()}


@router.post("/api/candidates/{cid}/emails")
def create_email_draft(cid: int, d: DraftIn, request: Request):
    m = _main()
    row = m.get_candidate_row(cid)
    if d.kind not in mailer.HR_KINDS:
        raise HTTPException(400, "Yanlış email növü")
    subject, body = d.subject, d.body
    if not (subject.strip() and body.strip()):
        if d.kind == "custom":
            raise HTTPException(400, "Mövzu və mətn boş ola bilməz")
        with m.db.conn() as c:
            vacancy = c.execute("SELECT title FROM vacancies WHERE id=?", (row["vacancy_id"],)).fetchone()
        link = ""
        if d.kind == "talent_invite":
            try:
                with m.db.conn() as c:
                    link = privacy.make_consent_link(c, cid)
            except ValueError as e:
                raise HTTPException(400, str(e))
        subject, body = mailer.render(
            d.kind, d.lang or None, {"name": row["name"] or "", "vacancy": vacancy["title"], "link": link, "time_block": ""}
        )
    try:
        with m.db.conn() as c:
            mid = mailer.create_draft(c, cid, d.kind, row["email"] or "", subject, body, m.actor(request))
    except mailer.MailError as e:
        raise HTTPException(400, str(e))
    return {"id": mid}


@router.put("/api/emails/{mid}")
def edit_email_draft(mid: int, e: DraftEdit):
    get_outbox_row(mid)
    try:
        m = _main()
        with m.db.conn() as c:
            mailer.update_draft(c, mid, e.subject, e.body)
    except mailer.MailError as ex:
        raise HTTPException(400, str(ex))
    return {"ok": True}


@router.delete("/api/emails/{mid}")
def delete_email_draft(mid: int):
    get_outbox_row(mid)
    try:
        m = _main()
        with m.db.conn() as c:
            mailer.cancel_draft(c, mid)
    except mailer.MailError as ex:
        raise HTTPException(400, str(ex))
    return {"ok": True}


@router.post("/api/emails/{mid}/send")
def send_email(mid: int, request: Request):
    m = _main()
    row = get_outbox_row(mid)
    if row["kind"] == "reject":
        candidate = m.get_candidate_row(row["candidate_id"])
        if candidate["stage"] != "Rejected":
            raise HTTPException(400, "Rədd məktubu üçün əvvəl namizədin mərhələsini \"Rədd edilib\" edin (səbəbi ilə). Qərar insan tərəfindən qeyd olunmalıdır")
    try:
        return mailer.send_draft(mid, m.actor(request))
    except mailer.MailError as ex:
        raise HTTPException(400, str(ex))
