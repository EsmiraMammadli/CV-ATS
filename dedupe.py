"""Eyni şəxsin təkrar müraciətini aşkarlamaq (müxtəlif vakansiyalarda və ya fərqli faylla).

Əvvəllər yalnız eyni vakansiyada tam eyni fayl (SHA-256) tutulurdu. İndi namizədlər bu açarlarla müqayisə olunur:
- "same" (eyni şəxs): eyni email, eyni telefon (formatdan asılı olmayaraq) və ya eyni fayl
- "possible" (ehtimal): yalnız ad uyğundur, email/telefon uyğun gəlmir. Eyni adlı iki fərqli adam ola bilər, ona görə
  bu, hökm deyil, HR üçün xəbərdarlıqdır.

Sistem heç nəyi avtomatik silmir, birləşdirmir və ya rədd etmir. Məlumat yalnız admin və HR-a göstərilir:
namizəd başqa vakansiyada rədd edilibsə, bunu hiring manager görməməlidir. Public müraciət formu heç vaxt təkrarı bildirmir.
"""
from fastapi import APIRouter, Request

import db

router = APIRouter()

REASON_AZ = {"email": "eyni email", "phone": "eyni telefon", "file": "eyni CV faylı", "name": "oxşar ad"}


def _m():
    import main

    return main


def match(a, b):
    """İki namizəd sətri üçün (səbəblər, səviyyə) və ya None."""
    reasons = []
    if a["email_norm"] and a["email_norm"] == b["email_norm"]:
        reasons.append("email")
    if a["phone_norm"] and a["phone_norm"] == b["phone_norm"]:
        reasons.append("phone")
    if a["file_hash"] and a["file_hash"] == b["file_hash"]:
        reasons.append("file")
    if reasons:
        return reasons, "same"
    if a["name_norm"] and a["name_norm"] == b["name_norm"]:
        return ["name"], "possible"
    return None


_COLS = "c.id, c.vacancy_id, c.stage, c.total, c.decision, c.status, c.created_at, c.email_norm, c.phone_norm, c.name_norm, c.file_hash, v.title AS vtitle"


def for_candidate(c, cid: int) -> list[dict]:
    """Bir namizədin digər müraciətləri (öz vakansiyasındakı fərqli fayllar da daxil)."""
    me = c.execute(f"SELECT {_COLS} FROM candidates c JOIN vacancies v ON v.id=c.vacancy_id WHERE c.id=?", (cid,)).fetchone()
    if not me:
        return []
    others = c.execute(
        f"SELECT {_COLS} FROM candidates c JOIN vacancies v ON v.id=c.vacancy_id WHERE c.id<>? AND "
        "(c.email_norm=? OR c.phone_norm=? OR c.name_norm=? OR c.file_hash=?)",
        (cid, me["email_norm"], me["phone_norm"], me["name_norm"], me["file_hash"]),
    ).fetchall()
    out = []
    for o in others:
        m = match(me, o)
        if not m:
            continue
        reasons, level = m
        out.append({
            "id": o["id"], "vacancy_id": o["vacancy_id"], "vacancy_title": o["vtitle"],
            "same_vacancy": o["vacancy_id"] == me["vacancy_id"], "stage": o["stage"],
            "total": o["total"] if o["status"] == "done" else None, "decision": o["decision"],
            "created_at": o["created_at"], "reasons": reasons, "level": level,
        })
    out.sort(key=lambda x: (x["level"] != "same", x["created_at"] or ""), reverse=False)
    return out


def for_vacancy(c, vid: int) -> dict:
    """Vakansiyadakı hər namizəd üçün qısa xülasə: {id: {n, level, vacancies}} (yalnız təkrarı olanlar)."""
    rows = c.execute(f"SELECT {_COLS} FROM candidates c JOIN vacancies v ON v.id=c.vacancy_id").fetchall()
    idx: dict[tuple, list] = {}
    for r in rows:
        for k in ("email_norm", "phone_norm", "name_norm", "file_hash"):
            if r[k]:
                idx.setdefault((k, r[k]), []).append(r)
    out = {}
    for r in rows:
        if r["vacancy_id"] != vid:
            continue
        seen: dict[int, tuple] = {}
        for k in ("email_norm", "phone_norm", "name_norm", "file_hash"):
            if not r[k]:
                continue
            for o in idx.get((k, r[k]), ()):
                if o["id"] != r["id"] and o["id"] not in seen:
                    m = match(r, o)
                    if m:
                        seen[o["id"]] = (m[1], o)
        if seen:
            same = [o for lvl, o in seen.values() if lvl == "same"]
            out[r["id"]] = {
                "n": len(seen), "level": "same" if same else "possible",
                "vacancies": sorted({o["vtitle"] for _, o in seen.values() if o["vacancy_id"] != vid}),
            }
    return out


def note_new_candidate(cid: int, who: str = "sistem") -> None:
    """Emaldan sonra tarixçəyə qeyd yazır (yalnız 'same' səviyyəsində: ehtimal səviyyəsi tarixçəni doldurmasın)."""
    with db.conn() as c:
        found = [d for d in for_candidate(c, cid) if d["level"] == "same"]
        if not found:
            return
        places = []
        for d in found[:5]:
            where = "bu vakansiyada başqa fayl" if d["same_vacancy"] else d["vacancy_title"]
            places.append(f"{where} ({', '.join(REASON_AZ[r] for r in d['reasons'])})")
        db.log_event(c, cid, "duplicate", "Təkrar müraciət: " + "; ".join(places), actor=who)


@router.get("/api/candidates/{cid}/duplicates")
def candidate_duplicates(cid: int, request: Request):
    _m().require_staff(request)
    _m().get_candidate_row(cid)
    with db.conn() as c:
        items = for_candidate(c, cid)
    return {"items": [{**d, "reasons_az": [REASON_AZ[r] for r in d["reasons"]]} for d in items]}


@router.get("/api/vacancies/{vid}/duplicates")
def vacancy_duplicates(vid: int, request: Request):
    _m().require_staff(request)
    _m().get_vacancy(vid)
    with db.conn() as c:
        return for_vacancy(c, vid)
