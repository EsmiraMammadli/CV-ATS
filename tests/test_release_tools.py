"""Buraxılış alətləri: ENV yoxlayıcısı, production məşq yoxlaması (drill_check.py) və SSO URL qoruyucusu.
Hamısı lokal və sintetikdir; Docker, real domen və real açar istifadə olunmur."""
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]


def _run(*args, env=None, cwd=None):
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, env=env, cwd=cwd, timeout=180)


def test_check_config_flags_template_and_never_prints_values(tmp_path):
    r = _run(str(ROOT / "scripts/check_config.py"), str(ROOT / ".env.production.example"))
    assert r.returncode == 1
    for key in ("DOMAIN", "ADMIN_PASSWORD", "BACKUP_ENCRYPTION_KEY"):
        assert key in r.stdout
    # şablonda tələblə uyğun dəyərlər artıq yazılıb
    assert "INTERVIEW_DEFAULT_LOCATION — avtomatik" not in r.stdout
    assert "SEMANTIC_SEARCH_ENABLED=1" not in r.stdout

    secret = "S3cret-" + secrets.token_hex(8)
    key = Fernet.generate_key().decode()
    env_file = tmp_path / ".env"
    env_file.write_text("\n".join([
        "DOMAIN=ats.example.org", "PUBLIC_BASE_URL=https://ats.example.org", f"ADMIN_PASSWORD={secret}",
        f"SECRET_KEY={secret}", "ADMIN_EMAIL=admin@example.org",
        "SMTP_HOST=smtp-relay.brevo.com", "SMTP_USER=u@example.org", f"SMTP_PASSWORD={secret}", "MAIL_FROM=hr@example.org",
        "AUTO_HR_USERNAME=hr", "INTERVIEW_DEFAULT_LOCATION=New Life Plaza # şərh", "OFFER_DEFAULT_LOCATION=New Life Plaza",
        "AUTO_DECISIONS=0", "SEMANTIC_SEARCH_ENABLED=0", f"BACKUP_ENCRYPTION_KEY={key}",
        "GOOGLE_CLIENT_ID=only-id",  # yarımçıq cüt -> xəta
    ]) + "\n")
    r = _run(str(ROOT / "scripts/check_config.py"), str(env_file))
    assert r.returncode == 1 and "GOOGLE_CLIENT_SECRET" in r.stdout and "yarımçıq" in r.stdout
    assert secret not in r.stdout and key not in r.stdout
    env_file.write_text(env_file.read_text().replace("GOOGLE_CLIENT_ID=only-id\n", ""))
    r = _run(str(ROOT / "scripts/check_config.py"), str(env_file))
    assert r.returncode == 0, r.stdout
    assert secret not in r.stdout


def test_check_config_staging_mode(tmp_path):
    f = tmp_path / "stage.env"
    f.write_text("STAGE_ADMIN_PASSWORD='" + "x" * 20 + "'\nSTAGE_SECRET_KEY=abc\nATS_TEST_RECIPIENT=t@example.org\n"
                 "ATS_TEST_SPEND_APPROVED=0\nGOOGLE_CLIENT_ID=a\nGOOGLE_CLIENT_SECRET=b\n")
    r = _run(str(ROOT / "scripts/check_config.py"), str(f), "--staging")
    assert r.returncode == 0, r.stdout
    assert "MS_CLIENT_ID, MS_CLIENT_SECRET — Outlook Calendar" in r.stdout  # boş: söndürülü
    assert "ATS_TEST_SPEND_APPROVED=0" in r.stdout


@pytest.fixture()
def old_live_copy(tmp_path):
    """Köhnə versiya kimi: mövcud kodla yaradılmış sintetik baza + CV + şifrəli backup."""
    data, bk = tmp_path / "data", tmp_path / "live-backups"
    data.mkdir(); bk.mkdir()
    env = tmp_path / "cvats.env"
    env.write_text(f"ADMIN_USERNAME=admin\nADMIN_PASSWORD=Drill-Passw0rd!x\nSECRET_KEY={secrets.token_hex(32)}\n"
                   f"BACKUP_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n")
    seed = tmp_path / "seed.py"
    seed.write_text(f'''
import io, os, sys, time
from dotenv import dotenv_values
os.environ.update({{k: v for k, v in dotenv_values({str(env)!r}).items()}})
os.environ.update(DB_PATH={str(data / "ats.db")!r}, UPLOAD_DIR={str(data / "uploads")!r}, BACKUP_DIR={str(bk)!r},
                  BACKUP_ENABLED="0", GEMINI_API_KEY="", AUTO_PLAN="0", AUTO_INTERVIEW_STAGE="0")
sys.path.insert(0, {str(ROOT)!r}); os.chdir({str(ROOT)!r})
from fastapi.testclient import TestClient
import main, docx, backup
with TestClient(main.app) as c:
    assert c.post("/api/login", json={{"username": "admin", "password": os.environ["ADMIN_PASSWORD"]}}).status_code == 200
    crit = {{"must_have": [], "scored": [{{"name": "Python", "description": "", "weight": 100}}]}}
    vid = [c.post("/api/vacancies", json={{"title": f"V{{i}}", "description": "d", "criteria": crit}}).json()["id"] for i in range(3)][-1]
    d = docx.Document(); d.add_paragraph("Sintetik Namizəd synthetic@example.com Python"); b = io.BytesIO(); d.save(b)
    assert c.post(f"/api/vacancies/{{vid}}/candidates", data={{"crossborder": "0"}},
                  files=[("files", ("cv.docx", b.getvalue(), "application/octet-stream"))]).status_code == 200
    for _ in range(50):
        if c.get(f"/api/vacancies/{{vid}}/progress").json()["pending"] == 0: break
        time.sleep(0.1)
backup.run()
''')
    r = _run("-I", str(seed), cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    return {"data": data, "bk": bk, "env": env, "tmp": tmp_path}


def _drill(c, env_file=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DB_PATH", "UPLOAD_DIR", "BACKUP_", "ADMIN_", "SECRET_KEY"))}
    env.update(DRILL_DATA=str(c["data"]), DRILL_ENV=str(env_file or c["env"]), DRILL_APP=str(ROOT),
               DRILL_LIVE_BACKUPS=str(c["bk"]), DRILL_TMP_BACKUPS=str(c["tmp"] / "newbk"))
    shutil.rmtree(c["tmp"] / "newbk", ignore_errors=True)
    return _run("-I", str(ROOT / "scripts/prod/drill_check.py"), env=env, cwd=str(c["tmp"]))


def test_drill_check_passes_on_synthetic_live_copy(old_live_copy):
    r = _drill(old_live_copy)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "DRILL_RESULT=PASSED" in r.stdout
    assert "Mövcud vakansiyalar yeni versiyada görünür — API 3 / DB 3" in r.stdout
    assert "Drill-Passw0rd" not in r.stdout


def test_drill_check_fails_on_wrong_key_and_missing_cv(old_live_copy):
    wrong = old_live_copy["tmp"] / "wrong.env"
    wrong.write_text(old_live_copy["env"].read_text().split("BACKUP_ENCRYPTION_KEY=")[0] +
                     f"BACKUP_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n")
    for f in (old_live_copy["data"] / "uploads").iterdir():
        f.rename(old_live_copy["tmp"] / f.name)
    r = _drill(old_live_copy, wrong)
    assert r.returncode == 1
    assert "FAIL Namizəd CV faylları diskdədir" in r.stdout
    assert "FAIL Mövcud ən son şifrəli backup yeni dekoderlə oxunur" in r.stdout


def test_sso_http_helper_refuses_non_https():
    sys.path.insert(0, str(ROOT))
    import main
    from fastapi import HTTPException
    for url in ("file:///etc/passwd", "http://login.example.org/token", "ftp://x/y"):
        with pytest.raises(HTTPException):
            main._http_json(url)


def test_sentry_test_script_sends_only_scrubbed_event(monkeypatch):
    """scripts/sentry_test.py: lokal saxta Sentry qəbuledicisinə yalnız təhlükəsiz sahələr gedir (real sentry.io DEYİL)."""
    import gzip
    import http.server
    import os
    import subprocess
    import sys
    import threading
    from pathlib import Path
    got = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            b = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            got.append(gzip.decompress(b) if self.headers.get("Content-Encoding") == "gzip" else b)
            self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, SENTRY_DSN=f"http://k@127.0.0.1:{srv.server_port}/1", SENTRY_ENV="unit", SENTRY_AGENT_HINTS="0")
    r = subprocess.run([sys.executable, str(root / "scripts" / "sentry_test.py")], env=env, capture_output=True, text=True, timeout=60)
    srv.shutdown()
    assert r.returncode == 0 and "SENTRY_TEST=SENT" in r.stdout and "127.0.0.1" not in r.stdout
    event = got[0].split(b"\n")[2]
    assert b'"message":"ats_sentry_test"' in event and b"user" not in event and b"request" not in event
    env.pop("SENTRY_DSN")
    assert subprocess.run([sys.executable, str(root / "scripts" / "sentry_test.py")], env=env, capture_output=True, timeout=60).returncode == 2
