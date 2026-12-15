"""Namizədləri yan-yana müqayisə: bir sorğuda analiz, çıxarılmış məlumat, müsahibə scorecard-ı və təkrar müraciət.

Qaydalar:
- 2-4 namizəd, hamısı eyni vakansiyadan (fərqli vakansiyaların meyarları müqayisə olunmur).
- Scorecard görünməsi namizəd kartındakı ilə eynidir: admin/HR hamısını görür, hiring manager yalnız öz qiymətini verəndən sonra.
- Təkrar müraciət məlumatı yalnız admin və HR üçündür.
"""
from fastapi import APIRouter, HTTPException, Request

import db

router = APIRouter()


def _m():
    import main

    return main


@router.get("/api/compare")
def compare(ids: str, request: Request):
    m = _m()
    try:
        want = list(dict.fromkeys(int(x) for x in ids.split(",") if x.strip()))
    except ValueError:
        raise HTTPException(400, "Yanlış namizəd siyahısı")
    if not 2 <= len(want) <= 4:
        raise HTTPException(400, "2-4 namizəd seçin")
    import dedupe
    import hiring

    u = request.state.user
    staff = u["role"] in ("admin", "hr")
    out, vac = [], None
    with db.conn() as c:
        for cid in want:
            r = c.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
            if not r:
                raise HTTPException(404, f"Namizəd #{cid} tapılmadı")
            if vac is None:
                vac = r["vacancy_id"]
            elif r["vacancy_id"] != vac:
                raise HTTPException(400, "Müqayisə yalnız eyni vakansiyanın namizədləri üçündür")
            d = m.row_to_candidate(r)
            cards = hiring._cards(c, cid)
            mine = any(x["user_id"] == u["id"] for x in cards)
            visible = cards if (staff or mine) else []
            d["scorecard"] = {"summary": hiring._summary(visible) if visible else None, "hidden_others": bool(cards) and not visible} if cards else None
            d["notes_count"] = c.execute("SELECT COUNT(*) FROM notes WHERE candidate_id=?", (cid,)).fetchone()[0]
            d["duplicates"] = len(dedupe.for_candidate(c, cid)) if staff else None
            out.append(d)
        v = c.execute("SELECT * FROM vacancies WHERE id=?", (vac,)).fetchone()
    return {"vacancy": m.vacancy_dict(v), "candidates": out}
