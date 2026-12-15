"""Candidate reference-check records."""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(tags=["references"])


class ReferenceIn(BaseModel):
    full_name: str
    organization: str = ""
    job_title: str = ""
    email: str = ""
    phone: str = ""
    relationship: str = ""
    status: str = "pending"
    notes: str = ""


def _main():
    import main
    return main


@router.get("/api/candidates/{cid}/references")
def list_references(cid: int):
    m = _main()
    m.get_candidate_row(cid)
    with m.db.conn() as c:
        rows = c.execute("SELECT * FROM candidate_references WHERE candidate_id=? ORDER BY id DESC", (cid,)).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/candidates/{cid}/references")
def add_reference(cid: int, body: ReferenceIn, request: Request):
    m = _main()
    m.get_candidate_row(cid)
    name = body.full_name.strip()[:160]
    if not name:
        raise HTTPException(400, "Referans şəxsin adı boş ola bilməz")
    if body.status not in ("pending", "contacted", "verified", "unavailable", "concern"):
        raise HTTPException(400, "Yanlış yoxlama statusu")
    with m.db.conn() as c:
        cur = c.execute(
            "INSERT INTO candidate_references(candidate_id,full_name,organization,job_title,email,phone,relationship,status,notes,checked_by,checked_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,CASE WHEN ?='pending' THEN NULL ELSE CURRENT_TIMESTAMP END)",
            (cid, name, body.organization[:160], body.job_title[:160], body.email[:254], body.phone[:60],
             body.relationship[:160], body.status, body.notes[:2000], m.actor(request), body.status),
        )
        rid = cur.lastrowid
        m.db.log_event(c, cid, "reference", f"Referans əlavə edildi: {name}", actor=m.actor(request))
        row = c.execute("SELECT * FROM candidate_references WHERE id=?", (rid,)).fetchone()
    return dict(row)


@router.patch("/api/references/{rid}")
def update_reference(rid: int, body: ReferenceIn, request: Request):
    m = _main()
    if body.status not in ("pending", "contacted", "verified", "unavailable", "concern"):
        raise HTTPException(400, "Yanlış yoxlama statusu")
    with m.db.conn() as c:
        old = c.execute("SELECT * FROM candidate_references WHERE id=?", (rid,)).fetchone()
        if not old:
            raise HTTPException(404, "Referans tapılmadı")
        c.execute(
            "UPDATE candidate_references SET full_name=?,organization=?,job_title=?,email=?,phone=?,relationship=?,status=?,notes=?,checked_by=?,"
            "checked_at=CASE WHEN ?='pending' THEN NULL ELSE CURRENT_TIMESTAMP END WHERE id=?",
            (body.full_name.strip()[:160], body.organization[:160], body.job_title[:160], body.email[:254], body.phone[:60],
             body.relationship[:160], body.status, body.notes[:2000], m.actor(request), body.status, rid),
        )
        m.db.log_event(c, old["candidate_id"], "reference", f"Referans statusu yeniləndi: {body.full_name[:120]} — {body.status}", actor=m.actor(request))
        row = c.execute("SELECT * FROM candidate_references WHERE id=?", (rid,)).fetchone()
    return dict(row)


@router.delete("/api/references/{rid}")
def delete_reference(rid: int, request: Request):
    m = _main()
    with m.db.conn() as c:
        row = c.execute("SELECT * FROM candidate_references WHERE id=?", (rid,)).fetchone()
        if not row:
            raise HTTPException(404, "Referans tapılmadı")
        c.execute("DELETE FROM candidate_references WHERE id=?", (rid,))
        m.db.log_event(c, row["candidate_id"], "reference", f"Referans silindi: {row['full_name']}", actor=m.actor(request))
    return {"ok": True}
