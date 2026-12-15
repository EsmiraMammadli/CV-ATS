"""İşə qəbul hesabatları: mərhələlər üzrə konversiya, müddətlər və mənbə effektivliyi.

Mərhələ keçidlərinin vaxtı yeni cədvəldən yox, mövcud tarixçədən (history) götürülür: beləliklə köhnə bazadakı
namizədlər üçün də hesabat işləyir. İki hadisə növü oxunur:
- "stage": "Köhnə → Yeni (səbəb: ...)" (HR və ya lövhə ilə dəyişiklik)
- "analyzed"/"rescored" və təfərrüatda "(avtomatik Shortlisted)" (sistem uyğun namizədi özü Shortlisted edəndə)

Hesabat yalnız ümumi saylar və orta müddətlər göstərir, namizəd adı və ya əlaqə məlumatı yoxdur, ona görə
hiring manager (baxış rolu) da görə bilər. Kiçik nümunələr (MIN_N-dən az) "az nümunə" kimi işarələnir.
"""
import csv
import io
import re
from datetime import datetime, timezone
from statistics import mean, median

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

import db

router = APIRouter()

PATH = ["New", "Shortlisted", "Interview", "Offer"]        # əsas yol; "Rejected" yoldan kənar çıxışdır
STAGE_AZ = {"New": "Yeni", "Shortlisted": "Shortlist", "Interview": "Müsahibə", "Offer": "Təklif", "Rejected": "Rədd edilib", "Withdrawn": "Namizəd ləğv etdi"}
SOURCE_AZ = {"hr": "HR yükləməsi (fayl/ZIP)", "public": "Public müraciət formu", "email": "Email qutusu"}
MIN_N = 5
_FMT = "%Y-%m-%d %H:%M:%S"
_MOVE = re.compile(r"^(\w+) → (\w+)")


def _m():
    import main

    return main


def _t(s):
    try:
        return datetime.strptime((s or "")[:19], _FMT)
    except ValueError:
        return None


def _days(a, b):
    return max((b - a).total_seconds(), 0) / 86400


def _stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return {"n": 0, "avg_days": None, "median_days": None}
    return {"n": len(vals), "avg_days": round(mean(vals), 1), "median_days": round(median(vals), 1)}


def _pct(a, b):
    return round(100 * a / b, 1) if b else None


def _timeline(cand, events):
    """[(mərhələ, vaxt)] sıralı. Başlanğıc: 'New' müraciət anında; sonra tarixçədəki keçidlər."""
    t0 = _t(cand["created_at"])
    tl = [("New", t0)]
    for ev in events:
        t = _t(ev["created_at"])
        if ev["event"] == "stage":
            m = _MOVE.match(ev["detail"] or "")
            if m and m.group(2) in STAGE_AZ:
                tl.append((m.group(2), t))
        elif "(avtomatik Shortlisted)" in (ev["detail"] or ""):
            tl.append(("Shortlisted", t))
    tl = [x for x in tl if x[1] is not None]
    tl.sort(key=lambda x: x[1])
    return tl


def _reached_idx(cand, tl):
    """Əsas yolda çatdığı ən uzaq mərhələ (Rejected sayılmır; tarixçədə iz yoxdursa, indiki mərhələ də nəzərə alınır)."""
    stages = {s for s, _ in tl} | {cand["stage"]}
    return max((PATH.index(s) for s in stages if s in PATH), default=0)


def _first(tl, stage):
    return next((t for s, t in tl if s == stage), None)


def build(c, vid: int = 0, days: int = 0) -> dict:
    where, args = "1=1", []
    if vid:
        where += " AND c.vacancy_id=?"
        args.append(vid)
    if days:
        where += " AND c.created_at >= datetime('now', ?)"
        args.append(f"-{days} days")
    cands = c.execute(
        f"SELECT c.id, c.vacancy_id, c.stage, c.source, c.status, c.total, c.decision, c.created_at "
        f"FROM candidates c WHERE {where}", args).fetchall()
    ev_by: dict[int, list] = {}
    for ev in c.execute(
            f"SELECT h.candidate_id, h.event, h.detail, h.created_at FROM history h JOIN candidates c ON c.id=h.candidate_id "
            f"WHERE {where} AND (h.event='stage' OR h.event IN ('analyzed','rescored')) ORDER BY h.id", args):
        ev_by.setdefault(ev["candidate_id"], []).append(ev)

    info = {}
    for r in cands:
        tl = _timeline(r, ev_by.get(r["id"], []))
        info[r["id"]] = {"r": r, "tl": tl, "idx": _reached_idx(r, tl), "t0": _t(r["created_at"])}

    # ---- konversiya hunisi
    n_all = len(cands)
    reached = [sum(1 for x in info.values() if x["idx"] >= i) for i in range(len(PATH))]
    funnel = []
    for i, s in enumerate(PATH):
        funnel.append({
            "stage": s, "reached": reached[i],
            "conv_prev": _pct(reached[i], reached[i - 1]) if i else None,
            "conv_total": _pct(reached[i], n_all),
            "current": sum(1 for x in info.values() if x["r"]["stage"] == s),
            "dropped": sum(1 for x in info.values() if x["r"]["stage"] == "Rejected" and x["idx"] == i),
        })
    rejected = sum(1 for x in info.values() if x["r"]["stage"] == "Rejected")

    # ---- müddətlər: müraciətdən mərhələyə ilk çatana qədər
    timings = []
    for s in PATH[1:]:
        vals = []
        for x in info.values():
            t = _first(x["tl"], s)
            if t and x["t0"]:
                vals.append(_days(x["t0"], t))
        timings.append({"stage": s, **_stats(vals)})

    # ---- mərhələdə orta qalma (tamamlanmış keçidlər; hazırda orada olanlar sayılmır)
    spent: dict[str, list] = {s: [] for s in PATH}
    for x in info.values():
        tl = x["tl"]
        for (s1, t1), (_s2, t2) in zip(tl, tl[1:]):
            if s1 in spent:
                spent[s1].append(_days(t1, t2))
    in_stage = [{"stage": s, **_stats(spent[s])} for s in PATH]

    # ---- vakansiya üzrə: açılandan ilk təklifə qədər
    vac_rows = []
    vq = "SELECT id, title, status, created_at FROM vacancies" + (" WHERE id=?" if vid else "") + " ORDER BY id DESC"
    for v in c.execute(vq, [vid] if vid else []):
        mine = [x for x in info.values() if x["r"]["vacancy_id"] == v["id"]]
        if not mine and not vid:
            continue
        offers = [t for x in mine for t in [_first(x["tl"], "Offer")] if t]
        vt = _t(v["created_at"])
        vac_rows.append({
            "id": v["id"], "title": v["title"], "status": v["status"] or "open", "candidates": len(mine),
            "interviews": sum(1 for x in mine if x["idx"] >= 2), "offers": sum(1 for x in mine if x["idx"] >= 3),
            "days_to_first_offer": round(_days(vt, min(offers)), 1) if offers and vt else None,
            "days_open": round(_days(vt, datetime.now(timezone.utc).replace(tzinfo=None)), 1) if vt else None,
        })
    fills = [v["days_to_first_offer"] for v in vac_rows if v["days_to_first_offer"] is not None]

    # ---- mənbə effektivliyi
    groups: dict[str, list] = {}
    for x in info.values():
        groups.setdefault(x["r"]["source"] or "hr", []).append(x)
    sources = []
    for src, xs in groups.items():
        done = [x for x in xs if x["r"]["status"] == "done"]
        to_int = [_days(x["t0"], _first(x["tl"], "Interview")) for x in xs if x["t0"] and _first(x["tl"], "Interview")]
        n = len(xs)
        sources.append({
            "source": src, "label": SOURCE_AZ.get(src, src), "candidates": n, "small": n < MIN_N,
            "avg_score": round(mean(x["r"]["total"] for x in done), 1) if done else None,
            "shortlist_rate": _pct(sum(1 for x in done if x["r"]["decision"] == "shortlist"), len(done)),
            "interview_rate": _pct(sum(1 for x in xs if x["idx"] >= 2), n),
            "offer_rate": _pct(sum(1 for x in xs if x["idx"] >= 3), n),
            "rejected_rate": _pct(sum(1 for x in xs if x["r"]["stage"] == "Rejected"), n),
            "avg_days_to_interview": round(mean(to_int), 1) if to_int else None,
        })
    sources.sort(key=lambda s: (-(s["offer_rate"] or 0), -(s["interview_rate"] or 0), -s["candidates"]))

    title = None
    if vid:
        v = c.execute("SELECT title FROM vacancies WHERE id=?", (vid,)).fetchone()
        title = v["title"] if v else None
    return {
        "scope": {"vacancy_id": vid or None, "title": title, "days": days or None},
        "totals": {"candidates": n_all, "rejected": rejected, "offers": reached[3], "min_n": MIN_N},
        "funnel": funnel, "timings": timings, "in_stage": in_stage,
        "vacancies": vac_rows, "avg_days_to_first_offer": round(mean(fills), 1) if fills else None,
        "sources": sources,
    }


def _scope(vacancy_id: int, days: int):
    if vacancy_id:
        _m().get_vacancy(vacancy_id)
    if not 0 <= days <= 3650:
        raise HTTPException(400, "Gün sayı 0 ilə 3650 arasında olmalıdır")


@router.get("/api/reports/hiring")
def hiring_report(vacancy_id: int = 0, days: int = 0):
    _scope(vacancy_id, days)
    with db.conn() as c:
        return build(c, vacancy_id, days)


@router.get("/api/reports/hiring.csv")
def hiring_report_csv(vacancy_id: int = 0, days: int = 0):
    _scope(vacancy_id, days)
    with db.conn() as c:
        d = build(c, vacancy_id, days)
    buf = io.StringIO()
    w = csv.writer(buf)
    sc = d["scope"]
    w.writerow(["İşə qəbul hesabatı", sc["title"] or "Bütün vakansiyalar", f"son {sc['days']} gün" if sc["days"] else "bütün dövr"])
    w.writerow([])
    w.writerow(["Konversiya"])
    w.writerow(["Mərhələ", "Çatan namizəd", "Əvvəlki mərhələdən %", "Ümumi müraciətdən %", "Hazırda burada", "Burada rədd edilən"])
    for f in d["funnel"]:
        w.writerow([STAGE_AZ[f["stage"]], f["reached"], f["conv_prev"] if f["conv_prev"] is not None else "", f["conv_total"] if f["conv_total"] is not None else "", f["current"], f["dropped"]])
    w.writerow([])
    w.writerow(["Müraciətdən mərhələyə qədər (gün)"])
    w.writerow(["Mərhələ", "Namizəd sayı", "Orta", "Median"])
    for t in d["timings"]:
        w.writerow([STAGE_AZ[t["stage"]], t["n"], t["avg_days"] if t["avg_days"] is not None else "", t["median_days"] if t["median_days"] is not None else ""])
    w.writerow([])
    w.writerow(["Mərhələdə orta qalma (gün)"])
    w.writerow(["Mərhələ", "Keçid sayı", "Orta", "Median"])
    for t in d["in_stage"]:
        w.writerow([STAGE_AZ[t["stage"]], t["n"], t["avg_days"] if t["avg_days"] is not None else "", t["median_days"] if t["median_days"] is not None else ""])
    w.writerow([])
    w.writerow(["Vakansiyalar"])
    w.writerow(["Vakansiya", "Status", "Namizəd", "Müsahibəyə çatan", "Təklifə çatan", "İlk təklifə qədər (gün)", "Açıqdır (gün)"])
    for v in d["vacancies"]:
        w.writerow([v["title"], v["status"], v["candidates"], v["interviews"], v["offers"], v["days_to_first_offer"] if v["days_to_first_offer"] is not None else "", v["days_open"] if v["days_open"] is not None else ""])
    w.writerow([])
    w.writerow(["Mənbə effektivliyi"])
    w.writerow(["Mənbə", "Namizəd", "Orta bal", "Uyğundur %", "Müsahibəyə %", "Təklifə %", "Rədd %", "Müsahibəyə qədər (gün)", "Qeyd"])
    for s in d["sources"]:
        w.writerow([s["label"], s["candidates"], *(("" if s[k] is None else s[k]) for k in ("avg_score", "shortlist_rate", "interview_rate", "offer_rate", "rejected_rate", "avg_days_to_interview")),
                    f"az nümunə (<{MIN_N})" if s["small"] else ""])
    name = f"hesabat_{vacancy_id}" if vacancy_id else "hesabat_hamisi"
    return StreamingResponse(iter(["﻿" + buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={name}.csv"})
