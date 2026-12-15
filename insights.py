"""Ədalətlilik hesabatı, HR rəyinin (düzəlişlərin) toplanması və meyar təklifləri.

Prinsiplər:
- Sistem cins, yaş, milliyət kimi qorunan məlumatları TOPLAMIR (bu, hüquqi risk yaradardı). Ona görə hesabat
  qorunan qruplar üzrə deyil, onların qanuni proksiləri üzrə (təcrübə ili, mənbə, fayl formatı) və prosesin
  özünün keyfiyyəti üzrə (qiymətləndirmə sabitliyi, HR-ın sistemlə fərqli qərarları) baxır.
- Bu, statistik xəbərdarlıqdır, ayrı-seçkilik hökmü deyil. Kiçik nümunələrdə nəticə göstərilmir.
- Heç nə avtomatik dəyişmir: təkliflər HR təsdiqi ilə tətbiq olunur.
"""
import json
import os
import re
from collections import Counter, defaultdict
from statistics import mean, median

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import db

router = APIRouter()
MIN_GROUP = max(3, int(os.getenv("FAIRNESS_MIN_GROUP", "10")))  # qrup üzrə minimum; aşağı salmaq məxfilik/statistika riskidir
MIN_FEEDBACK = max(1, int(os.getenv("CRITERIA_MIN_FEEDBACK", "3")))  # meyar üzrə minimum HR rəyi
MIN_PAIRS = 5         # CV balı ilə müsahibə balı müqayisəsi üçün minimum cüt
IMPACT_RATIO = 0.8    # "dörddə dörd qaydası"
GAP_POINTS = 10       # orta bal fərqi (100 üzərindən) üçün xəbərdarlıq həddi
ADVANCED = ("Interview", "Offer")


def _m():
    import main

    return main


def _staff(request: Request):
    _m().require_staff(request)


# ================================================================ ədalətlilik hesabatı
def _band(years) -> str:
    try:
        y = float(years)
    except (TypeError, ValueError):
        return "naməlum"
    return "0-2 il" if y < 2 else "2-5 il" if y < 5 else "5-10 il" if y < 10 else "10+ il"


def _kind(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return "PDF" if ext == ".pdf" else "DOCX" if ext == ".docx" else "Şəkil (OCR)"


def _records(c, vid: int | None):
    q = ("SELECT id, vacancy_id, filename, source, stage, total, decision, confidence, name, extracted_json, analysis_json "
         "FROM candidates WHERE status='done' AND analysis_json IS NOT NULL")
    args = []
    if vid:
        q += " AND vacancy_id=?"
        args.append(vid)
    out = []
    for r in c.execute(q, args):
        ex = json.loads(r["extracted_json"]) if r["extracted_json"] else {}
        out.append({"id": r["id"], "total": float(r["total"] or 0), "decision": r["decision"], "stage": r["stage"], "source": "Public forma" if r["source"] == "public" else "HR yükləməsi",
                    "kind": _kind(r["filename"]), "band": _band(ex.get("years_experience")), "name": r["name"] or "", "extracted": r["extracted_json"] or "",
                    "n_fields": sum(1 for k in ("skills", "education", "projects", "work_experience", "languages", "certifications") if ex.get(k))})
    return out


def _hr_outcome(stage: str):
    return "advanced" if stage in ADVANCED else "rejected" if stage == "Rejected" else None


def _group_stats(recs, key):
    g = defaultdict(list)
    for r in recs:
        g[r[key]].append(r)
    rows = []
    for name, items in sorted(g.items()):
        n = len(items)
        hr = [_hr_outcome(i["stage"]) for i in items if _hr_outcome(i["stage"])]
        rows.append({"group": name, "n": n, "mean": round(mean(i["total"] for i in items), 1),
                     "system_rate": round(sum(1 for i in items if i["decision"] == "shortlist") / n, 3),
                     "hr_decided": len(hr), "hr_rate": round(hr.count("advanced") / len(hr), 3) if hr else None, "enough": n >= MIN_GROUP})
    return rows


def fairness(vid: int | None) -> dict:
    with db.conn() as c:
        recs = _records(c, vid)
    n = len(recs)
    out = {"n": n, "scope": "vacancy" if vid else "all", "enough": n >= 30}
    if not n:
        out.update({"histogram": [], "dimensions": [], "flags": [], "blind_integrity": {"checked": 0, "leaks": 0}, "limits": LIMITS})
        return out
    totals = [r["total"] for r in recs]
    hist = [0] * 10
    for t in totals:
        hist[min(int(t // 10), 9)] += 1
    out["overall"] = {"mean": round(mean(totals), 1), "median": round(median(totals), 1), "shortlist_rate": round(sum(1 for r in recs if r["decision"] == "shortlist") / n, 3)}
    out["histogram"] = hist
    dims, flags = [], []
    for title, key in (("Təcrübə (il)", "band"), ("Müraciət mənbəyi", "source"), ("Fayl formatı", "kind")):
        rows = _group_stats(recs, key)
        dims.append({"title": title, "rows": rows})
        ok = [r for r in rows if r["enough"] and r["group"] != "naməlum"]
        if len(ok) >= 2:
            top = max(r["system_rate"] for r in ok)
            for r in ok:
                if top > 0 and r["system_rate"] / top < IMPACT_RATIO:
                    flags.append({"dimension": title, "group": r["group"], "type": "impact", "text": f"\"{r['group']}\" qrupunda sistemin shortlist nisbəti {r['system_rate']*100:.0f}%, ən yüksək qrupda {top*100:.0f}% (nisbət {r['system_rate']/top:.2f} < {IMPACT_RATIO}). Meyarın bu qrupa qeyri-ixtiyari təsir edib-etmədiyini yoxlayın."})
                if abs(r["mean"] - out["overall"]["mean"]) >= GAP_POINTS:
                    flags.append({"dimension": title, "group": r["group"], "type": "gap", "text": f"\"{r['group']}\" qrupunun orta balı {r['mean']}, ümumi orta {out['overall']['mean']}. Fərq həqiqi bacarıq fərqindən, yoxsa CV formatından ola bilər."})
                if r["hr_rate"] is not None and r["hr_decided"] >= MIN_GROUP and abs(r["hr_rate"] - r["system_rate"]) >= 0.25:
                    flags.append({"dimension": title, "group": r["group"], "type": "hr_divergence", "text": f"\"{r['group']}\" qrupunda HR irəli çəkmə nisbəti {r['hr_rate']*100:.0f}%, sistemin tövsiyəsi {r['system_rate']*100:.0f}%. İnsan qərarlarının bu qrupa fərqli yanaşıb-yanaşmadığına baxın."})
    # CV-nin dolğunluğu: az sahəsi olan CV-lər sistematik aşağı bal alırmı
    sparse = [r["total"] for r in recs if r["n_fields"] <= 2]
    full = [r["total"] for r in recs if r["n_fields"] >= 4]
    out["completeness"] = {"sparse_n": len(sparse), "full_n": len(full), "sparse_mean": round(mean(sparse), 1) if sparse else None, "full_mean": round(mean(full), 1) if full else None}
    if len(sparse) >= MIN_GROUP and len(full) >= MIN_GROUP and mean(full) - mean(sparse) >= GAP_POINTS:
        flags.append({"dimension": "CV dolğunluğu", "group": "az bölməli CV", "type": "gap", "text": "Qısa/az bölməli CV-lər sistematik aşağı bal alır. Bu, bacarıq yox, CV yazma vərdişinin təsiri ola bilər."})
    out["dimensions"], out["flags"] = dims, flags
    # kor qiymətləndirmə bütövlüyü: skorinq datasında əlaqə məlumatı/ad qalıbmı
    leaks = 0
    for r in recs:
        ex, name = r["extracted"].lower(), r["name"].strip().lower()
        if re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", ex) or (len(name) > 4 and name in ex):
            leaks += 1
    out["blind_integrity"] = {"checked": n, "leaks": leaks}
    out["limits"] = LIMITS
    return out


LIMITS = [
    "Sistem cins, yaş, milliyət və foto kimi qorunan məlumatları nə CV-dən çıxarır, nə də saxlayır; qiymətləndirmə modeli ad və əlaqə məlumatını görmür. Buna görə qorunan qruplar üzrə birbaşa test mümkün deyil.",
    "Hesabat qanuni proksilər üzrə baxır (təcrübə ili yaşla, fayl formatı və dolğunluq CV yazma vərdişi ilə əlaqəli ola bilər). Fərq tapılması ayrı-seçkilik demək deyil, araşdırma üçün siqnaldır.",
    f"Qrupda {MIN_GROUP}-dən az namizəd varsa nəticə göstərilmir. Ümumi nümunə 30-dan azdırsa hesabat ilkin sayılmalıdır.",
    "Təcrübə üzrə fərq vakansiya təcrübə tələb edirsə qanuni ola bilər. Tələbin işin real ehtiyacından irəli gəldiyini özünüz qiymətləndirin.",
]


# ================================================================ HR rəyi (düzəlişlər)
SCORED_V = {"ok", "too_high", "too_low"}
MUST_V = {"ok", "wrong"}
OVERALL_V = {"ok", "too_strict", "too_lenient"}


class FbItem(BaseModel):
    criterion: str
    verdict: str = ""
    comment: str = ""


class FbIn(BaseModel):
    items: list[FbItem] = []
    overall: str = ""
    missing: str = ""


@router.put("/api/candidates/{cid}/feedback")
def put_feedback(cid: int, b: FbIn, request: Request):
    _staff(request)
    m = _m()
    r, u = m.get_candidate_row(cid), request.state.user
    if not r["analysis_json"]:
        raise HTTPException(400, "Namizəd hələ qiymətləndirilməyib")
    an = json.loads(r["analysis_json"])
    must, scored = {x["name"] for x in an.get("must_have", [])}, {x["name"] for x in an.get("scores", [])}
    rows = []
    for it in b.items[:40]:
        allowed = MUST_V if it.criterion in must else SCORED_V if it.criterion in scored else None
        if allowed is None:
            raise HTTPException(400, f"Naməlum meyar: {it.criterion[:40]}")
        if it.verdict and it.verdict not in allowed:
            raise HTTPException(400, "Yanlış rəy")
        rows.append((it.criterion, it.verdict, it.comment.strip()[:300]))
    if b.overall and b.overall not in OVERALL_V:
        raise HTTPException(400, "Yanlış ümumi rəy")
    rows.append(("*overall*", b.overall, ""))
    rows.append(("*missing*", "missing" if b.missing.strip() else "", b.missing.strip()[:200]))
    with db.conn() as c:
        for crit, verdict, comment in rows:
            if not verdict:
                c.execute("DELETE FROM feedback WHERE candidate_id=? AND user_id=? AND criterion=?", (cid, u["id"], crit))
                continue
            c.execute("INSERT INTO feedback(candidate_id, vacancy_id, user_id, username, criterion, verdict, comment) VALUES(?,?,?,?,?,?,?) "
                      "ON CONFLICT(candidate_id, user_id, criterion) DO UPDATE SET verdict=excluded.verdict, comment=excluded.comment, username=excluded.username, created_at=CURRENT_TIMESTAMP",
                      (cid, r["vacancy_id"], u["id"], u["username"], crit, verdict, comment))
        db.log_event(c, cid, "feedback", "HR sistemin qiymətləndirməsinə rəy verdi", actor=m.actor(request))
    return {"ok": True}


@router.get("/api/candidates/{cid}/feedback")
def get_feedback(cid: int, request: Request):
    _staff(request)
    _m().get_candidate_row(cid)
    with db.conn() as c:
        rows = c.execute("SELECT criterion, verdict, comment FROM feedback WHERE candidate_id=? AND user_id=?", (cid, request.state.user["id"])).fetchall()
    return {"items": {r["criterion"]: {"verdict": r["verdict"], "comment": r["comment"]} for r in rows}}


# ================================================================ meyarların yaxşılaşdırılması
def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = mean(xs), mean(ys)
    sx, sy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
    if sx == 0 or sy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy) ** 0.5


def _norm_missing(t: str) -> str:
    return re.sub(r"\s+", " ", t.strip().lower())


def improvements(vid: int) -> dict:
    with db.conn() as c:
        v = c.execute("SELECT * FROM vacancies WHERE id=?", (vid,)).fetchone()
        if not v:
            raise HTTPException(404, "Vakansiya tapılmadı")
        crit = json.loads(v["criteria_json"])
        fb = c.execute("SELECT candidate_id, criterion, verdict, comment FROM feedback WHERE vacancy_id=?", (vid,)).fetchall()
        cands = c.execute("SELECT id, decision, stage, analysis_json FROM candidates WHERE vacancy_id=? AND status='done' AND analysis_json IS NOT NULL", (vid,)).fetchall()
        cards = c.execute("SELECT s.candidate_id, s.scores_json FROM scorecards s JOIN candidates ca ON ca.id=s.candidate_id WHERE ca.vacancy_id=?", (vid,)).fetchall()
        reasons = [re.search(r"səbəb: (.+)\)$", h["detail"]).group(1)[:150] for h in c.execute(
            "SELECT h.detail FROM history h JOIN candidates ca ON ca.id=h.candidate_id WHERE ca.vacancy_id=? AND h.event='stage' AND h.detail LIKE ? ORDER BY h.id DESC LIMIT 30", (vid, "%(səbəb:%")) if re.search(r"səbəb: (.+)\)$", h["detail"])][:8]
    per = defaultdict(Counter)
    overall, missing = Counter(), Counter()
    fb_candidates = {r["candidate_id"] for r in fb}
    for r in fb:
        if r["criterion"] == "*overall*":
            overall[r["verdict"]] += 1
        elif r["criterion"] == "*missing*":
            missing[_norm_missing(r["comment"])] += 1
        else:
            per[r["criterion"]][r["verdict"]] += 1
    # örtülü düzəlişlər: sistemin tövsiyəsi ilə HR-ın real qərarı
    sys_rej = [x for x in cands if x["decision"] == "reject"]
    sys_sl = [x for x in cands if x["decision"] == "shortlist"]
    fneg = [x for x in sys_rej if _hr_outcome(x["stage"]) == "advanced"]
    fpos = [x for x in sys_sl if _hr_outcome(x["stage"]) == "rejected"]
    implicit = {"system_rejected": len(sys_rej), "hr_advanced_anyway": len(fneg), "system_shortlisted": len(sys_sl), "hr_rejected_anyway": len(fpos), "recent_reasons": reasons}
    # CV balı ilə müsahibə balının uyğunluğu (eyni meyar adları)
    iv = defaultdict(lambda: defaultdict(list))
    for cd in cards:
        for k, val in json.loads(cd["scores_json"]).items():
            iv[cd["candidate_id"]][k].append(val)
    pairs = defaultdict(list)
    for x in cands:
        for s in json.loads(x["analysis_json"]).get("scores", []):
            if s.get("max") and x["id"] in iv and s["name"] in iv[x["id"]]:
                pairs[s["name"]].append((1 + 4 * s["score"] / s["max"], mean(iv[x["id"]][s["name"]])))
    calib = []
    for name, ps in pairs.items():
        if len(ps) >= MIN_PAIRS:
            calib.append({"criterion": name, "n": len(ps), "gap": round(mean(b - a for a, b in ps), 2), "r": (lambda r: round(r, 2) if r is not None else None)(_pearson([a for a, _ in ps], [b for _, b in ps]))})

    sug = []
    names = [x["name"] for x in crit.get("scored", [])] + [x["name"] for x in crit.get("must_have", [])]
    for name in names:
        cnt = per.get(name)
        if not cnt:
            continue
        tot = sum(cnt.values())
        if tot < MIN_FEEDBACK:
            continue
        hi, lo, wr = cnt.get("too_high", 0), cnt.get("too_low", 0), cnt.get("wrong", 0)
        if hi / tot >= 0.6:
            sug.append({"criterion": name, "kind": "tighten", "text": f"\"{name}\": HR {tot} rəydən {hi}-də balı çox yüksək hesab edib. Təsviri dəqiqləşdirin (nə sayılır, nə sayılmır) və ya çəkini azaldın.", "evidence": f"{hi}/{tot} \"çox yüksək\""})
        if lo / tot >= 0.6:
            sug.append({"criterion": name, "kind": "loosen", "text": f"\"{name}\": HR {tot} rəydən {lo}-də balı çox aşağı hesab edib. Təsvirə ekvivalent təcrübə/sinonimləri əlavə edin ki, uyğun namizədlər itməsin.", "evidence": f"{lo}/{tot} \"çox aşağı\""})
        if wr / tot >= 0.5:
            sug.append({"criterion": name, "kind": "must_wrong", "text": f"\"{name}\": mütləq tələb {tot} rəydən {wr}-də səhv qiymətləndirilib. Təsviri konkretləşdirin; çox sərtdirsə ballı meyara çevirməyi düşünün.", "evidence": f"{wr}/{tot} \"səhv\""})
    for text, n in missing.most_common(5):
        if n >= 2 and text:
            sug.append({"criterion": None, "kind": "add", "text": f"HR {n} namizəd üçün çatışmayan meyar qeyd edib: \"{text}\". Yeni ballı meyar kimi əlavə etməyi düşünün.", "evidence": f"{n} dəfə"})
    ov_n = sum(overall.values())
    pass_score = int(crit.get("pass_score", 60))
    if ov_n >= 8 and overall["too_strict"] / ov_n >= 0.3:
        sug.append({"criterion": None, "kind": "pass_score", "text": f"HR rəylərinin {overall['too_strict']}/{ov_n}-i sistemin çox sərt olduğunu deyir. Keçid balını {pass_score} → {max(0, pass_score - 5)} etməyi düşünün.", "evidence": f"{overall['too_strict']}/{ov_n}", "patch": {"op": "pass_score", "value": max(0, pass_score - 5)}})
    elif ov_n >= 8 and overall["too_lenient"] / ov_n >= 0.3:
        sug.append({"criterion": None, "kind": "pass_score", "text": f"HR rəylərinin {overall['too_lenient']}/{ov_n}-i sistemin çox yumşaq olduğunu deyir. Keçid balını {pass_score} → {min(100, pass_score + 5)} etməyi düşünün.", "evidence": f"{overall['too_lenient']}/{ov_n}", "patch": {"op": "pass_score", "value": min(100, pass_score + 5)}})
    if len(sys_rej) >= 8 and len(fneg) / len(sys_rej) >= 0.25:
        sug.append({"criterion": None, "kind": "strict", "text": f"Sistemin rədd tövsiyə etdiyi {len(sys_rej)} namizədin {len(fneg)}-ni HR yenə də müsahibəyə çəkib. Meyarlar uyğun namizədləri itirə bilər: mütləq tələbləri və keçid balını yoxlayın.", "evidence": f"{len(fneg)}/{len(sys_rej)}"})
    if len(sys_sl) >= 8 and len(fpos) / len(sys_sl) >= 0.35:
        sug.append({"criterion": None, "kind": "lenient", "text": f"Sistemin shortlist etdiyi {len(sys_sl)} namizədin {len(fpos)}-ni HR sonra rədd edib. Meyarlar çox boşdur: təsvirləri sərtləşdirin və ya keçid balını artırın.", "evidence": f"{len(fpos)}/{len(sys_sl)}"})
    for cb in calib:
        if abs(cb["gap"]) >= 1.0:
            up = cb["gap"] < 0
            sug.append({"criterion": cb["criterion"], "kind": "calibrate", "text": f"\"{cb['criterion']}\": müsahibədə verilən bal CV balından orta hesabla {abs(cb['gap']):.1f} bal {'aşağıdır' if up else 'yüksəkdir'} ({cb['n']} namizəd, 1-5 şkalasında). " + ("CV-dən bu meyar üzrə bal həddən artıq yüksək verilir: sübut tələbini artırın." if up else "CV-dən bal həddən artıq aşağı verilir: təsviri genişləndirin."), "evidence": f"fərq {cb['gap']}, n={cb['n']}"})
        if cb["r"] is not None and cb["n"] >= 8 and cb["r"] < 0.2:
            sug.append({"criterion": cb["criterion"], "kind": "weak_predictor", "text": f"\"{cb['criterion']}\": CV balı ilə müsahibə balı arasında əlaqə zəifdir (r={cb['r']}, n={cb['n']}). Bu meyarın CV-dən ölçülməsi etibarsız ola bilər: çəkisini azaltmağı düşünün.", "evidence": f"r={cb['r']}"})
    return {"vacancy": v["title"], "pass_score": pass_score, "feedback_candidates": len(fb_candidates), "per_criterion": {k: dict(x) for k, x in per.items()}, "overall": dict(overall),
            "implicit": implicit, "calibration": calib, "suggestions": sug,
            "enough": bool(fb_candidates) or bool(calib) or len(cands) >= 8}


@router.get("/api/fairness")
def fairness_report(request: Request, vacancy_id: int = 0):
    _staff(request)
    return fairness(vacancy_id or None)


@router.get("/api/vacancies/{vid}/improvements")
def improvements_report(vid: int, request: Request):
    _staff(request)
    return improvements(vid)


class ApplyIn(BaseModel):
    op: str
    value: int


@router.post("/api/vacancies/{vid}/improvements/apply")
def apply_suggestion(vid: int, b: ApplyIn, request: Request):
    """Yalnız təhlükəsiz dəyişiklik: keçid balı (±10). Digər təkliflər əllə redaktə tələb edir. Köhnə versiya saxlanılır."""
    _staff(request)
    m = _m()
    if b.op != "pass_score" or not (0 <= b.value <= 100):
        raise HTTPException(400, "Yalnız keçid balı dəyişdirilə bilər")
    v = m.get_vacancy(vid)
    crit = json.loads(v["criteria_json"])
    if abs(b.value - int(crit.get("pass_score", 60))) > 10:
        raise HTTPException(400, "Bir dəfəyə ən çox 10 bal dəyişmək olar")
    crit["pass_score"] = b.value
    m.update_vacancy(vid, m.VacancyIn(title=v["title"], description=v["description"] or "", criteria=crit))
    return {"ok": True, "note": "Yeni keçid balı yeni qiymətləndirmələrə tətbiq olunur. Mövcud namizədlər üçün \"Yenidən qiymətləndir\" basın."}


# ================================================================ qiymətləndirmənin sabitliyi (eyni CV iki dəfə)
@router.post("/api/vacancies/{vid}/stability")
def stability(vid: int, request: Request, n: int = 5):
    """Eyni CV-ni AI ilə təkrar qiymətləndirib ballar təsadüfi dəyişirmi yoxlayır (AI çağırışı sərf edir)."""
    _staff(request)
    m = _m()
    if not m.limiter.hit(f"stability:{request.state.user['id']}", 3, 3600):
        raise HTTPException(429, "Saatda ən çox 3 sabitlik testi")
    v = m.get_vacancy(vid)
    crit = json.loads(v["criteria_json"])
    with db.conn() as c:
        rows = c.execute("SELECT id, total, decision, extracted_json FROM candidates WHERE vacancy_id=? AND status='done' AND extracted_json IS NOT NULL ORDER BY RANDOM() LIMIT ?", (vid, max(1, min(n, 8)))).fetchall()
    if not rows:
        raise HTTPException(400, "Test üçün qiymətləndirilmiş namizəd yoxdur")
    items = []
    for i, r in enumerate(rows, 1):
        try:
            a2 = m.score_cv(json.loads(r["extracted_json"]), crit)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"AI cavab vermədi: {str(e)[:120]}")
        items.append({"n": i, "first": r["total"], "second": a2["total"], "diff": round(abs(a2["total"] - float(r["total"] or 0)), 1), "flip": a2["decision"] != r["decision"]})
    diffs = [x["diff"] for x in items]
    return {"n": len(items), "mean_abs_diff": round(mean(diffs), 1), "max_diff": max(diffs), "decision_flips": sum(1 for x in items if x["flip"]), "items": items,
            "note": "Orta fərq 5 baldan azdırsa AI sabit sayılır. Qərar dəyişən namizədlər keçid balına yaxındır: onları insan baxışı ilə həll edin."}
