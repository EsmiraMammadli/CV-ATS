import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "h.db"))
os.environ.setdefault("UPLOAD_DIR", os.path.join(_tmp, "uploads"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import analyzer  # noqa: E402

CRIT = {
    "must_have": [{"name": "Python", "description": ""}],
    "scored": [{"name": "LLM", "description": "", "weight": 60}, {"name": "SQL", "description": "", "weight": 40}],
    "pass_score": 60,
}


def test_low_confidence_never_auto_rejects():
    d, _ = analyzer.decide(CRIT, False, 10, "low")
    assert d == "review"
    d, _ = analyzer.decide(CRIT, False, 10, "high")
    assert d == "reject"


def test_renamed_criteria_retry_then_low_confidence(monkeypatch):
    calls = []

    def fake(prompt, schema=None):
        calls.append(1)  # model hər dəfə meyar adını dəyişir
        return '{"must_have":[{"name":"py","met":true,"evidence":"x"}],"scores":[{"name":"a","score":50,"reason":"r"}],"confidence":"high","summary":"s"}'

    monkeypatch.setattr(analyzer, "_generate", fake)
    r = analyzer.score_cv({"skills": ["Python"]}, CRIT)
    assert len(calls) == 2            # bir dəfə təkrar soruşuldu
    assert r["confidence"] == "low"   # səssiz 0 yox, insan yoxlaması
    assert r["decision"] == "review"


def test_complete_answer_no_retry(monkeypatch):
    monkeypatch.setenv("HYBRID_SCORING", "0")  # yalnız-model rejimi: balı model verir
    calls = []

    def fake(prompt, schema=None):
        calls.append(1)
        return ('{"must_have":[{"name":"Python","met":true,"evidence":"x"}],'
                '"scores":[{"name":"LLM","score":50,"reason":"r"},{"name":"SQL","score":30,"reason":"r"}],'
                '"confidence":"high","summary":"s"}')

    monkeypatch.setattr(analyzer, "_generate", fake)
    r = analyzer.score_cv({}, CRIT)
    assert len(calls) == 1 and r["total"] == 80 and r["decision"] == "shortlist"


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import main
    return TestClient(main.app)


def test_cross_site_post_blocked(client):
    r = client.post("/api/login", json={"username": "x", "password": "y"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_same_origin_post_allowed(client):
    r = client.post("/api/login", json={"username": "x", "password": "y"}, headers={"Origin": "http://testserver"})
    assert r.status_code != 403


def test_forged_forwarded_host_does_not_bypass_csrf(client, monkeypatch):
    import main
    monkeypatch.setattr(main, "TRUST_PROXY", False)
    r = client.post("/api/login", json={"username": "x", "password": "y"},
                    headers={"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"})
    assert r.status_code == 403
    monkeypatch.setattr(main, "TRUST_PROXY", True)   # yalnız Caddy arxasında (Caddy başlığı özü yazır)
    r = client.post("/api/login", json={"username": "x", "password": "y"},
                    headers={"Origin": "https://ats.example", "X-Forwarded-Host": "ats.example"})
    assert r.status_code != 403


def test_docx_zip_bomb_is_rejected_before_parsing():
    import io
    import zipfile
    import docx
    import parser
    d = docx.Document(); d.add_paragraph("ok"); b = io.BytesIO(); d.save(b)
    assert "ok" in parser._docx_text(b.getvalue())
    src = zipfile.ZipFile(io.BytesIO(b.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i in src.infolist():
            data = src.read(i.filename)
            if i.filename == "word/document.xml":
                data = data.replace(b"<w:body>", b"<w:body>" + b" " * (80 * 1024 * 1024))
            z.writestr(i.filename, data)
    with pytest.raises(ValueError):
        parser._docx_text(out.getvalue())
    assert parser.extract_text_local("x.docx", out.getvalue()) == ""


def test_security_headers(client):
    h = client.get("/api/auth-status").headers
    assert "frame-ancestors" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"


def test_refuses_open_system_in_production(monkeypatch):
    import main
    import db
    monkeypatch.setattr(main, "COOKIE_SECURE", True)
    monkeypatch.setattr(main, "ADMIN_PASSWORD", "")
    with db.conn() as c:
        users = c.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
    if users == 0:
        with pytest.raises(RuntimeError):
            main.bootstrap_admin()


@pytest.mark.parametrize("path", [
    "/offer.html",
    "/schedule.html",
    "/status.html",
    "/reset.html",
    "/verify.html",
    "/confirm.html",
    "/my-data.html",
])
def test_private_page_security_headers(client, path):
    r = client.get(path + "?token=test-invalid-token")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"
    assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("path", [
    "/api/public/offer/test-invalid-token",
    "/api/public/schedule/test-invalid-token",
])
def test_private_api_security_headers(client, path):
    r = client.get(path)
    assert r.status_code == 404
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-robots-tag"] == "noindex, nofollow"


def test_main_interface_headers_unchanged(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["referrer-policy"] == "same-origin"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers.get("x-robots-tag") is None
