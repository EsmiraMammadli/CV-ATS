"""Hibrid skorinq (sinonim lüğəti + model) və səhifə-səhifə PDF oxuma testləri."""
import io
import json
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "hy.db"))
os.environ.setdefault("UPLOAD_DIR", os.path.join(_tmp, "uploads"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import analyzer  # noqa: E402
import parser as cvparser  # noqa: E402
import skills  # noqa: E402

CRIT = {
    "must_have": [{"name": "Python", "description": ""}],
    "scored": [
        {"name": "LLM", "description": "", "weight": 60},
        {"name": "SQL", "description": "", "weight": 40},
    ],
    "pass_score": 60,
}


@pytest.fixture(autouse=True)
def _hybrid_defaults(monkeypatch):
    monkeypatch.delenv("HYBRID_SCORING", raising=False)
    monkeypatch.delenv("HYBRID_DET_WEIGHT", raising=False)


def _fake_llm(must_met=True, llm=50, sql=30, conf="high"):
    return lambda prompt, schema=None: json.dumps({
        "must_have": [{"name": "Python", "met": must_met, "evidence": "e"}],
        "scores": [{"name": "LLM", "score": llm, "reason": "r"}, {"name": "SQL", "score": sql, "reason": "r"}],
        "confidence": conf, "summary": "s",
    })


# ================================================================ sinonim lüğəti
def test_synonyms_resolve_to_same_skill():
    assert skills.find_skills("JS") == skills.find_skills("JavaScript") == ["javascript"]
    assert skills.find_skills("Postgres, psql") == ["postgresql"]
    assert skills.find_skills("Maşın Öyrənməsi və Süni İntellekt") == ["ml", "ai"]
    assert skills.find_skills("scikit learn, sklearn") == ["sklearn"]
    assert skills.find_skills("C#, c++, .NET, ASP.NET Core") == ["csharp", "cpp", "dotnet", "aspnet"]


def test_no_false_positives_on_common_words():
    txt = "Spring 2022 internship, SWIFT payments, Pythonic style, the REST of the team, Shell Azerbaijan, excellent"
    assert skills.find_skills(txt) == []


def test_parent_relation_is_one_way():
    # React bilən JavaScript-i bilir, PostgreSQL bilən SQL-i bilir. Tərsi doğru deyil.
    idx = skills.candidate_index({"skills": ["React", "SQL"]})
    assert skills.match_criterion("JavaScript", "", idx)["coverage"] == 1.0
    assert "React ilə" in skills.match_criterion("JavaScript", "", idx)["text"]
    assert skills.match_criterion("PostgreSQL", "", idx)["coverage"] == 0.0
    idx2 = skills.candidate_index({"skills": ["Postgres"]})
    assert skills.match_criterion("SQL təcrübəsi", "", idx2)["coverage"] == 1.0


def test_name_requires_all_description_requires_half():
    idx = skills.candidate_index({"skills": ["Python", "Docker"]})
    by_name = skills.match_criterion("Python və SQL", "", idx)
    assert by_name["basis"] == "name" and by_name["coverage"] == 0.5 and by_name["missing"] == ["SQL"]
    by_desc = skills.match_criterion("Backend", "Python, SQL, Docker, Redis", idx)
    assert by_desc["basis"] == "description" and by_desc["coverage"] == 1.0  # 4 nümunədən 2-si kifayətdir


def test_criterion_without_known_skill_is_not_checked():
    assert skills.match_criterion("Analitik düşüncə", "Problemləri sistemli həll edir", {}) is None


def test_candidate_index_ignores_contact_fields():
    idx = skills.candidate_index({"name": "Python Ali", "email": "sql@x.az", "phone": "", "skills": ["Excel"]})
    assert list(idx) == ["excel"]


def test_candidate_index_records_where_found():
    idx = skills.candidate_index({"skills": ["Python"], "work_experience": ["Built Python and Docker services"]})
    assert idx["python"] == ["bacarıqlar", "təcrübə"] and idx["docker"] == ["təcrübə"]


# ================================================================ hibrid bal
def test_blend_formula_and_explanation(monkeypatch):
    monkeypatch.setattr(analyzer, "_generate", _fake_llm(llm=50, sql=20))
    r = analyzer.score_cv({"skills": ["Python", "PostgreSQL"]}, CRIT)
    sql = next(s for s in r["scores"] if s["name"] == "SQL")
    # SQL: koddan 40 * 1.0 = 40, modeldən 20. 0.3*40 + 0.7*20 = 26
    assert sql["score"] == 26.0 and sql["det"]["llm_score"] == 20 and sql["det"]["det_score"] == 40.0
    assert "PostgreSQL ilə" in sql["det"]["text"]
    llm = next(s for s in r["scores"] if s["name"] == "LLM")
    # LLM CV-də yoxdur: 0.3*0 + 0.7*50 = 35, model 50 ballı (50/60) ilə kod 0% fərqi 0.83 >= 0.6: ziddiyyət
    assert llm["score"] == 35.0 and llm["det"]["conflict"] is True
    assert r["method"] == "hybrid" and r["total"] == 61.0
    assert r["confidence"] == "medium"  # "high"-dan bir pillə enir
    assert "LLM" in r["decision_reason"]


def test_hybrid_reduces_spread_between_model_runs(monkeypatch):
    ext = {"skills": ["Python", "SQL", "LLM"]}
    totals = []
    for sql_score in (10, 30):  # model eyni CV-ə iki dəfə fərqli bal verdi
        monkeypatch.setattr(analyzer, "_generate", _fake_llm(llm=60, sql=sql_score))
        totals.append(analyzer.score_cv(ext, CRIT)["total"])
    monkeypatch.setenv("HYBRID_SCORING", "0")
    raw = []
    for sql_score in (10, 30):
        monkeypatch.setattr(analyzer, "_generate", _fake_llm(llm=60, sql=sql_score))
        raw.append(analyzer.score_cv(ext, CRIT)["total"])
    assert abs(totals[1] - totals[0]) == pytest.approx(14.0) and abs(raw[1] - raw[0]) == 20


def test_must_have_conflict_forces_human_review(monkeypatch):
    # Model "Python var" deyir, amma CV-də Python yoxdur: avtomatik shortlist olmaz
    monkeypatch.setattr(analyzer, "_generate", _fake_llm(must_met=True, llm=60, sql=40))
    r = analyzer.score_cv({"skills": ["Excel"]}, CRIT)
    assert r["must_have"][0]["met"] is True and r["must_have"][0]["det"]["conflict"] is True
    assert r["confidence"] == "low" and r["decision"] == "review"
    assert "Sinonim yoxlaması" in r["decision_reason"] and "Python" in r["decision_reason"]


def test_must_have_never_overridden_by_code(monkeypatch):
    # Kod Python-u tapır, model "ödənmir" deyir: model qərarı qalır, amma ziddiyyət işarələnir (rədd yox, baxış)
    monkeypatch.setattr(analyzer, "_generate", _fake_llm(must_met=False, llm=10, sql=5))
    r = analyzer.score_cv({"skills": ["Python"]}, CRIT)
    assert r["must_have"][0]["met"] is False and r["must_have"][0]["det"]["conflict"] is True
    assert r["decision"] == "review"


def test_criteria_without_known_skills_use_model_score(monkeypatch):
    crit = {"must_have": [], "scored": [{"name": "Analitik düşüncə", "description": "", "weight": 100}], "pass_score": 60}
    monkeypatch.setattr(analyzer, "_generate", lambda p, schema=None: json.dumps(
        {"must_have": [], "scores": [{"name": "Analitik düşüncə", "score": 77, "reason": "r"}], "confidence": "high", "summary": "s"}))
    r = analyzer.score_cv({"skills": ["Python"]}, crit)
    assert r["scores"][0]["score"] == 77 and "det" not in r["scores"][0]


def test_switch_off_returns_model_only(monkeypatch):
    monkeypatch.setenv("HYBRID_SCORING", "0")
    monkeypatch.setattr(analyzer, "_generate", _fake_llm(llm=50, sql=30))
    r = analyzer.score_cv({"skills": ["Python"]}, CRIT)
    assert r["total"] == 80 and r["method"] == "llm" and r["hybrid"] is None
    assert all("det" not in s for s in r["scores"])


def test_det_weight_zero_keeps_model_score_but_still_explains(monkeypatch):
    monkeypatch.setenv("HYBRID_DET_WEIGHT", "0")
    monkeypatch.setattr(analyzer, "_generate", _fake_llm(llm=50, sql=30))
    r = analyzer.score_cv({"skills": ["Python", "SQL", "LLM"]}, CRIT)
    assert r["total"] == 80 and r["scores"][0]["det"]["text"]


def test_bad_weight_env_falls_back(monkeypatch):
    monkeypatch.setenv("HYBRID_DET_WEIGHT", "abc")
    assert analyzer.det_weight() == 0.3
    monkeypatch.setenv("HYBRID_DET_WEIGHT", "7")
    assert analyzer.det_weight() == 1.0


def test_incomplete_answer_is_not_reported_as_conflict(monkeypatch):
    # Model meyar adlarını dəyişir: səbəb "natamam cavab"dır, "sinonim ziddiyyəti" yox
    monkeypatch.setattr(analyzer, "_generate", lambda p, schema=None:
                        '{"must_have":[{"name":"py","met":true,"evidence":"x"}],"scores":[],"confidence":"high","summary":"s"}')
    r = analyzer.score_cv({"skills": ["Python"]}, CRIT)
    assert r["confidence"] == "low" and r["decision"] == "review"
    assert "Sinonim yoxlaması" not in r["decision_reason"]


# ================================================================ PDF oxuma
def make_pdf(pages: list[str]) -> bytes:
    """Mətn səhifələri ("" = mətn qatı olmayan, skan kimi boş səhifə) olan sınaq PDF-i."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = PdfWriter()
    for txt in pages:
        page = w.add_blank_page(width=612, height=792)
        if not txt:
            continue
        font = w._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica")}))
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 72 720 Td ({txt}) Tj ET".encode())
        page[NameObject("/Contents")] = w._add_object(stream)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _pages_in(pdf_bytes: bytes) -> int:
    from pypdf import PdfReader
    return len(PdfReader(io.BytesIO(pdf_bytes)).pages)


T1 = "Page one: Python developer with five years of experience in backend systems"
T3 = "Page three: Led a team of four engineers and shipped a hiring analytics product"


def test_text_pdf_needs_no_ocr(monkeypatch):
    monkeypatch.setattr(cvparser, "_azure_ocr", lambda d: pytest.fail("OCR çağırılmamalı idi"))
    text, info = cvparser.extract_text_ex("cv.pdf", make_pdf([T1, T3]))
    assert "Python developer" in text and "Led a team" in text
    assert info["pages"] == 2 and info["ocr_pages"] == [] and info["truncated"] is False


def test_mixed_pdf_ocrs_only_the_scanned_page(monkeypatch):
    sent = []

    def fake_ocr(data):
        sent.append(_pages_in(data))
        return "OCR-TEXT-OF-PAGE-TWO: certificates and languages listed here in detail"

    monkeypatch.setattr(cvparser, "_azure_ocr", fake_ocr)
    text, info = cvparser.extract_text_ex("cv.pdf", make_pdf([T1, "", T3]))
    assert sent == [1]                       # yalnız boş səhifə, tək səhifəlik PDF kimi göndərildi
    assert info["ocr_pages"] == [2] and info["ocr_failed_pages"] == []
    assert text.index("Python developer") < text.index("OCR-TEXT-OF-PAGE-TWO") < text.index("Led a team")  # sıra qorunur
    assert cvparser.extract_text("cv.pdf", make_pdf([T1, "", T3])).startswith("Page one")


def test_fully_scanned_pdf_ocrs_every_page(monkeypatch):
    calls = []
    monkeypatch.setattr(cvparser, "_azure_ocr", lambda d: calls.append(1) or f"scan text number {len(calls)} with enough characters to count")
    text, info = cvparser.extract_text_ex("scan.pdf", make_pdf(["", "", ""]))
    assert len(calls) == 3 and info["ocr_pages"] == [1, 2, 3]
    assert "number 1" in text and "number 3" in text


def test_long_pdf_is_read_past_old_15_page_limit_and_truncation_is_reported(monkeypatch):
    monkeypatch.setattr(cvparser, "_azure_ocr", lambda d: pytest.fail("OCR lazım deyil"))
    pages = [f"Page {i} of the portfolio: long document with plenty of readable text on it" for i in range(1, 21)]
    text, info = cvparser.extract_text_ex("long.pdf", make_pdf(pages))
    assert "Page 20 of the portfolio" in text and info["read_pages"] == 20 and info["truncated"] is False
    monkeypatch.setattr(cvparser, "MAX_PDF_PAGES", 5)
    text, info = cvparser.extract_text_ex("long.pdf", make_pdf(pages))
    assert "Page 5 of" in text and "Page 6 of" not in text
    assert info["truncated"] is True and info["pages"] == 20 and info["read_pages"] == 5


def test_ocr_page_cap_reports_skipped_pages(monkeypatch):
    monkeypatch.setattr(cvparser, "MAX_OCR_PAGES", 2)
    monkeypatch.setattr(cvparser, "_azure_ocr", lambda d: "scanned page text with enough characters to be counted here")
    text, info = cvparser.extract_text_ex("scan.pdf", make_pdf(["", "", "", ""]))
    assert info["ocr_pages"] == [1, 2] and info["ocr_skipped_pages"] == [3, 4]


def test_ocr_failure_raises_when_nothing_readable(monkeypatch):
    def boom(data):
        raise KeyError("AZURE_DI_ENDPOINT")

    monkeypatch.setattr(cvparser, "_azure_ocr", boom)
    with pytest.raises(KeyError):
        cvparser.extract_text_ex("scan.pdf", make_pdf(["", "", ""]))


def test_ocr_failure_on_one_page_keeps_the_rest(monkeypatch):
    def boom(data):
        raise RuntimeError("timeout")

    monkeypatch.setattr(cvparser, "_azure_ocr", boom)
    text, info = cvparser.extract_text_ex("cv.pdf", make_pdf([T1, "", T3]))
    assert "Python developer" in text and "Led a team" in text
    assert info["ocr_failed_pages"] == [2] and info["ocr_pages"] == []


def test_ocr_stops_after_consecutive_failures(monkeypatch):
    calls = []

    def boom(data):
        calls.append(1)
        raise RuntimeError("down")

    monkeypatch.setattr(cvparser, "_azure_ocr", boom)
    pages = [T1, T3] + [""] * 8
    text, info = cvparser.extract_text_ex("cv.pdf", make_pdf(pages))
    assert len(calls) == 3 and len(info["ocr_failed_pages"]) == 8  # 3 cəhd, qalanı cəhd edilmədən "uğursuz" sayılır
    assert "Python developer" in text


def test_unsupported_extension_is_rejected():
    with pytest.raises(ValueError):
        cvparser.extract_text_ex("cv.txt", b"hello")


# ================================================================ real yükləmə axını
def test_upload_flags_truncated_pdf(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    import main

    monkeypatch.setattr(main, "extract_cv", lambda t: (
        {"name": "Pdf Test", "email": "pdf@example.com", "phone": ""},
        {"skills": ["Python"], "years_experience": 1, "education": [], "projects": [],
         "work_experience": [], "languages": [], "certifications": []}))
    monkeypatch.setattr(main, "score_cv", lambda ex, cr: {
        "must_have": [], "scores": [], "summary": "s", "confidence": "high",
        "total": 50.0, "decision": "review", "decision_reason": "ok"})
    monkeypatch.setattr(main, "find_quotes", lambda text, analysis, name="": {})
    monkeypatch.setattr(cvparser, "MAX_PDF_PAGES", 2)

    client = TestClient(main.app)
    vid = client.post("/api/vacancies", json={"title": "PDF test", "description": "d", "criteria": CRIT}).json()["id"]
    pages = [f"Page {i}: backend developer with Python and SQL experience on production systems" for i in range(1, 5)]
    res = client.post(f"/api/vacancies/{vid}/candidates", data={"crossborder": "1"},
                      files=[("files", ("long.pdf", make_pdf(pages), "application/pdf"))]).json()
    assert res[0]["status"] == "queued"
    t0 = time.time()
    while time.time() - t0 < 10 and client.get(f"/api/vacancies/{vid}/progress").json()["pending"]:
        time.sleep(0.1)
    cid = client.get(f"/api/vacancies/{vid}/candidates").json()[0]["id"]
    flags = client.get(f"/api/candidates/{cid}").json()["analysis"]["flags"]
    assert "pdf_truncated" in flags and "ocr_partial" not in flags
