"""Hesabatlar, namizəd müqayisəsi və vakansiyalar arası təkrar müraciət aşkarlanması."""
import io
import json
import os
import sys
import tempfile
import time

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "test.db"))
os.environ.setdefault("UPLOAD_DIR", os.path.join(_tmp, "uploads"))
os.environ.setdefault("APP_PASSWORD", "")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from docx import Document  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import identity  # noqa: E402

CRIT = {
    "must_have": [{"name": "Python", "description": ""}],
    "scored": [{"name": "LLM", "description": "", "weight": 60}, {"name": "SQL", "description": "", "weight": 40}],
    "pass_score": 60,
}


# ---------------------------------------------------------------- normallaşdırma
def test_norm_email():
    assert identity.norm_email(" Ali.Mammadov+job@Gmail.com ") == "alimammadov@gmail.com"
    assert identity.norm_email("a.b@firma.az") == "a.b@firma.az"      # gmail olmayan ünvanda nöqtə saxlanır
    assert identity.norm_email("not-an-email") is None
    assert identity.norm_email(None) is None


def test_norm_phone_formats_match():
    forms = ["+994 50 123 45 67", "050 123 45 67", "(050) 123-45-67", "994501234567", "501234567"]
    assert {identity.norm_phone(x) for x in forms} == {"501234567"}
    assert identity.norm_phone("123") is None


def test_norm_name_order_patronymic_and_single_word():
    assert identity.norm_name("Əli Məmmədov") == identity.norm_name("MƏMMƏDOV ƏLİ")
    assert identity.norm_name("Əli Rəşad oğlu Məmmədov") == identity.norm_name("Əli Məmmədov")
    assert identity.norm_name("Əli") is None


# ---------------------------------------------------------------- ortaq hazırlıq
@pytest.fixture()
def env(monkeypatch, tmp_path):
    import db

    import main

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "r.db"))
    db.init()
    main.limiter.clear()
    people = {}   # CV mətnindəki açar söz -> (ad, email, telefon)

    def fake_extract(text):
        for key, (name, email, phone) in people.items():
            if key in text:
                return {"name": name, "email": email, "phone": phone}, {
                    "skills": ["Python", "SQL"], "years_experience": 3, "education": [], "projects": [],
                    "work_experience": [], "languages": [], "certifications": []}
        raise AssertionError("CV mətni tanınmadı")

    monkeypatch.setattr(main, "extract_cv", fake_extract)
    monkeypatch.setattr(main, "score_cv", lambda extracted, criteria: {
        "must_have": [{"name": "Python", "met": True, "evidence": "x"}],
        "scores": [{"name": "LLM", "score": 50, "max": 60, "reason": "r"}, {"name": "SQL", "score": 30, "max": 40, "reason": "r"}],
        "summary": "s", "confidence": "high", "total": 80.0, "decision": "shortlist", "decision_reason": "ok"})
    monkeypatch.setattr(main, "find_quotes", lambda text, analysis, name="": {})
    c = TestClient(main.app)
    c.main, c.people = main, people
    return c


def _docx(text) -> bytes:
    d = Document()
    d.add_paragraph(text + " " + "x" * 200)
    b = io.BytesIO()
    d.save(b)
    return b.getvalue()


def _vacancy(c, title="AI Engineer"):
    return c.post("/api/vacancies", json={"title": title, "description": "d", "criteria": CRIT}).json()["id"]


def _wait(c, vid, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if c.get(f"/api/vacancies/{vid}/progress").json()["pending"] == 0:
            return
        time.sleep(0.05)
    raise AssertionError("emal bitmədi")


def _upload(c, vid, key, fname=None):
    """CV mətnində `key` olan fayl yükləyir (extract_cv saxtası açara görə şəxs qaytarır)."""
    r = c.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": "1"},
               files=[("files", (fname or f"{key}.docx", _docx(key), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    _wait(c, vid)
    return r.json()[0]["id"]


# ---------------------------------------------------------------- təkrar müraciət
def test_same_person_other_vacancy_by_email_and_phone(env):
    env.people["alpha"] = ("Əli Məmmədov", "Ali.Mammadov@gmail.com", "+994 50 123 45 67")
    env.people["beta"] = ("A. Mammadov", "alimammadov+job@gmail.com", "050 999 99 99")   # eyni email (gmail qaydası)
    env.people["gamma"] = ("Ali M.", "other@example.com", "(050) 123-45-67")             # eyni telefon, başqa format
    v1, v2 = _vacancy(env, "AI"), _vacancy(env, "Data")
    a = _upload(env, v1, "alpha")
    b = _upload(env, v2, "beta")
    g = _upload(env, v2, "gamma")

    d = env.get(f"/api/candidates/{b}/duplicates").json()["items"]
    assert [(x["id"], x["level"], x["reasons"], x["same_vacancy"]) for x in d if x["id"] == a] == [(a, "same", ["email"], False)]
    d = env.get(f"/api/candidates/{g}/duplicates").json()["items"]
    assert next(x for x in d if x["id"] == a)["reasons"] == ["phone"]
    assert next(x for x in d if x["id"] == a)["vacancy_title"] == "AI"

    # tarixçədə qeyd var, əsas namizəd kartı hələ də düzgün işləyir
    hist = env.get(f"/api/candidates/{b}").json()["history"]
    assert any(h["event"] == "duplicate" and "AI" in h["detail"] for h in hist)

    summary = env.get(f"/api/vacancies/{v2}/duplicates").json()
    assert summary[str(b)]["level"] == "same" and summary[str(b)]["vacancies"] == ["AI"]
    assert str(a) not in env.get(f"/api/vacancies/{v2}/duplicates").json()   # a başqa vakansiyadadır


def test_same_vacancy_different_file_is_caught(env):
    env.people["alpha"] = ("Əli Məmmədov", "ali@example.com", "")
    env.people["alpha2"] = ("Əli Məmmədov", "ali@example.com", "")
    v = _vacancy(env)
    a = _upload(env, v, "alpha")
    b = _upload(env, v, "alpha2")          # fayl fərqlidir, SHA-256 tutmaz; email tutur
    d = env.get(f"/api/candidates/{b}/duplicates").json()["items"]
    assert d and d[0]["id"] == a and d[0]["same_vacancy"] is True


def test_name_only_is_possible_not_same_and_not_in_history(env):
    env.people["alpha"] = ("Əli Məmmədov", "ali@example.com", "")
    env.people["beta"] = ("Məmmədov Əli", "baska@example.com", "")
    v1, v2 = _vacancy(env, "A"), _vacancy(env, "B")
    a = _upload(env, v1, "alpha")
    b = _upload(env, v2, "beta")
    d = env.get(f"/api/candidates/{b}/duplicates").json()["items"]
    assert [(x["id"], x["level"], x["reasons"]) for x in d] == [(a, "possible", ["name"])]
    assert not any(h["event"] == "duplicate" for h in env.get(f"/api/candidates/{b}").json()["history"])


def test_different_people_not_flagged(env):
    env.people["alpha"] = ("Əli Məmmədov", "ali@example.com", "050 111 11 11")
    env.people["beta"] = ("Leyla Həsənova", "leyla@example.com", "050 222 22 22")
    v1, v2 = _vacancy(env, "A"), _vacancy(env, "B")
    _upload(env, v1, "alpha")
    b = _upload(env, v2, "beta")
    assert env.get(f"/api/candidates/{b}/duplicates").json()["items"] == []
    assert env.get(f"/api/vacancies/{v2}/duplicates").json() == {}


def test_public_apply_never_reveals_duplicate(env):
    env.people["alpha"] = ("Əli Məmmədov", "ali@example.com", "")
    v1, v2 = _vacancy(env, "A"), _vacancy(env, "B")
    _upload(env, v1, "alpha")
    tok = env.post(f"/api/vacancies/{v2}/public", json={"enabled": True}).json()["token"]
    r = env.post(f"/api/public/apply/{tok}", data={"consent": "1"}, files={"file": ("cv.docx", _docx("alpha"), "application/octet-stream")})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["manual_review"] is True


def test_backfill_fills_old_rows(env):
    import db

    v = _vacancy(env)
    with db.conn() as c:
        c.execute("INSERT INTO candidates(vacancy_id, filename, name, email, phone) VALUES(?,?,?,?,?)",
                  (v, "old.pdf", "Əli Məmmədov", "ALI@Example.com", "050 123 45 67"))
    db.init()
    with db.conn() as c:
        r = c.execute("SELECT email_norm, phone_norm, name_norm FROM candidates WHERE filename='old.pdf'").fetchone()
    assert (r["email_norm"], r["phone_norm"], r["name_norm"]) == ("ali@example.com", "501234567", identity.norm_name("Əli Məmmədov"))


# ---------------------------------------------------------------- hesabatlar
def _seed(vid, name, source, created, stage, moves=(), status="done", decision="shortlist", total=80):
    """Namizəd + tarixçə: moves = [(vaxt, 'Köhnə → Yeni'), ...]. created/vaxtlar UTC mətn."""
    import db

    with db.conn() as c:
        cid = c.execute("INSERT INTO candidates(vacancy_id, filename, name, source, stage, status, decision, total, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (vid, f"{name}.pdf", name, source, stage, status, decision, total, created)).lastrowid
        for ts, detail in moves:
            c.execute("INSERT INTO history(candidate_id, event, detail, created_at) VALUES(?,?,?,?)", (cid, "stage", detail, ts))
    return cid


def test_report_funnel_timings_sources(env):
    v = _vacancy(env, "Report")
    import db

    with db.conn() as c:
        c.execute("UPDATE vacancies SET created_at='2026-01-01 00:00:00' WHERE id=?", (v,))
    # A: public, Offer'ə qədər getdi (shortlist 1 gün, müsahibə 3 gün, təklif 10 gün)
    _seed(v, "A", "public", "2026-01-02 00:00:00", "Offer", [
        ("2026-01-03 00:00:00", "New → Shortlisted"), ("2026-01-05 00:00:00", "Shortlisted → Interview"),
        ("2026-01-12 00:00:00", "Interview → Offer (səbəb: ok)")])
    # B: hr, müsahibədə dayanıb
    _seed(v, "B", "hr", "2026-01-02 00:00:00", "Interview", [
        ("2026-01-04 00:00:00", "New → Shortlisted"), ("2026-01-06 00:00:00", "Shortlisted → Interview")])
    # C: hr, Shortlisted-dən rədd (iz: Shortlisted → Rejected)
    _seed(v, "C", "hr", "2026-01-02 00:00:00", "Rejected", [
        ("2026-01-03 00:00:00", "New → Shortlisted"), ("2026-01-04 00:00:00", "Shortlisted → Rejected (səbəb: x)")], decision="review", total=55)
    # D: hr, birbaşa Yeni-dən rədd
    _seed(v, "D", "hr", "2026-01-02 00:00:00", "Rejected", [("2026-01-02 12:00:00", "New → Rejected")], decision="reject", total=20)
    # E: hr, heç nə olmayıb
    _seed(v, "E", "hr", "2026-01-02 00:00:00", "New", decision="review", total=50)

    d = env.get(f"/api/reports/hiring?vacancy_id={v}").json()
    f = {x["stage"]: x for x in d["funnel"]}
    assert [f[s]["reached"] for s in ("New", "Shortlisted", "Interview", "Offer")] == [5, 3, 2, 1]
    assert f["Shortlisted"]["conv_prev"] == 60.0 and f["Interview"]["conv_prev"] == 66.7 and f["Offer"]["conv_prev"] == 50.0
    assert f["Offer"]["conv_total"] == 20.0
    assert (f["New"]["dropped"], f["Shortlisted"]["dropped"]) == (1, 1)           # D Yeni-də, C Shortlisted-də rədd
    assert (f["New"]["current"], f["Interview"]["current"], f["Offer"]["current"]) == (1, 1, 1)
    assert d["totals"] == {"candidates": 5, "rejected": 2, "offers": 1, "min_n": 5}

    t = {x["stage"]: x for x in d["timings"]}
    assert t["Shortlisted"]["n"] == 3 and t["Shortlisted"]["avg_days"] == 1.3       # (1+2+1)/3
    assert t["Interview"]["n"] == 2 and t["Interview"]["avg_days"] == 3.5           # (3+4)/2
    assert t["Offer"]["n"] == 1 and t["Offer"]["avg_days"] == 10.0

    st = {x["stage"]: x for x in d["in_stage"]}
    assert st["Interview"]["n"] == 1 and st["Interview"]["avg_days"] == 7.0          # yalnız A keçib (B hələ orada)

    vr = d["vacancies"][0]
    assert vr["days_to_first_offer"] == 11.0 and vr["offers"] == 1 and vr["interviews"] == 2
    assert d["avg_days_to_first_offer"] == 11.0

    s = {x["source"]: x for x in d["sources"]}
    assert s["public"]["candidates"] == 1 and s["public"]["offer_rate"] == 100.0 and s["public"]["small"] is True
    assert s["hr"]["candidates"] == 4 and s["hr"]["interview_rate"] == 25.0 and s["hr"]["offer_rate"] == 0.0
    assert d["sources"][0]["source"] == "public"                                    # ən effektiv mənbə birinci


def test_report_auto_shortlist_event_and_days_filter(env):
    import db

    v = _vacancy(env, "Auto")
    cid = _seed(v, "Z", "hr", "2026-01-02 00:00:00", "Shortlisted")
    with db.conn() as c:
        c.execute("INSERT INTO history(candidate_id, event, detail, created_at) VALUES(?,?,?,?)",
                  (cid, "analyzed", "Bal 80, qərar: Uyğundur (avtomatik Shortlisted)", "2026-01-02 00:05:00"))
    d = env.get(f"/api/reports/hiring?vacancy_id={v}").json()
    assert d["funnel"][1]["reached"] == 1 and d["timings"][0]["n"] == 1
    assert env.get(f"/api/reports/hiring?vacancy_id={v}&days=30").json()["totals"]["candidates"] == 0   # 2026-01 çoxdan keçib


def test_report_all_scope_validation_and_csv(env):
    v1, v2 = _vacancy(env, "A"), _vacancy(env, "B")
    _seed(v1, "A1", "hr", "2026-01-02 00:00:00", "New")
    _seed(v2, "B1", "public", "2026-01-02 00:00:00", "New")
    d = env.get("/api/reports/hiring").json()
    assert d["scope"]["vacancy_id"] is None and d["totals"]["candidates"] == 2 and len(d["vacancies"]) == 2
    assert env.get("/api/reports/hiring?vacancy_id=9999").status_code == 404
    assert env.get("/api/reports/hiring?days=-1").status_code == 400
    r = env.get(f"/api/reports/hiring.csv?vacancy_id={v1}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.text.startswith("﻿İşə qəbul hesabatı") and "Mənbə effektivliyi" in r.text and "A1" not in r.text  # ad yoxdur
    empty = env.get(f"/api/reports/hiring?vacancy_id={_vacancy(env, 'Empty')}").json()
    assert empty["totals"]["candidates"] == 0 and empty["sources"] == [] and empty["funnel"][1]["conv_prev"] is None


# ---------------------------------------------------------------- müqayisə
def test_compare_returns_side_by_side_data_and_validates(env):
    env.people["alpha"] = ("Əli Məmmədov", "ali@example.com", "")
    env.people["beta"] = ("Leyla Həsənova", "leyla@example.com", "")
    env.people["gamma"] = ("Rəşad Quliyev", "r@example.com", "")
    v1, v2 = _vacancy(env, "A"), _vacancy(env, "B")
    a, b = _upload(env, v1, "alpha"), _upload(env, v1, "beta")
    g = _upload(env, v2, "gamma")
    env.put(f"/api/candidates/{a}/scorecard", json={"scores": {"Python": 5, "LLM": 4}, "recommendation": "yes"})
    env.post(f"/api/candidates/{a}/notes", json={"text": "zəng etdim"})

    r = env.get(f"/api/compare?ids={a},{b}")
    assert r.status_code == 200
    d = r.json()
    assert d["vacancy"]["id"] == v1 and [x["id"] for x in d["candidates"]] == [a, b]
    ca, cb = d["candidates"]
    assert ca["analysis"]["total"] == 80.0 and ca["extracted"]["skills"] == ["Python", "SQL"]
    assert ca["scorecard"]["summary"]["overall"] == 4.5 and ca["scorecard"]["summary"]["recs"] == {"yes": 1}
    assert cb["scorecard"] is None and ca["notes_count"] == 1 and cb["notes_count"] == 0
    assert ca["duplicates"] == 0

    assert env.get(f"/api/compare?ids={a}").status_code == 400                       # tək namizəd
    assert env.get(f"/api/compare?ids={a},{g}").status_code == 400                   # fərqli vakansiya
    assert env.get(f"/api/compare?ids={a},99999").status_code == 404
    assert env.get("/api/compare?ids=a,b").status_code == 400


def test_compare_limit_four(env):
    v = _vacancy(env)
    ids = [_seed(v, f"N{i}", "hr", "2026-01-02 00:00:00", "New") for i in range(5)]
    assert env.get("/api/compare?ids=" + ",".join(map(str, ids))).status_code == 400
    assert env.get("/api/compare?ids=" + ",".join(map(str, ids[:4]))).status_code == 200


def test_compare_viewer_sees_scorecards_only_after_own_and_no_duplicates(env):
    import db

    main = env.main
    monkey_admin = main.ADMIN_PASSWORD
    main.ADMIN_PASSWORD = "adminpass1"
    try:
        main.bootstrap_admin()
        env.cookies.clear()
        assert env.post("/api/login", json={"username": "admin", "password": "adminpass1"}).status_code == 200
        v = _vacancy(env)
        a = _seed(v, "A", "hr", "2026-01-02 00:00:00", "New")
        b = _seed(v, "B", "hr", "2026-01-02 00:00:00", "New")
        env.put(f"/api/candidates/{a}/scorecard", json={"scores": {"Python": 5}, "recommendation": "strong_yes"})
        import auth

        with db.conn() as c:   # hesabı birbaşa yaradırıq: dəvət/email axını bu testin mövzusu deyil
            c.execute("INSERT INTO users(username, display_name, password_hash, role, email) VALUES(?,?,?,?,?)",
                      ("hmanager", "hmanager", auth.hash_password("hm-own-pass-1"), "viewer", "hm@example.com"))
        c2 = TestClient(main.app)
        assert c2.post("/api/login", json={"username": "hmanager", "password": "hm-own-pass-1"}).status_code == 200

        d = c2.get(f"/api/compare?ids={a},{b}").json()
        ca = d["candidates"][0]
        assert ca["scorecard"] == {"summary": None, "hidden_others": True}          # özü qiymət verməyib: başqalarınınkı gizlidir
        assert ca["duplicates"] is None                                              # təkrar məlumatı yalnız admin/HR
        assert c2.get(f"/api/candidates/{a}/duplicates").status_code == 403
        assert c2.get(f"/api/vacancies/{v}/duplicates").status_code == 403

        c2.put(f"/api/candidates/{a}/scorecard", json={"scores": {"Python": 3}, "recommendation": "no"})
        ca = c2.get(f"/api/compare?ids={a},{b}").json()["candidates"][0]
        assert ca["scorecard"]["summary"]["count"] == 2                              # öz qiymətindən sonra hamısı görünür
        assert c2.get("/api/reports/hiring").status_code == 200                      # hesabat ümumi saylardır: baxış rolu görə bilər
    finally:
        main.ADMIN_PASSWORD = monkey_admin
