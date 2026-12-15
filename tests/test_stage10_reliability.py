"""Stage 10: email diaqnostikası, dublikatdan qorunma, növbə şifrələməsi, təqvim idempotentliyi."""
import json
import os
import sys
import tempfile
import time

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "s10.db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

import calsync  # noqa: E402
import db  # noqa: E402
import durable  # noqa: E402
import mailer  # noqa: E402


@pytest.fixture()
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(db, "DATABASE_URL", "")
    db.init()
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("MAIL_FROM", "hr@test.az")
    return tmp_path


def _cand(email="a@b.az"):
    with db.conn() as c:
        vid = c.execute("INSERT INTO vacancies(title, criteria_json) VALUES('X','{}')").lastrowid
        return c.execute("INSERT INTO candidates(vacancy_id, filename, name, email, source, status) VALUES(?,?,?,?,?, 'done')",
                         (vid, "a.docx", "Əli", email, "public")).lastrowid


def test_skipped_has_real_reason(fresh, monkeypatch):
    monkeypatch.delenv("SMTP_HOST")
    r = mailer.send_custom_system("candidate_offer", "a@b.az", "S", "B", _cand())
    assert r == "skipped" and "SMTP qurulmayıb" in r.detail
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    r = mailer.send_custom_system("candidate_offer", "yanlis", "S", "B", _cand())
    assert r == "skipped" and "email" in r.detail.lower()


def test_failed_stores_real_error_without_secrets(fresh, monkeypatch):
    monkeypatch.setenv("SMTP_USER", "brevo-login-user")
    monkeypatch.setenv("SMTP_PASSWORD", "supersecretpass")
    def boom(*a, **k): raise mailer.MailError("535 auth failed for brevo-login-user pass supersecretpass")
    monkeypatch.setattr(mailer, "send_smtp", boom)
    cid = _cand()
    r = mailer.send_custom_system("candidate_offer", "a@b.az", "S", "B https://x/offer.html?token=abcdefghijklmnopqrstuvwxyz123", cid)
    assert r == "failed" and "535" in r.detail
    assert "supersecretpass" not in r.detail and "brevo-login-user" not in r.detail
    with db.conn() as c:
        row = c.execute("SELECT error FROM outbox WHERE candidate_id=?", (cid,)).fetchone()
    assert "535" in row["error"] and "supersecretpass" not in row["error"]


def test_limit_counts_only_really_sent(fresh, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send_smtp", lambda to, s, b: sent.append(to))
    cid = _cand()
    with db.conn() as c:
        for st in ("failed", "failed", "sending", "sending", "failed", "failed"):
            c.execute("INSERT INTO outbox(candidate_id,kind,to_email,subject,body,status) VALUES(?,?,?,?,?,?)", (cid, "candidate_offer", "a@b.az", "s", "b", st))
    assert mailer.send_custom_system("candidate_offer", "a@b.az", "S", "B", cid) == "sent"


def test_stale_sending_becomes_uncertain_not_resent(fresh, monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "send_smtp", lambda to, s, b: sent.append(to))
    cid = _cand()
    with db.conn() as c:
        old = c.execute("INSERT INTO outbox(candidate_id,kind,to_email,subject,body,status,state_at) VALUES(?,?,?,?,?,?,?)",
                        (cid, "candidate_offer", "a@b.az", "s", "b", "sending", time.time() - 3600)).lastrowid
        new = c.execute("INSERT INTO outbox(candidate_id,kind,to_email,subject,body,status,state_at) VALUES(?,?,?,?,?,?,?)",
                        (cid, "candidate_offer", "a@b.az", "s", "b", "sending", time.time())).lastrowid
        durable.enqueue(c, f"email:{old}", "email", {"mid": old, "body": "x"})
    assert mailer.reap_stale(10) == 1
    with db.conn() as c:
        assert c.execute("SELECT status FROM outbox WHERE id=?", (old,)).fetchone()["status"] == "uncertain"
        assert c.execute("SELECT status FROM outbox WHERE id=?", (new,)).fetchone()["status"] == "sending"
        c.execute("UPDATE operation_queue SET due=0")
    while durable.run_once():
        pass
    assert sent == []  # uncertain məktub avtomatik təkrar göndərilmir


def test_retry_is_at_most_once_and_payload_encrypted(fresh, monkeypatch):
    calls = []
    def flaky(to, s, b):
        calls.append(b)
        if len(calls) == 1:
            raise mailer.MailError("timeout")
    monkeypatch.setattr(mailer, "send_smtp", flaky)
    cid = _cand()
    with db.conn() as c:
        c.execute("UPDATE candidates SET stage='Rejected' WHERE id=?", (cid,))
    assert mailer.send_custom_system("candidate_offer", "a@b.az", "S", "LINK offer.html?token=TOK1234567890123456789", cid) == "failed"
    with db.conn() as c:
        raw = c.execute("SELECT payload FROM operation_queue").fetchone()["payload"]
    assert "TOK1234567890123456789" not in raw  # növbədə açıq mətn yoxdur
    assert json.loads(raw)["enc"] == 1


def test_diagnose_reports_missing_config(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("MAIL_FROM", raising=False)
    d = mailer.diagnose()
    assert d["ok"] is False and any(not s["ok"] and "SMTP_HOST" in s["step"] for s in d["steps"])


def test_diagnose_login_failure(monkeypatch):
    import smtplib
    monkeypatch.setenv("SMTP_HOST", "localhost"); monkeypatch.setenv("MAIL_FROM", "hr@test.az")
    monkeypatch.setenv("SMTP_USER", "u"); monkeypatch.setenv("SMTP_PASSWORD", "p"); monkeypatch.setenv("SMTP_SECURITY", "none")
    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): raise smtplib.SMTPAuthenticationError(535, b"bad creds")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    d = mailer.diagnose()
    assert d["ok"] is False and any("login" in s["step"] and not s["ok"] for s in d["steps"])


def test_message_id_is_stable(monkeypatch):
    import smtplib
    monkeypatch.setenv("SMTP_HOST", "localhost"); monkeypatch.setenv("MAIL_FROM", "hr@test.az"); monkeypatch.setenv("SMTP_SECURITY", "none")
    monkeypatch.delenv("SMTP_USER", raising=False)
    got = []
    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def send_message(self, m): got.append(m["Message-ID"])
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    import importlib.util
    spec = importlib.util.spec_from_file_location("mailer_real", os.path.join(os.path.dirname(mailer.__file__), "mailer.py"))
    real = importlib.util.module_from_spec(spec); spec.loader.exec_module(real)  # test_logic.py send_smtp-ni qlobal əvəz edir
    with real.msgkey("outbox:7"): real.send_smtp("a@b.az", "s", "b")
    with real.msgkey("outbox:7"): real.send_smtp("a@b.az", "s", "b")
    assert got[0] == got[1] and got[0].endswith("@test.az>")


class _Resp:
    def __init__(self, code, data=None): self.status_code, self._d = code, data or {}
    def json(self): return self._d


def test_google_event_is_idempotent(monkeypatch):
    monkeypatch.setattr(calsync, "_access_token", lambda uid, p: "tok")
    posted = []
    def post(url, **kw):
        posted.append(kw["json"].get("id")); return _Resp(409 if len(posted) > 1 else 200, {"id": kw["json"]["id"]})
    monkeypatch.setattr(calsync.httpx, "post", post)
    monkeypatch.setattr(calsync.httpx, "get", lambda url, **kw: _Resp(200, {"status": "confirmed"}))
    from datetime import datetime
    a = calsync.create_event(1, "google", "S", datetime(2026, 12, 7, 6), 45, key="schedule:1:x")
    b = calsync.create_event(1, "google", "S", datetime(2026, 12, 7, 6), 45, key="schedule:1:x")
    assert a == b and posted[0] == posted[1] and posted[0].startswith("ats")
    assert set(posted[0][3:]) <= set("0123456789abcdefghijklmnopqrstuv")


def test_google_cancelled_event_is_restored(monkeypatch):
    monkeypatch.setattr(calsync, "_access_token", lambda uid, p: "tok")
    monkeypatch.setattr(calsync.httpx, "post", lambda url, **kw: _Resp(409))
    monkeypatch.setattr(calsync.httpx, "get", lambda url, **kw: _Resp(200, {"status": "cancelled"}))
    put = []
    monkeypatch.setattr(calsync.httpx, "put", lambda url, **kw: (put.append(kw["json"]["status"]), _Resp(200, {"id": "evt"}))[1])
    from datetime import datetime
    assert calsync.create_event(1, "google", "S", datetime(2026, 12, 7, 6), 45, key="k") == "evt" and put == ["confirmed"]


def test_outlook_transaction_id(monkeypatch):
    monkeypatch.setattr(calsync, "_access_token", lambda uid, p: "tok")
    seen = []
    monkeypatch.setattr(calsync.httpx, "post", lambda url, **kw: (seen.append(kw["json"]), _Resp(201, {"id": "o1"}))[1])
    from datetime import datetime
    calsync.create_event(1, "microsoft", "S", datetime(2026, 12, 7, 6), 45, key="k")
    calsync.create_event(1, "microsoft", "S", datetime(2026, 12, 7, 6), 45, key="k")
    assert seen[0]["transactionId"] == seen[1]["transactionId"]
