"""FastAPI-dan asılı olmayan məntiq testləri (email, və s.).

pytest ilə: pytest -q tests/test_logic.py
pytest olmadan: python tests/test_logic.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_tmp, "logic.db")
os.environ["UPLOAD_DIR"] = os.path.join(_tmp, "uploads")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import mailer  # noqa: E402
import privacy  # noqa: E402
import accounts  # noqa: E402
import auth  # noqa: E402

db.init()
SENT = []


def _fake_smtp(to, subject, body):
    SENT.append((to, subject, body))


mailer.send_smtp = _fake_smtp  # həqiqi SMTP-yə qoşulmasın


def _configure():
    os.environ["SMTP_HOST"] = "smtp.test"
    os.environ["MAIL_FROM"] = "hr@test.az"
    os.environ["COMPANY_NAME"] = "Test MMC"


def _candidate(email="ali@example.com", name="Əli", source="public"):
    with db.conn() as c:
        vid = c.execute("INSERT INTO vacancies(title, criteria_json) VALUES('AI Engineer','{}')").lastrowid
        cid = c.execute(
            "INSERT INTO candidates(vacancy_id, filename, name, email, source, status) VALUES(?,?,?,?,?, 'done')",
            (vid, "a.docx", name, email, source),
        ).lastrowid
    return vid, cid


# ---------------------------------------------------------------- şablon
def test_render_fills_placeholders_and_is_not_format_string():
    _configure()
    s, b = mailer.render("ack", "az", {"name": "{evil} Əli", "vacancy": "AI"})
    assert "{evil} Əli" in b and "Test MMC" in b and "AI" in s
    assert "{" not in s


def test_render_english_and_missing_name():
    _configure()
    s, b = mailer.render("ack", "en", {"name": "", "vacancy": "AI"})
    assert b.startswith("Hello,") and "received" in s


def test_clean_line_blocks_header_injection():
    assert "\n" not in mailer.clean_line("Mövzu\r\nBcc: hamı@x.com")


def test_valid_email():
    assert mailer.valid_email("a@b.az")
    assert not mailer.valid_email("a@b")
    assert not mailer.valid_email("a b@c.az")
    assert not mailer.valid_email("")


# ---------------------------------------------------------------- qaralama → təsdiq → göndəriş
def test_draft_then_send_once():
    _configure()
    SENT.clear()
    _, cid = _candidate()
    s, b = mailer.render("invite", "az", {"name": "Əli", "vacancy": "AI", "time_block": ""})
    with db.conn() as c:
        mid = mailer.create_draft(c, cid, "invite", "ali@example.com", s, b, "hr1")
    assert SENT == []  # qaralama özü heç nə göndərmir
    out = mailer.send_draft(mid, "hr1")
    assert out["status"] == "sent" and out["approved_by"] == "hr1" and len(SENT) == 1
    try:
        mailer.send_draft(mid, "hr1")  # ikinci dəfə getməməlidir
        assert False, "ikinci göndəriş keçməməli idi"
    except mailer.MailError:
        pass
    assert len(SENT) == 1


def test_failed_send_can_be_retried():
    _configure()
    _, cid = _candidate("x@example.com")
    with db.conn() as c:
        mid = mailer.create_draft(c, cid, "offer", "x@example.com", "s", "b", "hr1")
    real = mailer.send_smtp

    def boom(*a):
        raise mailer.MailError("server cavab vermir")

    mailer.send_smtp = boom
    try:
        mailer.send_draft(mid, "hr1")
        assert False
    except mailer.MailError:
        pass
    with db.conn() as c:
        assert c.execute("SELECT status FROM outbox WHERE id=?", (mid,)).fetchone()["status"] == "failed"
    mailer.send_smtp = real
    assert mailer.send_draft(mid, "hr1")["status"] == "sent"


def test_draft_needs_valid_email_and_text():
    _, cid = _candidate("y@example.com")
    with db.conn() as c:
        for to, subj, body in [("", "s", "b"), ("yanlis", "s", "b"), ("y@example.com", "", "b"), ("y@example.com", "s", " ")]:
            try:
                mailer.create_draft(c, cid, "invite", to, subj, body, "hr1")
                assert False, (to, subj, body)
            except mailer.MailError:
                pass


def test_edit_only_unsent_draft():
    _configure()
    _, cid = _candidate("z@example.com")
    with db.conn() as c:
        mid = mailer.create_draft(c, cid, "invite", "z@example.com", "s", "b", "hr1")
        mailer.update_draft(c, mid, "yeni", "mətn")
    mailer.send_draft(mid, "hr1")
    with db.conn() as c:
        try:
            mailer.update_draft(c, mid, "x", "y")
            assert False
        except mailer.MailError:
            pass
        try:
            mailer.cancel_draft(c, mid)
            assert False
        except mailer.MailError:
            pass


# ---------------------------------------------------------------- texniki məktublar
def test_system_mail_limits_and_does_not_store_body():
    _configure()
    SENT.clear()
    _, cid = _candidate("limit@example.com")
    res = [mailer.send_system("ack", "limit@example.com", {"name": "A", "vacancy": "V"}, "az", cid) for _ in range(5)]
    assert res == ["sent", "sent", "sent", "limited", "limited"]
    assert len(SENT) == 3
    with db.conn() as c:
        bodies = {r["body"] for r in c.execute("SELECT body FROM outbox WHERE to_email='limit@example.com'")}
    assert bodies == {"[texniki məktub, məzmun saxlanmır]"}


def test_system_mail_skipped_without_smtp():
    for k in ("SMTP_HOST", "MAIL_FROM"):
        os.environ.pop(k, None)
    assert mailer.send_system("ack", "a@b.az", {"name": "A", "vacancy": "V"}) == "skipped"
    _configure()


# ---------------------------------------------------------------- silmə
def test_erase_removes_outbox_and_file():
    _configure()
    _, cid = _candidate("gone@example.com")
    path = os.path.join(_tmp, "cv.docx")
    open(path, "wb").write(b"x")
    with db.conn() as c:
        c.execute("UPDATE candidates SET stored_path=? WHERE id=?", (path, cid))
        mailer.create_draft(c, cid, "invite", "gone@example.com", "s", "b", "hr1")
        db.log_event(c, cid, "created", "x")
    with db.conn() as c:
        rows = c.execute("SELECT id, stored_path FROM candidates WHERE id=?", (cid,)).fetchall()
        assert db.erase_candidates(c, rows) == 1
    with db.conn() as c:
        for t in ("candidates", "outbox", "history", "notes"):
            col = "id" if t == "candidates" else "candidate_id"
            assert c.execute(f"SELECT COUNT(*) n FROM {t} WHERE {col}=?", (cid,)).fetchone()["n"] == 0
    assert not os.path.exists(path)


# ---------------------------------------------------------------- silmə tələbi
def _token_from_last_mail():
    import re
    m = re.search(r"confirm=([\w-]+)", SENT[-1][2])
    return m.group(1)


def test_erasure_flow_confirm_deletes_everything_for_that_email():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    _, c1 = _candidate("sil@example.com")
    _, c2 = _candidate("SIL@example.com ")  # başqa vakansiya, fərqli yazılış
    _, keep = _candidate("qal@example.com")
    assert privacy.request_erasure("delete", "Sil@Example.com") == "sent"
    assert len(SENT) == 1 and SENT[0][0] == "sil@example.com"
    with db.conn() as c:  # təsdiqdən əvvəl heç nə silinməyib
        assert c.execute("SELECT COUNT(*) n FROM candidates WHERE id IN (?,?)", (c1, c2)).fetchone()["n"] == 2
    res = privacy.confirm_request(_token_from_last_mail())
    assert res == {"kind": "delete", "removed": 2}
    with db.conn() as c:
        assert c.execute("SELECT COUNT(*) n FROM candidates WHERE id IN (?,?)", (c1, c2)).fetchone()["n"] == 0
        assert c.execute("SELECT COUNT(*) n FROM candidates WHERE id=?", (keep,)).fetchone()["n"] == 1
        row = c.execute("SELECT * FROM erasure_requests ORDER BY id DESC LIMIT 1").fetchone()
        assert row["status"] == "done" and row["email"] is None and row["removed"] == 2
        assert c.execute("SELECT COUNT(*) n FROM outbox WHERE lower(to_email)='sil@example.com'").fetchone()["n"] == 0


def test_erasure_token_is_single_use_and_garbage_rejected():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    _candidate("bir@example.com")
    privacy.request_erasure("delete", "bir@example.com")
    tok = _token_from_last_mail()
    assert privacy.confirm_request("yanlis-token") is None
    assert privacy.confirm_request("") is None
    assert privacy.confirm_request(tok) is not None
    assert privacy.confirm_request(tok) is None


def test_erasure_unknown_email_sends_nothing():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    assert privacy.request_erasure("delete", "yoxdur@example.com") == "none"
    assert SENT == []


def test_erasure_bad_input():
    for kind, em in [("delete", "yanlis"), ("zzz", "a@b.az")]:
        try:
            privacy.request_erasure(kind, em)
            assert False
        except ValueError:
            pass


def test_erasure_expired_token_rejected():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    _candidate("kohne@example.com")
    privacy.request_erasure("delete", "kohne@example.com")
    tok = _token_from_last_mail()
    with db.conn() as c:
        c.execute("UPDATE erasure_requests SET created_at=datetime('now','-25 hours') WHERE token_hash=?", (privacy._h(tok),))
    assert privacy.confirm_request(tok) is None


def test_erasure_manual_when_no_smtp_and_hr_executes():
    for k in ("SMTP_HOST", "MAIL_FROM"):
        os.environ.pop(k, None)
    _, cid = _candidate("manual@example.com")
    assert privacy.request_erasure("delete", "manual@example.com") == "manual"
    with db.conn() as c:
        reqs = [r for r in privacy.list_requests(c) if r["email"] == "manual@example.com"]
    assert len(reqs) == 1 and reqs[0]["matches"] == 1 and reqs[0]["status"] == "manual"
    out = privacy.execute_request(reqs[0]["id"], "hr1")
    assert out["removed"] == 1
    try:
        privacy.execute_request(reqs[0]["id"], "hr1")
        assert False
    except ValueError:
        pass
    _configure()


# ---------------------------------------------------------------- talent pool razılığı
def test_talent_consent_link_grants_and_expires():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    _, cid = _candidate("talent@example.com", source="hr")
    with db.conn() as c:
        link = privacy.make_consent_link(c, cid)
    tok = link.split("consent=")[1]
    info = privacy.consent_info(tok)
    assert info and info["vacancy"] == "AI Engineer" and not info["already"]
    assert privacy.consent_info("yanlis") is None
    assert privacy.accept_consent(tok) is True
    assert privacy.accept_consent(tok) is False  # token bir dəfəlikdir
    with db.conn() as c:
        r = c.execute("SELECT talent_consent_at, talent_until FROM candidates WHERE id=?", (cid,)).fetchone()
        assert r["talent_consent_at"] and r["talent_until"]
        link2 = privacy.make_consent_link(c, cid)
        c.execute("UPDATE candidates SET consent_token_exp=datetime('now','-1 day') WHERE id=?", (cid,))
    assert privacy.accept_consent(link2.split("consent=")[1]) is False


def test_withdraw_talent_keeps_candidate_but_removes_consent():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    _, cid = _candidate("geri@example.com")
    with db.conn() as c:
        privacy.grant_talent(c, cid)
    assert privacy.request_erasure("withdraw_talent", "geri@example.com") == "sent"
    assert privacy.confirm_request(_token_from_last_mail()) == {"kind": "withdraw_talent", "removed": 1}
    with db.conn() as c:
        r = c.execute("SELECT talent_consent_at, talent_until FROM candidates WHERE id=?", (cid,)).fetchone()
    assert r["talent_consent_at"] is None and r["talent_until"] is None


def test_consent_link_needs_base_url():
    os.environ.pop("PUBLIC_BASE_URL", None)
    _, cid = _candidate("b@example.com")
    with db.conn() as c:
        try:
            privacy.make_consent_link(c, cid)
            assert False
        except ValueError:
            pass


# ---------------------------------------------------------------- hesablar
def _user(name="u1", pw="parolum123", email="u1@example.com", role="hr"):
    with db.conn() as c:
        return c.execute(
            "INSERT INTO users(username, display_name, password_hash, role, email) VALUES(?,?,?,?,?)",
            (name, name, auth.hash_password(pw), role, email),
        ).lastrowid


def _row(uid):
    with db.conn() as c:
        return c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


def test_weak_passwords():
    assert accounts.weak_password("qisa")
    assert accounts.weak_password("12345678")
    assert accounts.weak_password("password123")
    assert accounts.weak_password("aaaaaaaaaa")
    assert accounts.weak_password("hrpass123") is None
    assert accounts.weak_password("Güclü-parol-2026") is None


def test_change_password():
    uid = _user("cp1", pw="kohnaparol1")
    with db.conn() as c:
        assert accounts.change_password(c, uid, "yanlis", "yeniparol123")
        assert accounts.change_password(c, uid, "kohnaparol1", "qisa")
        assert accounts.change_password(c, uid, "kohnaparol1", "kohnaparol1")
        assert accounts.change_password(c, uid, "kohnaparol1", "yeniparol123") is None
    assert auth.verify_password("yeniparol123", _row(uid)["password_hash"])


# ---------------------------------------------------------------- parol sıfırlama
def _reset_token():
    import re
    return re.search(r"token=([\w-]+)", SENT[-1][2]).group(1)


def test_reset_flow_and_single_use():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    uid = _user("rs1", pw="kohnaparol1", email="rs1@example.com")
    assert accounts.request_reset("RS1") == "sent"           # istifadəçi adı ilə (böyük hərf fərqi yox)
    assert SENT[-1][0] == "rs1@example.com"
    tok = _reset_token()
    assert accounts.reset_info(tok) == {"ok": True}
    assert accounts.reset_password(tok, "qisa") is not None   # zəif parol: token yanmır
    assert accounts.reset_info(tok) is not None
    assert accounts.reset_password(tok, "tezeparol456") is None
    assert auth.verify_password("tezeparol456", _row(uid)["password_hash"])
    assert accounts.reset_password(tok, "bashqaparol789") is not None  # token bir dəfəlikdir
    assert accounts.reset_info(tok) is None


def test_reset_invalidates_old_session_token():
    uid = _user("rs2", pw="kohnaparol1", email="rs2@example.com")
    old = _row(uid)["password_hash"]
    tok = auth.make_token("sirr", uid, old)
    parsed = auth.parse_token("sirr", tok)
    assert parsed and auth.pw_version(old) == parsed[1]
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    accounts.request_reset("rs2@example.com")
    accounts.reset_password(_reset_token(), "tezeparol456")
    assert auth.pw_version(_row(uid)["password_hash"]) != parsed[1]


def test_reset_unknown_user_no_email_and_expired():
    _configure()
    os.environ["PUBLIC_BASE_URL"] = "https://ats.test"
    SENT.clear()
    assert accounts.request_reset("yoxdur") == "none"
    assert accounts.request_reset("") == "none"
    _user("rs4", email="")                                    # emaili olmayan hesab
    assert accounts.request_reset("rs4") == "none"
    assert SENT == []
    _user("rs5", email="rs5@example.com")
    accounts.request_reset("rs5")
    tok = _reset_token()
    with db.conn() as c:
        c.execute("UPDATE password_resets SET expires_at=datetime('now','-1 minute')")
    assert accounts.reset_info(tok) is None
    assert accounts.reset_password(tok, "tezeparol456") is not None


def test_reset_skipped_without_smtp():
    for k in ("SMTP_HOST", "MAIL_FROM"):
        os.environ.pop(k, None)
    _user("rs6", email="rs6@example.com")
    assert accounts.request_reset("rs6") == "skipped"
    _configure()


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("OK  ", name)
            except Exception as e:  # noqa: BLE001
                fails += 1
                print("FAIL", name, repr(e))
    sys.exit(1 if fails else 0)


def test_rate_limiter_persists_across_instances_and_refund_reset():
    # Hər iki obyekt eyni SQLite DB-ni paylaşır; proses yaddaşından asılı deyil.
    a = auth.RateLimiter(db.DB_PATH)
    b = auth.RateLimiter(db.DB_PATH)
    key = "test-persistent-rate-limit"
    a.reset(key)
    assert a.hit(key, 2, 60)
    assert b.hit(key, 2, 60)
    assert not a.hit(key, 2, 60)
    b.refund(key)
    assert a.hit(key, 2, 60)
    b.reset(key)
    assert a.hit(key, 2, 60)


def test_offer_token_not_stored(monkeypatch):
    _configure()
    _, cid = _candidate("offer-security@example.com")
    token = "test-secret-offer-token"
    body = "https://example.com/offer.html?token=" + token
    sent = []

    def fake_smtp(to, subject, text):
        sent.append(text)

    monkeypatch.setattr(mailer, "send_smtp", fake_smtp)

    assert mailer.send_custom_system(
        "candidate_offer", "offer-security@example.com",
        "Offer", body, cid
    ) == "sent"

    # R3: namizədə gedən hər məktubun sonunda şəxsi portal linki olur
    assert len(sent) == 1 and sent[0].startswith(body) and ("/status.html?token=" in sent[0] or not mailer.base_url())

    def failed_smtp(*args):
        raise mailer.MailError("SMTP error: " + token)

    monkeypatch.setattr(mailer, "send_smtp", failed_smtp)

    assert mailer.send_custom_system(
        "candidate_offer", "offer-security@example.com",
        "Offer", body, cid
    ) == "failed"

    with db.conn() as c:
        rows = mailer.list_for_candidate(c, cid)

    assert len(rows) == 2
    assert {r["status"] for r in rows} == {"sent", "failed"}

    for r in rows:
        assert token not in str(r)
        assert r["body"] == "[texniki məktub, məzmun saxlanmır]"


def test_system_mail_cannot_be_modified(monkeypatch):
    import pytest

    _configure()
    _, cid = _candidate("protected-mail@example.com")
    sent = []

    monkeypatch.setattr(
        mailer, "send_smtp",
        lambda *args: sent.append(args)
    )

    for kind in sorted(mailer.SYSTEM_KINDS):
        with db.conn() as c:
            mid = c.execute(
                "INSERT INTO outbox "
                "(candidate_id, kind, to_email, subject, body, status) "
                "VALUES (?, ?, ?, ?, ?, 'failed')",
                (cid, kind, "protected-mail@example.com",
                 "Original subject", "Protected body")
            ).lastrowid

        with pytest.raises(mailer.MailError):
            with db.conn() as c:
                mailer.update_draft(c, mid, "Changed", "Changed")

        with pytest.raises(mailer.MailError):
            with db.conn() as c:
                mailer.cancel_draft(c, mid)

        with pytest.raises(mailer.MailError):
            mailer.send_draft(mid, "hr1")

        with db.conn() as c:
            row = c.execute(
                "SELECT * FROM outbox WHERE id=?", (mid,)
            ).fetchone()

        assert row["status"] == "failed"
        assert row["subject"] == "Original subject"
        assert row["body"] == "Protected body"

    assert not sent


def test_superseded_status_mail_is_protected(monkeypatch):
    import pytest

    _configure()
    _, cid = _candidate("stale-status@example.com")
    sent = []

    monkeypatch.setattr(
        mailer, "send_smtp",
        lambda *args: sent.append(args)
    )

    with db.conn() as c:
        mid = c.execute(
            "INSERT INTO outbox "
            "(candidate_id, kind, to_email, subject, body, status) "
            "VALUES (?, ?, ?, ?, ?, 'superseded')",
            (cid, "status_update", "stale-status@example.com",
             "Old status", "Old message")
        ).lastrowid

    with pytest.raises(mailer.MailError):
        mailer.send_draft(mid, "hr1")

    with pytest.raises(mailer.MailError):
        with db.conn() as c:
            mailer.update_draft(c, mid, "New subject", "New body")

    with pytest.raises(mailer.MailError):
        with db.conn() as c:
            mailer.cancel_draft(c, mid)

    with db.conn() as c:
        row = c.execute(
            "SELECT * FROM outbox WHERE id=?", (mid,)
        ).fetchone()

    assert row["status"] == "superseded"
    assert row["subject"] == "Old status"
    assert row["body"] == "Old message"
    assert not sent
