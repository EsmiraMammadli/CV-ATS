import os
import sys
import tempfile

_tmp = tempfile.mkdtemp()
os.environ.setdefault("DB_PATH", os.path.join(_tmp, "test.db"))
os.environ.setdefault("UPLOAD_DIR", os.path.join(_tmp, "uploads"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402


def test_users_show_automatic_presence_and_ui_fixes(tmp_path, monkeypatch):
    import db
    import main

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "p.db"))
    monkeypatch.setattr(main, "ADMIN_PASSWORD", "Passw0rd!Passw0rd", raising=False)
    db.init()
    with db.conn() as c:
        import auth
        c.execute("INSERT INTO users(username, display_name, role, password_hash, active, approval, email_verified) VALUES('hr1','HR 1','hr',?,1,'approved',1)", (auth.hash_password("Passw0rd!Passw0rd"),))
        uid = c.execute("SELECT id FROM users WHERE username='hr1'").fetchone()["id"]
    import sessions
    with db.conn() as c:
        sessions.create(c, uid, "1.1.1.1", "Mozilla Chrome/1 Windows")
    users = {u["username"]: u for u in main.list_users()}
    assert users["hr1"]["online"] is True and users["hr1"]["sessions"] == 1
    with db.conn() as c:
        assert sessions.revoke(c, uid) == 1
    users = {u["username"]: u for u in main.list_users()}
    assert users["hr1"]["online"] is False and users["hr1"]["sessions"] == 0 and users["hr1"]["last_seen"]


def test_ai_usage_panel_removed_and_backup_button_admin_only():
    """Sahibin qərarı (10.12.2026): "AI istifadəsi və xərclər" bölməsi interfeysdən çıxarılıb.
    Backup düyməsinin görünməsi əvvəl həmin düyməyə bağlı idi; indi birbaşa admin roluna bağlıdır."""
    html = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "index.html"), encoding="utf-8").read()
    assert "btnAIUsage" not in html and "openAIUsage" not in html and "AI istifadəsi və xərclər" not in html
    assert "$('btnBackup').classList.toggle('hidden',!(st.required&&u.role==='admin'));" in html
    assert "2fa" not in html.lower() and "totp" not in html.lower()


def test_r3_delete_button_shown_for_candidates_without_ai_analysis():
    """Razılıqsız (manual_review) və xətalı namizəd də silinə bilməlidir (məxfilik/silmə hüququ)."""
    html = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "index.html"), encoding="utf-8").read()
    assert "function delCandBtn(c)" in html
    assert "Sistem namizədi avtomatik rədd etmir.</p>${delCandBtn(c)}" in html
    assert "${c.status==='error'?delCandBtn(c):''}" in html
